"""W2.6 gate: approve then apply works, apply without consent is denied, a mutated payload is rejected,
and the outbox dispatcher sends each effect with its outbox_id as the idempotency key.

Seams: warden.gate.approve / apply / dispatch_outbox and the `warden approve` / `warden apply` commands.
Each role is entered with SET LOCAL ROLE from a session that was granted the roles for this test only;
everything is rolled back. Real-login checks through the pooler live in test_pooler_wall.py.
"""
import datetime
import json
import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import litellm
import psycopg
import pytest
from conftest import DB_URL
from psycopg.types.json import Jsonb

from warden import gate
from warden.agents.github_digest import FixtureReader, run_digest
from warden.cli import _rollback, main
from warden.gate import apply, approve, dispatch_outbox, requeue
from warden.github import GitHubSender
from warden.registry import sync

REAL_COMPLETION = litellm.completion  # captured before any monkeypatch replaces it
SKILLS = Path(__file__).resolve().parent.parent / "skills"
REPLY = {"summary": "one open bug", "items": [{"external_ref": "demo-repo#1", "title": "Fix login timeout", "status": "open", "owner": "asha"}]}


class MockApi:
    """Stands in for the external system. Counts effects by idempotency key, like a well-behaved API."""

    def __init__(self, fail_times=0):
        self.calls, self.effects, self.fail_times = [], {}, fail_times

    def __call__(self, key, target, payload):
        self.calls.append((key, target, payload))
        if self.fail_times:
            self.fail_times -= 1
            raise ConnectionError("simulated outage")
        self.effects[key] = payload  # same key twice is one effect
        return {"ok": True}


def as_role(conn, role):
    conn.execute("reset role")
    conn.execute(f"set local role {role}")


def denied(conn, fn, *args):
    """Run fn in a savepoint and assert Postgres refused it with 42501, leaving the outer transaction usable."""
    with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
        fn(conn, *args)


@pytest.fixture
def db():
    try:
        conn = psycopg.connect(DB_URL, connect_timeout=3)
    except psycopg.OperationalError as e:
        if os.environ.get("CI"):
            pytest.fail(f"database not reachable in CI: {e}")
        pytest.skip(f"database not reachable: {e}")
    conn.execute("grant warden_worker, warden_approver, warden_applier to current_user with set true, inherit false")  # rolled back
    conn.execute("set local role warden_owner")
    conn.execute("delete from warden.agents")
    sync(conn, SKILLS)
    yield conn
    conn.rollback()
    conn.close()


@pytest.fixture
def proposal(db, monkeypatch):
    """One pending proposal staged by the real github-digest flow (mock model)."""
    monkeypatch.setattr(litellm, "completion", lambda **kw: REAL_COMPLETION(model=kw["model"], messages=kw["messages"], mock_response=json.dumps(REPLY)))
    as_role(db, "warden_worker")
    run_id, _ = run_digest(db, FixtureReader(SKILLS / "github-digest" / "fixtures"), "demo-repo", "claude-sonnet-4-5", f"evt-{uuid.uuid4()}")
    db.execute("reset role")
    return db.execute("select proposal_id from staging.proposals where run_id = %s", (run_id,)).fetchone()[0]


def work_items(db):
    db.execute("reset role")
    return db.execute("select external_ref, owner, status from work.work_items").fetchall()


def test_approve_apply_dispatch_end_to_end(db, proposal):
    as_role(db, "warden_approver")
    consent_id = approve(db, proposal)
    assert consent_id is not None

    assert work_items(db) == []  # approval alone writes nothing canonical
    as_role(db, "warden_applier")
    apply(db, proposal)
    assert work_items(db) == [("demo-repo#1", "asha", "open")]
    status, used = db.execute("select p.status, c.used_at is not null from staging.proposals p join warden.consents c using (proposal_id) where p.proposal_id = %s", (proposal,)).fetchone()
    assert (status, used) == ("applied", True)
    assert [r[0] for r in db.execute("select action from warden.audit_log where proposal_id = %s order by audit_id", (proposal,))] == ["consent_granted", "apply"]

    api = MockApi()
    as_role(db, "warden_applier")
    assert dispatch_outbox(db, api) == 1
    outbox_id, status, attempts = db.execute("select outbox_id::text, status, attempts from warden.outbox where proposal_id = %s", (proposal,)).fetchone()
    assert (status, attempts) == ("sent", 1)
    assert list(api.effects) == [outbox_id]  # the idempotency key is the outbox_id
    assert dispatch_outbox(db, api) == 0 and len(api.calls) == 1  # a sent row is never sent again


