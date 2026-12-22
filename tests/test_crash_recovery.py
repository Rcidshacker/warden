"""W2.8 gate: kill -9 anywhere between approval and the outbox row being marked sent gives exactly one external effect.

Seam: warden.gate.apply and dispatch_outbox in a real subprocess, against a mock API over HTTP that lives in this
process (so it survives the crash) and counts effects by idempotency key. Needs the local Supabase DB.
"""
import json
import subprocess
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psycopg
import pytest
from conftest import DB_URL
from psycopg.types.json import Jsonb

from warden.gate import approve

WORKER = str(Path(__file__).with_name("outbox_crash_worker.py"))


class MockApi(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.calls, self.effects = [], {}  # every request's key; one effect per key
        self.hang_after_effect = False
        self.reached, self.release = threading.Event(), threading.Event()
        self.url = f"http://127.0.0.1:{self.server_address[1]}"

    def handle_error(self, request, client_address):
        pass  # the killed worker's socket is gone


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        api, body = self.server, json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/effect":
            key = self.headers["Idempotency-Key"]
            api.calls.append(key)
            api.effects.setdefault(key, body)
        if self.path == "/pause" or api.hang_after_effect:
            api.reached.set()
            api.release.wait(60)  # the worker is stuck here when the test kills it
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"ok": true}')

    def log_message(self, *args):
        pass


@pytest.fixture
def api():
    server = MockApi()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.release.set()
    server.shutdown()
    server.server_close()


@pytest.fixture
def approved(spike_table):  # spike_table: skips without a DB, fails in CI
    """One approved proposal, committed so the worker process can see it. Removed afterwards."""
    ref = f"crash-{uuid.uuid4()}"
    with psycopg.connect(DB_URL, autocommit=True) as c:
        c.execute("grant warden_applier, warden_approver to current_user with set true, inherit false")
        with c.transaction():
            c.execute("set local role warden_owner")
            pid = c.execute(
                "insert into staging.proposals (run_id, agent_role, payload) values (gen_random_uuid(), 'agent_github_digest', %s) returning proposal_id",
                (Jsonb({"external_ref": ref, "title": "t"}),),
            ).fetchone()[0]
        with c.transaction():
            c.execute("set local role warden_approver")
            approve(c, pid)
        yield c, pid, ref
        with c.transaction():
            c.execute("set local role warden_owner")
            for table in ("warden.outbox", "warden.audit_log", "warden.consents", "staging.proposals"):
                c.execute(f"delete from {table} where proposal_id = %s", (pid,))
            c.execute("delete from work.work_items where external_ref = %s", (ref,))
        c.execute("revoke warden_applier, warden_approver from current_user")


def rows(c, query, *args):
    with c.transaction():
        c.execute("set local role warden_owner")
        return c.execute(query, args).fetchall()


def crash(api, pid, steps, pause_before=None):
    """Run the worker until it is stuck at the crash point, then kill -9 it."""
    args = [sys.executable, WORKER, api.url, str(pid), steps] + ([pause_before] if pause_before else [])
    p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    reached = api.reached.wait(60)
    p.kill()
    out = p.communicate(timeout=15)[0]
    assert reached, "worker never reached the crash point:\n" + out[-2000:]
    assert "SENT" not in out, "worker finished before the kill"
    api.hang_after_effect = False


def restart(api, pid, steps):
    r = subprocess.run([sys.executable, WORKER, api.url, str(pid), steps], capture_output=True, text=True, timeout=60, check=False)
    assert r.returncode == 0, r.stderr[-2000:]
    return r.stdout


@pytest.mark.parametrize(
    ("crash_at", "status_after_crash", "restart_steps", "calls"),
    [
        ("after approval commit, before apply", None, "apply,dispatch", 1),
        ("after apply commit, before send", "pending", "dispatch", 1),
        ("after the API acted, before the row is marked sent", "pending", "dispatch", 2),
    ],
)
def test_kill_9_gives_exactly_one_external_effect(api, approved, crash_at, status_after_crash, restart_steps, calls):
    c, pid, ref = approved
    if crash_at.startswith("after the API"):
        api.hang_after_effect = True
        crash(api, pid, "apply,dispatch")
    else:
        crash(api, pid, "apply,dispatch", pause_before="apply" if status_after_crash is None else "dispatch")
    after_crash = rows(c, "select status from warden.outbox where proposal_id = %s", pid)
    assert after_crash == ([(status_after_crash,)] if status_after_crash else [])  # the crash lost nothing and claimed nothing

    assert "SENT 1" in restart(api, pid, restart_steps)
    assert "SENT 0" in restart(api, pid, "dispatch")  # later runs send nothing more

    ((outbox_id, status),) = rows(c, "select outbox_id::text, status from warden.outbox where proposal_id = %s", pid)
    assert status == "sent"
    assert api.calls == [outbox_id] * calls  # a resend reuses the same key
    assert list(api.effects) == [outbox_id]  # exactly one external effect
    assert api.effects[outbox_id]["payload"]["external_ref"] == ref
    assert rows(c, "select count(*) from work.work_items where external_ref = %s", ref) == [(1,)]
