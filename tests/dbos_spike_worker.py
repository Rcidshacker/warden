"""W1.4 spike worker: a 3-step DBOS workflow whose steps log to a plain side table.

Run as a subprocess by tests/test_dbos_resume.py. Modes:
  start <workflow_id>   start the workflow (set SPIKE_HANG=1 to hang inside step 2) and wait
  recover <workflow_id> launch only; DBOS recovers the pending workflow; wait for its result
  dedupe <event_id>     start the workflow twice with workflow_id = event_id
  bench <n>             run n workflows of 3 no-op steps and print mean ms per step
"""
import os
import sys
import time

import psycopg
from dbos import DBOS, DBOSConfig, SetWorkflowID

DB_URL = os.environ.get("WARDEN_SPIKE_DB_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres")
LOG_URL = os.environ.get("WARDEN_SPIKE_LOG_URL", DB_URL)  # side table can use a different path than DBOS


def log(wid: str, step: str, event: str) -> None:
    with psycopg.connect(LOG_URL, autocommit=True) as c:
        c.execute("insert into public.spike_events (wid, step, event) values (%s, %s, %s)", (wid, step, event))


@DBOS.step()
def step1(wid: str) -> str:
    log(wid, "1", "start")
    log(wid, "1", "end")
    return "one"


@DBOS.step()
def step2(wid: str) -> str:
    log(wid, "2", "start")
    if os.environ.get("SPIKE_HANG") == "1":
        time.sleep(120)  # the test kills this process while it sleeps
    log(wid, "2", "end")
    return "two"


@DBOS.step()
def step3(wid: str) -> str:
    log(wid, "3", "start")
    log(wid, "3", "end")
    return "three"


@DBOS.workflow()
def spike_workflow(wid: str) -> str:
    return step1(wid) + step2(wid) + step3(wid)


@DBOS.step()
def noop() -> int:
    return 1


@DBOS.workflow()
def bench_workflow() -> int:
    return noop() + noop() + noop()


def main() -> None:
    mode, arg = sys.argv[1], sys.argv[2]
    config: DBOSConfig = {"name": "warden-spike", "system_database_url": DB_URL}
    DBOS(config=config)
    DBOS.launch()
    if mode == "start":
        with SetWorkflowID(arg):
            handle = DBOS.start_workflow(spike_workflow, arg)
        print("RESULT", handle.get_result(), flush=True)
    elif mode == "recover":
        handle = DBOS.retrieve_workflow(arg)
        print("RESULT", handle.get_result(), flush=True)
    elif mode == "dedupe":
        for _ in range(2):
            with SetWorkflowID(arg):
                handle = DBOS.start_workflow(spike_workflow, arg)
        print("RESULT", handle.get_result(), flush=True)
    elif mode == "bench":
        n = int(arg)
        t0 = time.perf_counter()
        for _ in range(n):
            bench_workflow()
        ms = (time.perf_counter() - t0) * 1000 / (n * 3)
        print(f"BENCH_MS_PER_STEP {ms:.2f}", flush=True)
    DBOS.destroy()


if __name__ == "__main__":
    main()
