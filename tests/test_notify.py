"""W4.1 gate: the notification budget across DST, a simulated week, quiet hours, two sessions and the digest.

Seam: warden.decide_notification, called as warden_owner with a frozen clock, plus the wrappers in warden.notify run
as warden_worker. All events here are simulated. Every test is rolled back except the two-session one, which commits
and then deletes exactly its own rows.
"""
import os
import random
import threading
import time
import uuid
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from datetime import time as clock
from zoneinfo import ZoneInfo

import psycopg
import pytest
from conftest import DB_URL

from warden.notify import DigestLine, digest_text, notify, notify_everyone, take_digest

DECIDE = "warden.decide_notification"


def connect():
    try:
        return psycopg.connect(DB_URL, connect_timeout=3)
    except psycopg.OperationalError as e:
        if os.environ.get("CI"):
            pytest.fail(f"database not reachable in CI: {e}")
        pytest.skip(f"database not reachable: {e}")


@pytest.fixture
def db():
    conn = connect()
    conn.execute("grant warden_worker to current_user with set true, inherit false")  # rolled back with the transaction
    conn.execute("set local role warden_owner")
    yield conn
    conn.rollback()
    conn.close()


def as_worker(conn):
    conn.execute("reset role")
    conn.execute("set local role warden_worker")


def add_person(conn, tz, person_id=None, quiet=("21:00", "08:00"), budget=3):
    person_id = person_id or uuid.uuid4()
    conn.execute("insert into warden.people (person_id, name, iana_timezone, quiet_start, quiet_end, daily_budget) "
                 "values (%s, %s, %s, %s, %s, %s)", (person_id, f"notify-test-{person_id}", tz, *quiet, budget))
    return person_id


def decide(conn, person, at, kind="action_needed", key=None, reason=None, title="t"):
    """Returns (notification_id, pushed, deferred_to)."""
    return conn.execute(f"select * from {DECIDE}(%s, 'test-agent', %s, %s, %s, %s, %s)",
                        (person, kind, title, key or uuid.uuid4().hex, reason, at)).fetchone()


def stored(conn, notification_id):
    return conn.execute("select cost_tokens, local_day from warden.notifications where notification_id = %s",
                        (notification_id,)).fetchone()


def utc(tz, day, hh, mm=0, ss=0, fold=0):
    return datetime.combine(day, clock(hh, mm, ss), ZoneInfo(tz)).replace(fold=fold).astimezone(UTC)


# (zone, transition day, a wall time that is skipped or repeated on it)
TRANSITIONS = [
    ("America/New_York", date(2026, 3, 8), (2, 30)),
    ("America/New_York", date(2026, 11, 1), (1, 30)),
    ("Europe/London", date(2026, 3, 29), (1, 30)),
    ("Europe/London", date(2026, 10, 25), (1, 30)),
    ("Australia/Lord_Howe", date(2026, 4, 5), (1, 45)),
    ("Australia/Lord_Howe", date(2026, 10, 4), (2, 15)),
]


@pytest.mark.parametrize("tz, day, odd", TRANSITIONS)
def test_dst_day_keeps_slots_local_day_and_one_budget(db, tz, day, odd):
    before, after = day - timedelta(days=1), day + timedelta(days=1)
    assert utc(tz, before, 12).astimezone(ZoneInfo(tz)).utcoffset() != utc(tz, day, 12).astimezone(ZoneInfo(tz)).utcoffset()
    person = add_person(db, tz)
    assert [decide(db, person, utc(tz, before, 10))[1] for _ in range(3)] == [True] * 3
    # The next slot is on the far side of the clock change.
    assert decide(db, person, utc(tz, before, 18))[1:] == (False, utc(tz, day, 9))

    for fold in (0, 1):  # two different instants around the skipped or repeated wall time
        note, pushed, slot = decide(db, person, utc(tz, day, *odd, fold=fold))
        assert (pushed, slot, stored(db, note)[1]) == (False, utc(tz, day, 9), day)

    assert [decide(db, person, utc(tz, day, 9, 45))[1] for _ in range(3)] == [True] * 3  # yesterday's spend is not carried
    assert decide(db, person, utc(tz, day, 9, 46))[1:] == (False, utc(tz, day, 13))
    assert decide(db, person, utc(tz, day, 13))[1:] == (False, utc(tz, day, 17))
    assert decide(db, person, utc(tz, day, 17))[1:] == (False, utc(tz, after, 9))
    assert [decide(db, person, utc(tz, after, 9, 45))[1] for _ in range(4)] == [True] * 3 + [False]