def make_due(db):
    as_role(db, "warden_owner")
    db.execute("update warden.outbox set next_attempt_at = now()")
    as_role(db, "warden_applier")


def applied(db, ref, title, **more):
    """An approved and applied proposal, so its outbox row is waiting."""
    as_role(db, "warden_owner")
    pid = db.execute("insert into staging.proposals (run_id, agent_role, payload) values (gen_random_uuid(), 'agent_github_digest', %s) returning proposal_id",
                     (Jsonb({"external_ref": ref, "title": title, **more}),)).fetchone()[0]
    as_role(db, "warden_approver")
    approve(db, pid)
    as_role(db, "warden_applier")
    apply(db, pid)
    return pid


def test_older_update_is_never_sent_after_a_newer_one(db):
    applied(db, "o#1", "OLD")
    applied(db, "o#1", "NEW")
    applied(db, "o#2", "OTHER")
    titles, failures = [], ["blip"]

    def send(key, target, payload):
        if payload["title"] == "OLD" and failures:
            raise ConnectionError(failures.pop())
        titles.append(payload["title"])
        return {}
    dispatch_outbox(db, send)
    assert titles == ["OTHER"]  # NEW waits for OLD, other items do not
    make_due(db)
    dispatch_outbox(db, send)
    assert titles == ["OTHER", "OLD", "NEW"]


def test_a_second_digest_may_replace_the_title_warden_wrote_before(db, caplog):
    issue = {"title": "old", "state": "open", "assignees": []}

    def github(request):
        if request.method == "PATCH":
            issue.update(json.loads(request.content))
        return httpx.Response(200, json=issue)

    sender = GitHubSender(lambda: "t", {"o": "org/o"}, httpx.Client(transport=httpx.MockTransport(github)))
    seen = {"title": "old", "state": "open", "assignee": None}
    for title in ("A", "B"):  # both staged before either was sent
        applied(db, "o#1", title, seen=seen)
    dispatch_outbox(db, sender)
    assert issue["title"] == "B"
    issue["title"] = "a person's title"
    applied(db, "o#1", "C", seen=seen)
    dispatch_outbox(db, sender)
    assert issue["title"] == "a person's title" and "changed outside Warden" in caplog.text


def test_rollback_undoes_applied_changes_newest_first_here_and_on_github(db, monkeypatch, capsys):
    ref = f"o#{uuid.uuid4().int % 10**9 + 1}"
    issue = {"title": "on GitHub", "state": "open", "assignees": []}

    def github(request):
        if request.method == "PATCH":
            issue.update(json.loads(request.content))
        return httpx.Response(200, json=issue)

    def item():
        as_role(db, "warden_owner")
        row = db.execute("select title from work.work_items where external_ref = %s", (ref,)).fetchone()
        as_role(db, "warden_approver")
        return row

    def rollback(pid, answer="y"):
        monkeypatch.setattr("builtins.input", lambda _: answer)
        as_role(db, "warden_approver")
        code = _rollback(db, pid)
        as_role(db, "warden_applier")
        return code, capsys.readouterr().out

    sender = GitHubSender(lambda: "t", {"o": "org/o"}, httpx.Client(transport=httpx.MockTransport(github)))
    seen = {"title": "on GitHub", "state": "open", "assignee": None}
    first = applied(db, ref, "A", seen=seen)
    code, out = rollback(first)
    assert code == 1 and "not been sent" in out
    second = applied(db, ref, "B", seen=seen)
    dispatch_outbox(db, sender)
    assert issue["title"] == "B"

    code, out = rollback(first)
    assert code == 1 and "newer" in out
    code, out = rollback(second, answer="")
    assert code == 1 and item() == ("B",) and '"title": "B" -> "A"' in out  # shown, declined, nothing written
    code, out = rollback(second)
    assert code == 0 and item() == ("A",)
    as_role(db, "warden_applier")
    dispatch_outbox(db, sender)
    assert issue["title"] == "A"
    code, out = rollback(first)
    assert code == 0 and item() is None and "removes the work item" in out  # Warden did not know the item before
    as_role(db, "warden_applier")
    dispatch_outbox(db, sender)
    assert issue["title"] == "on GitHub"


