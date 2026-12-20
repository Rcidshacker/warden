"""W1.5 gate: the same trigger event twice gives exactly one run (workflow_id = trigger_event_id)."""
import os
import subprocess
import sys
import uuid

import psycopg
import pytest
from conftest import DB_URL, LOG_URL, WORKER

pytestmark = pytest.mark.usefixtures("spike_table")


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