@pytest.mark.parametrize("tz, day, odd", TRANSITIONS)
def test_spend_inside_the_skipped_or_repeated_hour_counts_once_against_that_day(db, tz, day, odd):
    person = add_person(db, tz)
    note, pushed, _ = decide(db, person, utc(tz, day, *odd), kind="incident", reason="simulated outage")
    assert pushed and stored(db, note) == (2, day)
    assert [decide(db, person, utc(tz, day, 9, 45))[1] for _ in range(2)] == [True, False]


def test_simulated_week_never_exceeds_three_pushes_a_day_outside_incidents(db):
    rng = random.Random(41)
    pushes, incident_days = Counter(), set()
    people = {"America/New_York": 1, "Europe/London": 2, "Australia/Lord_Howe": 3}
    for tz, n in people.items():
        add_person(db, tz, uuid.UUID(int=0x4100 + n))
    for offset in range(7):
        day = date(2026, 3, 5) + timedelta(days=offset)
        for tz, n in people.items():
            for second in sorted(rng.sample(range(86400), 20)):
                local = datetime.combine(day, clock()) + timedelta(seconds=second)
                kind = rng.choices(["digest", "action_needed", "blocking_gate", "incident"], [6, 8, 5, 1])[0]
                at = local.replace(tzinfo=ZoneInfo(tz)).astimezone(UTC)
                _, pushed, _ = decide(db, uuid.UUID(int=0x4100 + n), at, kind=kind, reason="simulated")
                local_day = at.astimezone(ZoneInfo(tz)).date()
                if kind == "incident":
                    assert pushed
                    incident_days.add((tz, local_day))
                elif pushed:
                    assert kind != "digest"
                    pushes[tz, local_day] += 1
    assert max(pushes.values()) == 3
    quiet_days = [(tz, date(2026, 3, 5) + timedelta(days=d)) for tz in people for d in range(7)]
    assert all(pushes[key] == 3 for key in quiet_days if key not in incident_days)


def test_quiet_hours_defer_and_only_an_incident_overrides_them(db):
    tz, day = "Europe/London", date(2026, 6, 15)
    person = add_person(db, tz)
    night = utc(tz, day, 2)
    assert decide(db, person, night, kind="blocking_gate")[1:] == (False, utc(tz, day, 9))
    with pytest.raises(psycopg.errors.CheckViolation), db.transaction():
        decide(db, person, night, kind="incident")
    note, pushed, slot = decide(db, person, night, kind="incident", reason="simulated outage")
    assert (pushed, slot, stored(db, note)[0]) == (True, None, 2)
    assert [decide(db, person, utc(tz, day, 10))[1] for _ in range(2)] == [True, False]  # the incident cost 2 of 3

    # Quiet hours inside the working day, with budget left.
    napper = add_person(db, tz, quiet=("12:00", "14:00"))
    assert decide(db, napper, utc(tz, day, 12, 30))[1:] == (False, utc(tz, day, 13))
    assert decide(db, napper, utc(tz, day, 14))[1] is True


def test_digest_kind_never_pushes(db):
    person = add_person(db, "Europe/London")
    note, pushed, slot = decide(db, person, utc("Europe/London", date(2026, 6, 15), 10), kind="digest")
    assert (pushed, slot) == (False, utc("Europe/London", date(2026, 6, 15), 13))
    assert stored(db, note)[0] == 0


def test_the_window_opens_between_0900_and_0930_local_with_jitter(db):
    tz, day = "Australia/Lord_Howe", date(2026, 6, 15)
    midway = []
    for n in range(12):
        person = add_person(db, tz, uuid.UUID(int=0x4200 + n))
        assert decide(db, person, utc(tz, day, 8, 59, 59))[1] is False
        midway.append(decide(db, person, utc(tz, day, 9, 15))[1])
        assert decide(db, person, utc(tz, day, 9, 30))[1] is True
    assert set(midway) == {True, False}  # some windows are open at 09:15, some not yet