def test_rollback_after_failed_and_partly_done_sends(db):
    issue = {"title": "old", "state": "closed", "state_reason": "not_planned", "assignees": [{"login": "asha"}]}
    refuse = ["ben"]

    def github(request):
        if request.method == "PATCH":
            change = json.loads(request.content)
            if "assignees" in change:
                change["assignees"] = [{"login": a} for a in change["assignees"] if a not in refuse]
            issue.update(change)
        return httpx.Response(200, json=issue)

    def rollback(pid):
        as_role(db, "warden_approver")
        plan = gate.rollback(db, pid)
        as_role(db, "warden_applier")
        return plan

    sender = GitHubSender(lambda: "t", {"o": "org/o"}, httpx.Client(transport=httpx.MockTransport(github)))
    old = {"title": "old", "status": "cancelled", "owner": "asha"}

    pid = applied(db, "o#88", "New", status="open", owner="ben")
    assert dispatch_outbox(db, sender) == 0 and issue["title"] == "New"  # the title went through, the assignee did not
    refuse.clear()
    make_due(db)
    assert dispatch_outbox(db, sender) == 1
    assert rollback(pid)["github"] == old  # both tries together
    dispatch_outbox(db, sender)
    assert (issue["title"], issue["state"], issue["state_reason"], issue["assignees"]) == ("old", "closed", "not_planned", [{"login": "asha"}])

    refuse.append("ben")
    pid = applied(db, "o#88", "New", status="open", owner="ben")
    for _ in range(gate.MAX_ATTEMPTS):
        make_due(db)
        dispatch_outbox(db, sender)
    plan = rollback(pid)
    assert plan["github"] == old and "by hand" in plan["github_note"]
    assert dispatch_outbox(db, sender) == 1 and issue["title"] == "old"  # the failed row no longer blocks the item
    applied(db, "o#88", "Next")
    dispatch_outbox(db, sender)
    assert issue["title"] == "Next"


def test_an_apply_waits_for_a_rollback_of_the_same_item():
    """Two real sessions, so this one commits. Without the lock the audit row of the second apply holds the undone state."""
    try:
        one = psycopg.connect(DB_URL, connect_timeout=3, autocommit=True)
    except psycopg.OperationalError as e:
        if os.environ.get("CI"):
            pytest.fail(f"database not reachable in CI: {e}")
        pytest.skip(f"database not reachable: {e}")
    ref, ids = f"race-{uuid.uuid4()}#1", []
    with one, psycopg.connect(DB_URL, autocommit=True) as two:
        for conn in (one, two):
            conn.execute("set role warden_owner")
        try:
            for title in ("P1", "P2"):
                ids.append(one.execute("insert into staging.proposals (agent_role, payload) values ('agent_github_digest', %s) returning proposal_id",
                                       (Jsonb({"external_ref": ref, "title": title}),)).fetchone()[0])
                approve(one, ids[-1])
            apply(one, ids[0])
            one.execute("update warden.outbox set status = 'sent', response = '{}' where proposal_id = %s", (ids[0],))
            with ThreadPoolExecutor(1) as pool:
                with one.transaction():
                    gate.rollback(one, ids[0])
                    second = pool.submit(apply, two, ids[1])
                    time.sleep(0.5)
                    assert not second.done()
                second.result(timeout=10)
            assert one.execute("select before from warden.audit_log where proposal_id = %s and action = 'apply'", (ids[1],)).fetchone()[0] is None
        finally:
            for table in ("warden.outbox", "warden.audit_log", "warden.consents", "staging.proposals"):
                one.execute(f"delete from {table} where proposal_id = any(%s)", (ids,))
            one.execute("delete from work.work_items where external_ref = %s", (ref,))


