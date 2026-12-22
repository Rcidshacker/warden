"""Shared setup for the DBOS spike tests (test_dbos_resume.py, test_event_dedupe.py)."""
import os
from pathlib import Path

import psycopg
import pytest

import warden  # noqa: F401  before LiteLLM, so that it never loads .env (see warden/__init__.py)

DB_URL = os.environ.get("WARDEN_SPIKE_DB_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres")
LOG_URL = os.environ.get("WARDEN_SPIKE_LOG_URL", DB_URL)  # side table may live elsewhere than the DBOS system DB
WORKER = str(Path(__file__).with_name("dbos_spike_worker.py"))


@pytest.fixture(scope="module")
def spike_table():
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
