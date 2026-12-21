"""W2.6 gate: approve then apply works, apply without consent is denied, a mutated payload is rejected,
and the outbox dispatcher sends each effect with its outbox_id as the idempotency key.

Seams: warden.gate.approve / apply / dispatch_outbox and the `warden approve` / `warden apply` commands.
Each role is entered with SET LOCAL ROLE from a session that was granted the roles for this test only;
everything is rolled back. Real-login checks through the pooler live in test_pooler_wall.py.
"""
import json
import os
import uuid
from pathlib import Path

import litellm
import psycopg
import pytest
from conftest import DB_URL

from warden.agents.github_digest import FixtureReader, run_digest
from warden.cli import main
from warden.gate import apply, approve, dispatch_outbox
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
    assert db.execute("select status, attempts from warden.outbox where proposal_id = %s", (proposal,)).fetchone() == ("failed", 5)
    dispatch_outbox(db, api)
    assert len(api.calls) == 5  # no further tries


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
