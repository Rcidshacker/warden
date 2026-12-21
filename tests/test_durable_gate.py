"""W2.7 gate: an approval wait survives kill -9, and a decision made while the worker is dead still wakes the run.

Needs the local Supabase DB. Seam: the gate workflow plus relay in warden.worker, driven through a real subprocess.
Setup is committed (the worker is another process) and removed in teardown.
"""
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import psycopg
import pytest
from conftest import DB_URL, LOG_URL
from psycopg.types.json import Jsonb

pytestmark = pytest.mark.usefixtures("spike_table")
WORKER = str(Path(__file__).with_name("dbos_gate_worker.py"))


@pytest.fixture
def db():
    c = psycopg.connect(DB_URL, autocommit=True, connect_timeout=3)
    c.execute("grant warden_worker, warden_approver to current_user with set true, inherit false")  # undone below
    ids = []
    yield c, ids
    with c.transaction():
        c.execute("set local role warden_owner")  # only the owner path may touch these tables
        for run_id in ids:
            c.execute("delete from warden.audit_log where proposal_id in (select proposal_id from staging.proposals where run_id = %s)", (run_id,))
            c.execute("delete from warden.consents where proposal_id in (select proposal_id from staging.proposals where run_id = %s)", (run_id,))
            c.execute("delete from staging.proposals where run_id = %s", (run_id,))
    c.execute("revoke warden_worker, warden_approver from current_user")
    c.close()


def stage(db, run_id, n=1):
    conn, ids = db
    ids.append(run_id)
    with conn.transaction():
        conn.execute("set local role warden_owner")
        return [conn.execute("insert into staging.proposals (run_id, agent_role, payload) values (%s, 'agent_github_digest', %s) returning proposal_id", (run_id, Jsonb({"external_ref": "gate#1", "title": "t"}))).fetchone()[0] for _ in range(n)]


def decide(db, fn, proposal_id):
    conn, _ = db
    with conn.transaction():
        conn.execute("set local role warden_approver")
        conn.execute(f"select warden.{fn}(%s)", (proposal_id,))


def run_worker(mode, run_id):
    env = {**os.environ, "WARDEN_SPIKE_DB_URL": DB_URL, "WARDEN_SPIKE_LOG_URL": LOG_URL}
    out = tempfile.TemporaryFile("w+", encoding="utf-8")  # noqa: SIM115 - outlives this function
    return subprocess.Popen([sys.executable, WORKER, mode, run_id], env=env, stdout=out, stderr=subprocess.STDOUT, text=True), out


def finish(p, out, timeout):
    p.wait(timeout=timeout)
    out.seek(0)
    return out.read()


def waiting_then_kill(run_id):
    p, out = run_worker("start", run_id)
    deadline = time.time() + 180
    with psycopg.connect(LOG_URL, autocommit=True) as c:
        while time.time() < deadline and not c.execute("select 1 from public.spike_events where wid = %s and event = 'waiting'", (run_id,)).fetchone():
            time.sleep(0.3)
        ready = c.execute("select 1 from public.spike_events where wid = %s and event = 'waiting'", (run_id,)).fetchone() is not None
    p.kill()  # hard kill, no cleanup
    first = finish(p, out, 15)
    assert ready, "gate never started:\n" + first[-2000:]


@pytest.mark.parametrize(("fn", "expected"), [("grant_consent", "approved"), ("reject_proposal", "rejected")])
def test_decision_made_while_worker_is_dead_resumes_the_run(db, fn, expected):
    run_id = str(uuid.uuid4())
    (proposal,) = stage(db, run_id)
    waiting_then_kill(run_id)
    decide(db, fn, proposal)  # the human decides while no worker is running
    r, r_out = run_worker("recover", run_id)
    assert f"RESULT {expected}" in finish(r, r_out, 240)


def test_a_run_waits_until_every_proposal_is_decided(db):
    run_id = str(uuid.uuid4())
    first, second = stage(db, run_id, n=2)
    waiting_then_kill(run_id)
    decide(db, "grant_consent", first)
    r, r_out = run_worker("recover", run_id)
    time.sleep(8)  # several relay polls: one proposal is still pending, so the gate must stay closed
    assert r.poll() is None, "gate opened while a proposal was still pending"
    decide(db, "reject_proposal", second)
    assert "RESULT approved" in finish(r, r_out, 120)  # at least one approved, none pending