def test_the_same_dedupe_key_returns_the_first_decision(db):
    tz, day = "Europe/London", date(2026, 6, 15)
    person = add_person(db, tz)
    first = decide(db, person, utc(tz, day, 2), key="evt-1")
    assert decide(db, person, utc(tz, day, 10), kind="incident", key="evt-1", reason="simulated") == first
    assert db.execute("select count(*) from warden.notifications where person_id = %s", (person,)).fetchone()[0] == 1


def test_a_deferred_message_is_in_the_digest_once(db):
    person = add_person(db, "Europe/London", quiet=("00:00", "00:00"))  # no quiet hours: this test uses the real clock
    past = utc("Europe/London", date(2026, 6, 15), 2)  # before the day opens at 09:00, so both wait
    decide(db, person, past + timedelta(minutes=1), title="second")
    decide(db, person, past, title="first\nforged line")
    decide(db, person, past, kind="incident", reason="simulated", title="already pushed")
    decide(db, person, datetime.now(UTC) + timedelta(days=30), kind="digest", title="not due yet")
    as_worker(db)
    lines = take_digest(db, person)
    assert [line.title for line in lines] == ["first\nforged line", "second"]
    assert digest_text(lines) == "- action_needed: first forged line (test-agent)\n- action_needed: second (test-agent)"
    assert take_digest(db, person) == []


def test_digest_text_keeps_untrusted_titles_on_one_line():
    bad = "a\nb\r\nc\x0bd\x0ce\x85f\u2028g\u2029h\x00i\x1b[31mj\u202ek\tl"
    text = digest_text([DigestLine("digest", bad, "agent\nx", datetime.now(UTC))] * 2)
    assert text.split("\n") == ["- digest: a b c d e f g h i [31mj k l (agent x)"] * 2
    assert digest_text([]) == ""


def test_wrappers_work_as_the_worker(db):
    people = {add_person(db, "Europe/London"), add_person(db, "Australia/Lord_Howe")}
    as_worker(db)
    one = next(iter(people))
    urgent = notify(db, one, "test-agent", "incident", "x\x00" + "y" * 600, "w-1", reason="simulated")
    assert urgent.pushed and urgent.deferred_to is None
    assert notify(db, one, "test-agent", "incident", "again", "w-1", reason="simulated") == urgent
    assert not notify(db, one, "test-agent", "digest", "\u200b", "w-3").pushed  # nothing printable in the title
    sent = notify_everyone(db, "test-agent", "digest", "weekly", "w-2")
    assert len(sent) >= 2  # other rows may exist in the shared database
    assert all(not d.pushed and d.deferred_to > datetime.now(UTC) for d in sent)
    db.execute("reset role")
    db.execute("set local role warden_owner")
    rows = db.execute("select person_id from warden.notifications where dedupe_key = 'w-2'").fetchall()
    assert people <= {r[0] for r in rows}


def test_two_sessions_cannot_both_spend_the_last_token():
    tz, person = "Europe/London", uuid.uuid4()
    at = utc(tz, date(2026, 6, 15), 10)
    first, second = connect(), connect()
    thread, result = None, []
    try:
        for conn in (first, second):
            conn.execute("set role warden_owner")
            conn.execute("set statement_timeout = '15s'")
            conn.commit()
        add_person(first, tz, person, budget=1)
        first.commit()
        a = decide(first, person, at, key="a")  # holds the person lock until commit
        thread = threading.Thread(target=lambda: result.append(decide(second, person, at, key="b")))
        thread.start()
        deadline = time.monotonic() + 10
        while thread.is_alive() and time.monotonic() < deadline:
            blockers = first.execute("select pg_blocking_pids(%s)", (second.info.backend_pid,)).fetchone()[0]
            if first.info.backend_pid in blockers:
                break
            time.sleep(0.05)
        first.commit()
        thread.join(20)
        second.commit()
        assert (a[1], result[0][1]) == (True, False)
    finally:
        first.rollback()
        if thread:
            thread.join(20)
        second.rollback()
        first.execute("delete from warden.notifications where person_id = %s", (person,))
        first.execute("delete from warden.people where person_id = %s", (person,))
        first.commit()
        first.close()
        second.close()
