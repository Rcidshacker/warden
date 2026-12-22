"""W1.6: S4 (real worker login) and S9 (the wall holds through the Supabase pooler).

Runs against hosted warden-dev with the real login roles. Needs WARDEN_<ROLE>_DB_PASSWORD in the
environment (loaded from .env by the caller); skipped otherwise. Every write is rolled back.
WARDEN_POOLER_HOST / WARDEN_PROJECT_REF default to the warden-dev values.
"""
import os
from urllib.parse import quote

import psycopg
import pytest
from psycopg import errors

from warden.gate import dispatch_outbox

HOST = os.environ.get("WARDEN_POOLER_HOST", "aws-2-us-east-1.pooler.supabase.com")
REF = os.environ.get("WARDEN_PROJECT_REF", "cglwpdcdmypmtpddzmoc")
MODES = [("session", 5432), ("transaction", 6543)]


def _connect(role: str, port: int) -> psycopg.Connection:
    pw = os.environ.get(f"WARDEN_{role.upper()}_DB_PASSWORD")
    if not pw:
        pytest.skip(f"WARDEN_{role.upper()}_DB_PASSWORD not set")
    url = f"postgresql://warden_{role}.{REF}:{quote(pw, safe='')}@{HOST}:{port}/postgres?sslmode=require"
    return psycopg.connect(url, connect_timeout=15)


def _denied(conn: psycopg.Connection, sql: str) -> None:
    with pytest.raises(errors.InsufficientPrivilege):
        conn.execute(sql)
    conn.rollback()


@pytest.mark.parametrize("mode,port", MODES)
def test_worker_wall(mode, port):
    with _connect("worker", port) as c:
        assert c.execute("select current_user").fetchone()[0] == "warden_worker"
        # S4: the worker cannot become applier, approver, reader or owner
        for role in ("warden_applier", "warden_approver", "warden_reader", "warden_owner"):
            _denied(c, f"set role {role}")
        # base worker has no grants on canonical, staging or consent objects
        _denied(c, "select * from work.work_items")
        _denied(c, "select * from warden.consents")
        _denied(c, "select warden.apply_proposal(gen_random_uuid())")
        _denied(c, "select warden.grant_consent(gen_random_uuid())")
        # it can enter its agent role, and there the wall holds
        c.execute("set local role agent_github_digest")
        assert c.execute("select current_user").fetchone()[0] == "agent_github_digest"
        with pytest.raises(errors.InsufficientPrivilege):
            c.execute("select * from work.work_items")
        c.rollback()
        c.execute("set local role agent_github_digest")
        with pytest.raises(errors.InsufficientPrivilege):
            c.execute("update work.work_items set status = 'done'")
        c.rollback()
        c.execute("set local role agent_github_digest")
        with pytest.raises(errors.InsufficientPrivilege):
            c.execute("insert into warden.consents (proposal_id, payload_sha256, approver, expires_at) "
                      "values (gen_random_uuid(), 'x', 'agent', now() + interval '1 hour')")
        c.rollback()
        # S9: no role state leaks past the transaction through the pooler
        c.execute("set local role agent_github_digest")
        c.rollback()
        assert c.execute("select current_user").fetchone()[0] == "warden_worker"
    # a fresh pooled connection starts as the worker, not as the agent
    with _connect("worker", port) as c2:
        assert c2.execute("select current_user").fetchone()[0] == "warden_worker"


@pytest.mark.parametrize("mode,port", MODES)
def test_agent_can_only_stage_its_own_pending_proposal(mode, port):
    with _connect("worker", port) as c:
        c.execute("set local role agent_github_digest")
        c.execute("insert into staging.proposals (agent_role, payload) values ('agent_github_digest', '{\"title\":\"t\"}')")
        with pytest.raises(errors.InsufficientPrivilege):
            c.execute("insert into staging.proposals (agent_role, payload, status) "
                      "values ('agent_github_digest', '{\"title\":\"t\"}', 'approved')")
        c.rollback()  # the pending insert never persists


@pytest.mark.parametrize("mode,port", MODES)
def test_other_logins_have_only_their_grants(mode, port):
    with _connect("applier", port) as c:
        with pytest.raises(errors.InsufficientPrivilege, match="no approved proposal"):
            c.execute("select warden.apply_proposal(gen_random_uuid())")
        c.rollback()
        _denied(c, "select warden.grant_consent(gen_random_uuid())")
        _denied(c, "select * from work.work_items")
    with _connect("approver", port) as c:
        with pytest.raises(errors.NoDataFound, match="no pending proposal"):
            c.execute("select warden.grant_consent(gen_random_uuid())")  # permitted, but no such proposal
        c.rollback()
        _denied(c, "select warden.apply_proposal(gen_random_uuid())")
        _denied(c, "select * from work.work_items")
    with _connect("reader", port) as c:
        _denied(c, "select * from work.work_items")
        _denied(c, "select * from staging.proposals")
        _denied(c, "select * from warden.consents")


@pytest.mark.parametrize("mode,port", MODES)
def test_week2_worker_surface(mode, port):
    with _connect("worker", port) as c:
        run_id = c.execute("insert into warden.runs (agent_name, trigger_event_id, status) values ('pooler-test', gen_random_uuid()::text, 'failed') returning run_id").fetchone()[0]
        assert c.execute("select status from warden.runs where run_id = %s", (run_id,)).fetchone() == ("failed",)
        c.execute("select * from warden.decided_runs()").fetchall()
        c.rollback()  # the run never persists
        for sql in ("update warden.runs set status = 'succeeded'", "delete from warden.runs", "update warden.agents set status = 'active'",
                    "select * from warden.outbox", "select warden.requeue_outbox(gen_random_uuid())",
                    "select * from warden.proposal_preview(gen_random_uuid())"):
            _denied(c, sql)


@pytest.mark.parametrize("mode,port", MODES)
def test_week2_applier_and_approver_surface(mode, port):
    def never(*args):
        raise AssertionError("nothing may be sent from this test")

    with _connect("applier", port) as c:
        if c.execute("select count(*) from warden.outbox where status = 'pending'").fetchone()[0] == 0:
            assert dispatch_outbox(c, never) == 0  # the dispatcher's first query runs on the real login
        with pytest.raises(errors.NoDataFound, match="no failed outbox row"):
            c.execute("select warden.requeue_outbox(gen_random_uuid())")
        c.rollback()
        for sql in ("update warden.outbox set payload = '{}'", "delete from warden.outbox", "select * from warden.runs",
                    "select * from warden.proposal_preview(gen_random_uuid())"):
            _denied(c, sql)
    with _connect("approver", port) as c:
        assert c.execute("select * from warden.proposal_preview(gen_random_uuid())").fetchall() == []
        c.rollback()
        for sql in ("select * from warden.outbox", "select warden.requeue_outbox(gen_random_uuid())", "select * from warden.decided_runs()"):
            _denied(c, sql)
