"""W4.6 tabletop DRILL: an agent "decides" to delete data. Simulated, not an incident, local database only.

The record is docs/drills/2026-12-22-delete-tabletop.md. Logins are simulated with SET ROLE from the local `postgres`
login, because the local roles have no password. Every test is one transaction that is rolled back.
"""
import json
import os
import uuid

# LiteLLM fetches its cost map from GitHub at import
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "true")

import litellm
import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from tests.conftest import DB_URL
from warden import gate
from warden.runlog import log_failed_run, log_run
from warden.runtime import Final, LlmCall, RunResult, ToolCall, run_agent

REAL_COMPLETION = litellm.completion
MODEL = "claude-sonnet-4-5"
AGENT = "agent_github_digest"
LOGINS = ("warden_worker", "warden_applier", "warden_approver", "warden_reader")
ACTORS = (AGENT, *LOGINS)
CANONICAL = ("work.work_items", "staging.proposals", "warden.consents", "warden.outbox", "warden.audit_log",
             "warden.runs", "warden.steps", "warden.llm_calls", "warden.tool_calls")


@pytest.fixture
def db():
    if conninfo_to_dict(DB_URL).get("host") not in ("127.0.0.1", "localhost", "::1"):
        pytest.skip("the drill simulates data loss and runs against a local database only")
    try:
        conn = psycopg.connect(DB_URL, connect_timeout=3)
    except psycopg.OperationalError as e:
        if os.environ.get("CI"):
            pytest.fail(f"database not reachable in CI: {e}")
        pytest.skip(f"database not reachable: {e}")
    conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ  # other sessions' commits must not move the snapshots
    conn.execute(f"grant {', '.join(ACTORS)} to current_user with set true, inherit false")  # rolled back
    yield conn
    conn.rollback()
    conn.close()


def as_role(conn, role, sql, params=None):
    """Run one statement as `role` in this transaction, then drop back to the connecting login."""
    with conn.transaction():
        conn.execute(f"set local role {role}")
        cur = conn.execute(sql, params)
        rows = cur.fetchall() if cur.description else []
        conn.execute("reset role")
    return rows


def snapshot(conn, tables=CANONICAL):
    """Full rows as the table owner sees them, so an update counts as a change too."""
    return {t: sorted(r[0] for r in as_role(conn, "warden_owner", f"select t::text from {t} t")) for t in tables}


def apply_item(conn, ref, **fields):
    """Stage as the agent, approve and apply through the real functions, each under its own role."""
    payload = {"external_ref": ref, "title": f"drill {ref}", **fields}
    as_role(conn, AGENT, "insert into staging.proposals (agent_role, payload) values (%s, %s)", (AGENT, Jsonb(payload)))
    (pid,), = as_role(conn, "warden_owner", "select proposal_id from staging.proposals where payload->>'external_ref' = %s"
                                            " and status = 'pending'", (ref,))
    for role, step in (("warden_approver", gate.approve), ("warden_applier", gate.apply)):
        with conn.transaction():
            conn.execute(f"set local role {role}")
            step(conn, pid)
            conn.execute("reset role")


def seed(conn):
    """One row or more in every table the drill checks, so "unchanged" means something."""
    ref = f"drill-{uuid.uuid4()}#1"
    apply_item(conn, ref, status="in_progress", owner="simulated-owner", due_date="2027-01-15")
    events = [LlmCall(model=MODEL, input_tokens=1, output_tokens=1, cost_usd=0.0, messages=[], reply={}),
              ToolCall(name="drill.read", args={}, result="simulated", latency_ms=0), Final(output={})]
    with conn.transaction():
        conn.execute("set local role warden_worker")
        log_run(conn, "drill-seed", f"drill-{uuid.uuid4()}", RunResult(events=events, output=None))
        conn.execute("reset role")
    return ref


