"""W1.5 gate: the same trigger event twice gives exactly one run (workflow_id = trigger_event_id)."""
import os
import subprocess
import sys
import uuid
from pathlib import Path

import psycopg
import pytest

DB_URL = os.environ.get("WARDEN_SPIKE_DB_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres")
LOG_URL = os.environ.get("WARDEN_SPIKE_LOG_URL", DB_URL)  # side table may live elsewhere than the DBOS system DB
WORKER = str(Path(__file__).with_name("dbos_spike_worker.py"))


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


def test_same_event_twice_runs_once():
    event_id = f"evt-{uuid.uuid4()}"
    out = subprocess.run([sys.executable, WORKER, "dedupe", event_id], capture_output=True, text=True, timeout=240, check=False,
                         env={**os.environ, "SPIKE_HANG": "0", "WARDEN_SPIKE_DB_URL": DB_URL, "WARDEN_SPIKE_LOG_URL": LOG_URL}).stdout
    assert "RESULT onetwothree" in out, out
    with psycopg.connect(DB_URL, autocommit=True) as c:
        runs = c.execute("select count(*) from dbos.workflow_status where workflow_uuid = %s", (event_id,)).fetchone()[0]
    with psycopg.connect(LOG_URL, autocommit=True) as c:
        step1 = c.execute("select count(*) from public.spike_events where wid = %s and step = '1' and event = 'end'", (event_id,)).fetchone()[0]
    assert runs == 1
    assert step1 == 1
