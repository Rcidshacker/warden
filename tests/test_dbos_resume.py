"""W1.4 gate: after kill -9 during step 2, step 1 is not re-run and step 2 completes once.

Needs a local Supabase DB (`supabase db start`, port 54322). Skipped if unreachable.
WARDEN_SPIKE_DB_URL points DBOS at another database (for example a pooled connection).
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

DB_URL = os.environ.get("WARDEN_SPIKE_DB_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres")
LOG_URL = os.environ.get("WARDEN_SPIKE_LOG_URL", DB_URL)
WORKER = str(Path(__file__).with_name("dbos_spike_worker.py"))


def _counts(wid: str) -> dict[tuple[str, str], int]:
    with psycopg.connect(LOG_URL, autocommit=True) as c:
        rows = c.execute("select step, event, count(*) from public.spike_events where wid = %s group by 1, 2", (wid,)).fetchall()
    return {(s, e): n for s, e, n in rows}


@pytest.fixture(scope="module", autouse=True)
def _table():
    try:
        c = psycopg.connect(LOG_URL, autocommit=True, connect_timeout=3)
    except psycopg.OperationalError as e:
        if os.environ.get("CI"):  # in CI a missing database must fail, not hide as a skip
            pytest.fail(f"database not reachable in CI: {e}")
        pytest.skip(f"database not reachable: {e}")
    c.execute("create table if not exists public.spike_events (id bigserial primary key, wid text, step text, event text)")
    yield
    c.execute("drop table if exists public.spike_events")
    c.close()


def _run(*args: str, hang: bool = False):
    """Start the worker. Output goes to a temp file, so a chatty worker can never fill a pipe and block."""
    env = {**os.environ, "SPIKE_HANG": "1" if hang else "0", "WARDEN_SPIKE_DB_URL": DB_URL, "WARDEN_SPIKE_LOG_URL": LOG_URL}
    out = tempfile.TemporaryFile("w+", encoding="utf-8")  # noqa: SIM115 - must outlive this function; deleted when closed or collected
    return subprocess.Popen([sys.executable, WORKER, *args], env=env, stdout=out, stderr=subprocess.STDOUT, text=True), out


def _finish(p: subprocess.Popen, out, timeout: int) -> str:
    p.wait(timeout=timeout)
    out.seek(0)
    return out.read()


def test_kill_during_step2_resumes_without_rerunning_step1():
    wid = f"spike-{uuid.uuid4()}"
    p, out_file = _run("start", wid, hang=True)
    deadline = time.time() + 180
    while time.time() < deadline and _counts(wid).get(("2", "start"), 0) < 1:
        time.sleep(0.3)
    started = _counts(wid).get(("2", "start"), 0) == 1
    p.kill()  # hard kill, no cleanup (TerminateProcess on Windows, SIGKILL elsewhere)
    out0 = _finish(p, out_file, 15)
    assert started, "step 2 never started:\n" + out0[-2000:]

    r, r_out = _run("recover", wid)
    out = _finish(r, r_out, 240)
    assert "RESULT onetwothree" in out, out

    c = _counts(wid)
    assert c[("1", "start")] == 1 and c[("1", "end")] == 1, c  # step 1 not re-executed
    assert c[("2", "end")] == 1, c  # step 2 completes once (it started twice: killed run, then retry)
    assert c[("3", "end")] == 1, c