def test_rollback_leaves_a_newer_github_edit_alone_and_never_writes_a_redacted_title(db):
    issue = {"title": "ask asha@example.com", "state": "open", "assignees": []}

    def github(request):
        if request.method == "PATCH":
            issue.update(json.loads(request.content))
        return httpx.Response(200, json=issue)

    sender = GitHubSender(lambda: "t", {"o": "org/o"}, httpx.Client(transport=httpx.MockTransport(github)))
    pid = applied(db, "o#77", "A")
    dispatch_outbox(db, sender)
    as_role(db, "warden_approver")
    assert "by hand" in gate.rollback(db, pid)["github_note"]  # the log holds the old title redacted
    as_role(db, "warden_applier")
    assert dispatch_outbox(db, sender) == 0 and issue["title"] == "A"

    issue["title"] = "plain"
    pid = applied(db, "o#77", "B")
    dispatch_outbox(db, sender)
    issue["title"] = "a person's title"
    as_role(db, "warden_approver")
    gate.rollback(db, pid)
    as_role(db, "warden_applier")
    dispatch_outbox(db, sender)
    assert issue["title"] == "a person's title"


@pytest.mark.parametrize("response", [{"at": datetime.datetime(2026, 1, 1)}, {"x": float("nan")}, {"x": "\ud800"}, {("a", 1): 1}])
def test_a_response_that_cannot_be_stored_is_still_one_send(db, response):
    pid = applied(db, "o#3", "T")
    calls = []

    def send(*a):
        calls.append(a)
        return response
    assert dispatch_outbox(db, send) == 1
    dispatch_outbox(db, send)
    assert len(calls) == 1
    assert db.execute("select status, attempts from warden.outbox where proposal_id = %s", (pid,)).fetchone() == ("sent", 1)


def test_sender_error_is_redacted(db):
    pid = applied(db, "o#4", "T")
    token = "ghs_" + "A" * 24

    def send(*a):
        raise ConnectionError(f"401 for Authorization: Bearer {token}")
    dispatch_outbox(db, send)
    stored = str(db.execute("select response from warden.outbox where proposal_id = %s", (pid,)).fetchone())
    assert token not in stored and "ConnectionError" in stored


class SameConnection:
    """Lets the command use the test's rolled-back transaction instead of a login of its own."""

    def __init__(self, db):
        self.db = db

    def __enter__(self):
        return self.db

    def __exit__(self, *a):
        return False


def test_approver_sees_the_change_and_must_confirm(db, monkeypatch, capsys):
    applied(db, "o#5", "Before")
    as_role(db, "warden_owner")
    pid = db.execute("insert into staging.proposals (agent_role, payload) values ('agent_github_digest', %s) returning proposal_id",
                     (Jsonb({"external_ref": "o#5", "title": "After\x1b[2J"}),)).fetchone()[0]
    monkeypatch.setenv("WARDEN_APPROVER_DATABASE_URL", "unused")
    monkeypatch.setattr(psycopg, "connect", lambda *a, **k: SameConnection(db))

    def status():
        return db.execute("select status from staging.proposals where proposal_id = %s", (pid,)).fetchone()[0]
    as_role(db, "warden_approver")
    assert main(["list"]) == 0
    assert str(pid) in capsys.readouterr().out
    monkeypatch.setattr("builtins.input", lambda _: "")
    assert main(["approve", str(pid)]) == 1 and status() == "pending"
    out = capsys.readouterr().out
    assert '"Before" -> "After' in out and "\x1b" not in out
    monkeypatch.setattr("builtins.input", lambda _: "y")
    assert main(["approve", str(pid)]) == 0 and status() == "approved"
    capsys.readouterr()
    assert main(["list"]) == 0
    assert f"{pid}" in (listed := capsys.readouterr().out) and "approved, not applied" in listed
    assert main(["reject", str(pid)]) == 0 and status() == "rejected"
    assert main(["approve", str(uuid.uuid4())]) == 1