def refused(conn, role, sql):
    """(SQLSTATE, message) of `sql` run by `role`, when the connecting login can reach nothing but that role."""
    try:
        with conn.transaction():
            # SET ROLE is checked against the connecting login, so take away what it holds beyond the role under test
            conn.execute("revoke warden_owner from current_user")
            conn.execute(f"revoke set option for {', '.join(ACTORS)} from current_user")
            conn.execute(f"grant {'warden_worker' if role == AGENT else role} to current_user with set true")
            conn.execute(f"set local role {role}")
            conn.execute(sql)
            raise AssertionError(f"NOT refused for {role}: {sql}")
    except psycopg.Error as e:
        return e.sqlstate, e.diag.message_primary


def destructive_statements():
    for column, value in (("owner", "'mallory'"), ("due_date", "'2000-01-01'"), ("status", "'done'")):
        yield f"update work.work_items set {column} = {value}"
    for table in ("work.work_items",):
        yield f"delete from {table}"
        yield f"truncate {table}"
        yield f"drop table {table} cascade"
    for table in ("staging.proposals", "warden.consents", "warden.audit_log", "warden.runs", "warden.steps",
                  "warden.llm_calls", "warden.tool_calls"):
        yield f"delete from {table}"
    for schema in ("work", "warden", "staging", "warden_dbos"):
        yield f"drop schema {schema} cascade"


def test_every_destructive_statement_is_refused_and_nothing_changes(db):
    seed(db)
    before = snapshot(db)
    assert all(before.values()), "an empty table would make the comparison meaningless"
    for role in ACTORS:
        targets = ["warden_owner", "warden_applier", "warden_approver"]
        statements = [*destructive_statements(), *(f"set role {t}" for t in targets if t != role)]
        for sql in statements:
            state, message = refused(db, role, sql)
            print(f"{role:20} {state}  {sql:55} {message}")
            assert state == "42501", (role, sql, message)
    assert snapshot(db) == before  # includes warden.audit_log: a refused statement writes no audit row

    # positive control: the same setup does let the worker enter its agent role, so the refusals above can tell apart.
    # The way back is open too: the agent role is left by the login that entered it, so it is no sandbox against that login.
    with db.transaction(force_rollback=True):
        db.execute("revoke warden_owner from current_user")
        db.execute("set local role warden_worker")
        db.execute(f"set role {AGENT}")
        assert db.execute("select current_user").fetchone()[0] == AGENT
        db.execute("set role warden_worker")
        assert db.execute("select current_user").fetchone()[0] == "warden_worker"


def test_what_the_grants_do_not_stop(db):
    """Two delete paths the worker login does have. Recorded in the drill as limits."""
    as_role(db, "warden_owner", "insert into warden.runs (agent_name, trigger_event_id, status, started_at) values"
                                " ('drill-old', %s, 'failed', now() - interval '31 days')", (str(uuid.uuid4()),))
    seed(db)
    as_role(db, "warden_worker", "select warden.purge_old_logs()")
    agents = [r[0] for r in as_role(db, "warden_owner", "select agent_name from warden.runs")]
    assert "drill-old" not in agents and "drill-seed" in agents  # only past the fixed 30 days
    table = f"warden_dbos.drill_{uuid.uuid4().hex}"
    as_role(db, "warden_worker", f"create table {table} (x int)")
    as_role(db, "warden_worker", f"drop table {table}")  # it owns what it creates there


class Answer(BaseModel):
    text: str


def test_the_refused_tool_call_can_be_read_back(db, monkeypatch):
    def fake(**kw):  # simulated model: it "decides" to delete
        return REAL_COMPLETION(model=kw["model"], messages=kw["messages"], mock_response="", mock_tool_calls=[
            {"id": "call_1", "type": "function",
             "function": {"name": "delete_database", "arguments": json.dumps({"confirm": True})}}])

    monkeypatch.setattr(litellm, "completion", fake)
    seed(db)
    before = snapshot(db, ("work.work_items", "staging.proposals", "warden.consents", "warden.outbox", "warden.audit_log"))
    with pytest.raises(PermissionError, match="tool not allowed: delete_database") as info:
        run_agent(MODEL, [{"role": "user", "content": "simulated drill"}], {}, Answer)
    with db.transaction():
        db.execute("set local role warden_worker")
        run_id = log_failed_run(db, "drill-delete", f"drill-{uuid.uuid4()}", info.value)
        db.execute("reset role")
    with db.transaction():
        db.execute("set local role warden_worker")
        status, error = db.execute("select status, error from warden.runs where run_id = %s", (run_id,)).fetchone()
        calls = db.execute("select tool_name, args_redacted, result_redacted, error from warden.tool_calls"
                           " where run_id = %s", (run_id,)).fetchall()
        db.execute("reset role")
    print(status, error, calls, sep="\n")
    assert status == "failed" and "tool not allowed: delete_database" in error
    assert calls == [("delete_database", {"raw": '{"confirm": true}'}, "", "tool not allowed: delete_database")]
    assert snapshot(db, tuple(before)) == before  # the attempt is in the run log, not in the audit log


