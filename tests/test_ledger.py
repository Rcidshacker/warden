"""W4.3 value ledger: baselines, recorded runs and the net-minutes range, checked against the real database.

Runs as the real roles and is rolled back. now() is the start of the transaction, so the rows whose order matters
get explicit times: baselines in OLD, runs started in STARTED.
"""
import os
import uuid
from datetime import UTC, datetime

import psycopg
import pytest
from conftest import DB_URL

from warden.ledger import add_baseline, record, report

OLD = datetime(2026, 1, 1, tzinfo=UTC)
STARTED = datetime(2026, 2, 1, tzinfo=UTC)
TASK = "invoice-triage"


@pytest.fixture
def db():
    try:
        conn = psycopg.connect(DB_URL, connect_timeout=3)
    except psycopg.OperationalError as e:
        if os.environ.get("CI"):
            pytest.fail(f"database not reachable in CI: {e}")
        pytest.skip(f"database not reachable: {e}")
    conn.execute("grant warden_approver to current_user with set true, inherit false")  # rolled back with the transaction
    conn.execute("set local role warden_owner")
    conn.execute("delete from warden.ledger")  # the shared database may hold rows from other runs
    conn.execute("delete from warden.task_baselines")
    conn.execute("set local role warden_approver")
    yield conn
    conn.rollback()
    conn.close()


def seed_baselines(conn, minutes_list, task=TASK):
    conn.execute("set local role warden_owner")
    for minutes in minutes_list:
        conn.execute(
            "insert into warden.task_baselines (task_type, minutes, timed_by, at) values (%s, %s, 'test', %s)",
            (task, minutes, OLD),
        )
    conn.execute("set local role warden_approver")


def seed_run(conn, proposal_status):
    """A finished run with one proposal in the given status, started after the baselines."""
    run_id = uuid.uuid4()
    conn.execute("set local role warden_owner")
    conn.execute(
        "insert into warden.runs (run_id, agent_name, trigger_event_id, status, started_at) "
        "values (%s, 'agent_github_digest', %s, 'succeeded', %s)",
        (run_id, str(uuid.uuid4()), STARTED),
    )
    conn.execute(
        "insert into staging.proposals (run_id, agent_role, payload, status) "
        "values (%s, 'agent_github_digest', '{}', %s)",
        (run_id, proposal_status),
    )
    conn.execute("set local role warden_approver")
    return run_id


def test_range_is_net_of_review_and_rework(db, capsys):
    seed_baselines(db, [10, 20, 30, 60, 90])  # quartiles 20 and 60
    assert record(db, seed_run(db, "applied"), TASK, 5.0, 3) == 0  # 20 - 5 - 3 and 60 - 5 - 3
    capsys.readouterr()
    report(db)
    assert f'"{TASK}": 1 runs, 1 accepted, net minutes saved 12.00 to 52.00' in capsys.readouterr().out

    assert record(db, seed_run(db, "rejected"), TASK, 4, 0) == 0  # rejected: 0 - 4 on both ends
    capsys.readouterr()
    report(db)
    assert f'"{TASK}": 2 runs, 1 accepted, net minutes saved 8.00 to 48.00' in capsys.readouterr().out


def test_rejected_run_counts_negative(db, capsys):
    seed_baselines(db, [10, 20, 30, 60, 90])
    assert record(db, seed_run(db, "rejected"), TASK, 4, 1) == 0
    capsys.readouterr()
    report(db)
    assert "0 accepted, net minutes saved -5.00 to -5.00" in capsys.readouterr().out


def test_fewer_than_five_baselines_gives_no_figure(db, capsys):
    seed_baselines(db, [10, 20, 30, 60])
    assert record(db, seed_run(db, "applied"), TASK, 5, 3) == 0
    capsys.readouterr()
    report(db)
    out = capsys.readouterr().out
    assert "no figure: fewer than 5 timed human runs before the agent ran" in out
    assert "net minutes saved" not in out


