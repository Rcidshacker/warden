"""W2.7 test worker: a durable approval gate plus the relay, run as a subprocess so the test can kill -9 it.

  start <run_id>    start the gate workflow, then relay until it finishes
  recover <run_id>  launch only (DBOS recovers the pending gate), then relay until it finishes
The relay connection runs as warden_worker (SET ROLE), so the test also proves the worker may call the relay function.
"""
import os
import sys
import time
import traceback

import psycopg
from dbos import DBOS, DBOSConfig

from warden.worker import gate_workflow_id, relay_once, start_gate

DB_URL = os.environ.get("WARDEN_SPIKE_DB_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres")


def mark(run_id: str, event: str) -> None:
    with psycopg.connect(DB_URL, autocommit=True) as c:
        c.execute("insert into public.spike_events (wid, step, event) values (%s, 'gate', %s)", (run_id, event))


def main() -> None:
    mode, run_id = sys.argv[1], sys.argv[2]
    config: DBOSConfig = {"name": "warden-gate-test", "system_database_url": DB_URL}
    DBOS(config=config)
    DBOS.launch()
    if mode == "start":
        handle = start_gate(run_id, 1, float(os.environ.get("WARDEN_GATE_WAIT_S", "600")))
        mark(run_id, "waiting")
    else:
        handle = DBOS.retrieve_workflow(gate_workflow_id(run_id))
    with psycopg.connect(DB_URL, autocommit=True) as relay:
        relay.execute("set role warden_worker")
        while handle.get_status().status in ("PENDING", "ENQUEUED"):
            relay_once(relay)
            mark(run_id, f"{mode}-polled")
            time.sleep(0.3)
    print("RESULT", handle.get_result(), flush=True)


if __name__ == "__main__":
    # Always exit hard, even on an error. If only the main thread dies, DBOS's threads keep the process alive: it still
    # takes recovered workflows off the queue but never runs them, so the next worker waits forever.
    code = 1
    try:
        main()
        code = 0
    except BaseException:  # noqa: BLE001  report anything, then exit hard
        traceback.print_exc()
    finally:
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(code)