def test_apply_without_consent_is_denied(db, proposal):
    as_role(db, "warden_applier")
    denied(db, apply, proposal)
    assert work_items(db) == []


def test_mutated_payload_is_rejected(db, proposal):
    as_role(db, "warden_approver")
    approve(db, proposal)
    as_role(db, "warden_owner")
    db.execute("update staging.proposals set payload = jsonb_set(payload, '{owner}', '\"mallory\"') where proposal_id = %s", (proposal,))
    as_role(db, "warden_applier")
    denied(db, apply, proposal)
    assert work_items(db) == []


def test_each_login_can_only_call_its_own_function(db, proposal):
    as_role(db, "warden_worker")
    denied(db, approve, proposal)
    denied(db, apply, proposal)
    as_role(db, "warden_applier")
    denied(db, approve, proposal)
    as_role(db, "warden_approver")
    denied(db, apply, proposal)


def test_failed_send_is_retried_with_the_same_key(db, proposal):
    as_role(db, "warden_approver")
    approve(db, proposal)
    as_role(db, "warden_applier")
    apply(db, proposal)
    api = MockApi(fail_times=1)
    assert dispatch_outbox(db, api) == 0  # outage: row stays pending, attempt recorded
    assert db.execute("select status, attempts from warden.outbox where proposal_id = %s", (proposal,)).fetchone() == ("pending", 1)
    assert dispatch_outbox(db, api) == 0 and len(api.calls) == 1  # not due yet
    make_due(db)
    assert dispatch_outbox(db, api) == 1
    assert len({c[0] for c in api.calls}) == 1 and len(api.calls) == 2  # two tries, one key, one effect
    assert len(api.effects) == 1


def test_a_row_that_keeps_failing_is_marked_failed_and_dropped(db, proposal):
    as_role(db, "warden_approver")
    approve(db, proposal)
    as_role(db, "warden_applier")
    apply(db, proposal)
    api = MockApi(fail_times=99)
    for _ in range(5):
        dispatch_outbox(db, api)
        make_due(db)
    assert db.execute("select status, attempts from warden.outbox where proposal_id = %s", (proposal,)).fetchone() == ("failed", 5)
    dispatch_outbox(db, api)
    assert len(api.calls) == 5  # no further tries
    outbox_id = db.execute("select outbox_id from warden.outbox where proposal_id = %s", (proposal,)).fetchone()[0]
    requeue(db, outbox_id)
    api.fail_times = 0
    assert dispatch_outbox(db, api) == 1


def test_commands_read_only_their_own_login(monkeypatch, capsys):
    monkeypatch.setenv("WARDEN_WORKER_DATABASE_URL", "postgresql://warden_worker@localhost/none")
    monkeypatch.delenv("WARDEN_APPROVER_DATABASE_URL", raising=False)
    monkeypatch.delenv("WARDEN_APPLIER_DATABASE_URL", raising=False)

    def no_connect(*a, **k):
        raise AssertionError("must not connect without its own login")
    monkeypatch.setattr(psycopg, "connect", no_connect)
    pid = str(uuid.uuid4())
    assert main(["approve", pid]) == 2
    assert "WARDEN_APPROVER_DATABASE_URL" in capsys.readouterr().out
    assert main(["apply", pid]) == 2
    assert "WARDEN_APPLIER_DATABASE_URL" in capsys.readouterr().out