def test_rejected_run_without_baseline_still_gives_a_number(db, capsys):
    seed_baselines(db, [10, 20, 30, 60])
    assert record(db, seed_run(db, "rejected"), TASK, 4, 0) == 0
    capsys.readouterr()
    report(db)
    out = capsys.readouterr().out
    assert "net minutes saved -4.00 to -4.00" in out
    assert "no figure" not in out


def test_recording_a_run_twice_prints_one_sentence(db, capsys):
    seed_baselines(db, [10, 20, 30, 60, 90])
    run_id = seed_run(db, "applied")
    assert record(db, run_id, TASK, 5, 3) == 0
    capsys.readouterr()
    assert record(db, run_id, TASK, 5, 3) == 1
    out = capsys.readouterr().out
    assert out == "This run is already in the ledger, so it was not counted again.\n"
    assert report(db) == 0  # the connection still works after the refused insert
    assert f'"{TASK}": 1 runs, 1 accepted' in capsys.readouterr().out


def test_a_baseline_timed_after_the_first_recorded_run_never_counts(db):
    seed_baselines(db, [10, 20, 30, 60, 90])
    assert record(db, seed_run(db, "applied"), TASK, 5, 3) == 0
    later = seed_run(db, "applied")
    db.execute("set local role warden_owner")  # timed after the first run started, but before it was recorded
    db.execute("insert into warden.task_baselines (task_type, minutes, timed_by, at)"
               " select %s, 900, 'test', now() - interval '1 hour' from generate_series(1, 5)", (TASK,))
    db.execute("update warden.runs set started_at = now() where run_id = %s", (later,))
    db.execute("set local role warden_approver")
    assert record(db, later, TASK, 5, 3) == 0
    assert db.execute("select distinct baseline_n, baseline_high from warden.ledger").fetchall() == [(5, 60)]


def test_unknown_run_open_proposals_and_a_misspelled_task_are_refused(db, capsys):
    seed_baselines(db, [10])
    assert record(db, uuid.uuid4(), TASK, 5, 3) == 1
    assert "unknown to the ledger" in capsys.readouterr().out
    for status in ("pending", "approved"):  # approved but not applied: nothing was delivered yet
        assert record(db, seed_run(db, status), TASK, 5, 3) == 1
        assert "approved but not applied" in capsys.readouterr().out
    assert record(db, seed_run(db, "applied"), "invoice-triag", 5, 3) == 1
    assert "check the spelling" in capsys.readouterr().out
    assert db.execute("select count(*) from warden.ledger").fetchone()[0] == 0


@pytest.mark.parametrize("minutes", [0, -3])
def test_database_refuses_zero_or_negative_baseline(db, minutes):
    with pytest.raises(psycopg.errors.CheckViolation), db.transaction():
        add_baseline(db, TASK, minutes, "test")


def test_add_baseline_counts_timed_runs_out_of_five(db, capsys):
    for n in range(1, 6):
        assert add_baseline(db, TASK, 10 + n, "test") == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == f'"{TASK}" now has 1 of 5 timed human runs.'
    assert out[-1] == f'"{TASK}" now has 5 of 5 timed human runs.'


def test_empty_ledger_says_so(db, capsys):
    assert report(db) == 0
    assert capsys.readouterr().out == "no ledger entries\n"


def test_months_are_reported_separately(db, capsys):
    db.execute("set local role warden_owner")
    for day in ("2026-01-15", "2026-02-15"):
        db.execute(
            "insert into warden.ledger (run_id, agent_name, task_type, accepted, baseline_n, review_minutes, "
            "rework_minutes, recorded_by, at) values (%s, 'agent_github_digest', %s, false, 0, 1, 0, 'test', %s)",
            (uuid.uuid4(), TASK, day),
        )
    db.execute("set local role warden_approver")
    report(db)
    lines = capsys.readouterr().out.splitlines()
    assert lines == [
        f'2026-01 "{TASK}": 1 runs, 0 accepted, net minutes saved -1.00 to -1.00',
        f'2026-02 "{TASK}": 1 runs, 0 accepted, net minutes saved -1.00 to -1.00',
    ]