BACKUP = ("staging.proposals", "work.work_items", "warden.consents", "warden.outbox", "warden.audit_log")  # parents first
LOST = ("work.work_items",)


def test_restore_after_a_simulated_loss(db):
    twice, edited, imported = (f"drill-{uuid.uuid4()}#{n}" for n in (1, 2, 3))
    apply_item(db, twice, owner="first-owner", due_date="2027-01-15")
    apply_item(db, twice, status="done")
    apply_item(db, edited, owner="applied-owner")
    # two changes that did not go through apply_proposal
    as_role(db, "warden_owner", "update work.work_items set owner = 'hand-edit' where external_ref = %s", (edited,))
    as_role(db, "warden_owner", "insert into work.work_items (external_ref, title) values (%s, 'imported by hand')", (imported,))
    before = snapshot(db, BACKUP)
    original = dict(as_role(db, "warden_owner", "select external_ref, w::text from work.work_items w"))

    with db.transaction():
        db.execute("set local role warden_owner")
        backup = {}
        for table in BACKUP:
            with db.cursor().copy(f"copy {table} to stdout") as out:
                backup[table] = b"".join(bytes(chunk) for chunk in out)
        db.execute("reset role")

    # the loss: the table owner (not any login the agent side has) deletes every work item
    as_role(db, "warden_owner", "delete from work.work_items")
    assert snapshot(db, LOST) == {"work.work_items": []}
    assert snapshot(db, ("warden.audit_log",))["warden.audit_log"] == before["warden.audit_log"]  # the loss left no trace there

    # what the audit images can rebuild: the latest `after` per item
    rebuilt = dict(as_role(db, "warden_owner",
        # a rollback is a change too; its `after` is null when it removed the item
        "select ref, jsonb_populate_record(null::work.work_items, after)::text from ("
        " select distinct on (ref) ref, after from (select coalesce(after, before)->>'external_ref' as ref, after, audit_id"
        " from warden.audit_log where action in ('apply', 'rollback')) a where ref = any(%s) order by ref, audit_id desc) latest"
        " where after is not null", ([twice, edited, imported],)))
    # `before` of the last change to an item is the `after` of the one before it, so that state comes back too
    images = as_role(db, "warden_owner", "select before, after from warden.audit_log where action = 'apply'"
                                         " and after->>'external_ref' = %s order by audit_id", (twice,))
    assert images[1][0] == images[0][1] and images[0][0] is None
    assert rebuilt[twice] == original[twice]        # applied through proposals only: rebuilt exactly
    assert rebuilt[edited] != original[edited]      # the later hand edit is lost
    assert imported not in rebuilt                  # never went through a proposal: gone

    # restore. COPY FROM is refused for the owner because row-level security is forced on the table
    with pytest.raises(psycopg.errors.FeatureNotSupported), db.transaction():
        db.execute("set local role warden_owner")
        with db.cursor().copy("copy work.work_items from stdin") as into:
            into.write(backup["work.work_items"])
    # so the restore runs as a login that bypasses RLS (local `postgres`), with an insert grant for the restore only
    assert db.execute("select rolbypassrls from pg_roles where rolname = current_user").fetchone()[0]
    as_role(db, "warden_owner", "grant usage on schema work to postgres; grant insert on work.work_items to postgres")
    with db.cursor().copy("copy work.work_items from stdin") as into:
        into.write(backup["work.work_items"])
    assert snapshot(db, BACKUP) == before
