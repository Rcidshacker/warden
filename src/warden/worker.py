"""The durable approval gate (W2.7). Runs in the worker process, which holds the DBOS tables.

A run that needs a human parks in `gate`, waiting on topic "approval:<run_id>". The approver never touches DBOS:
`warden approve` only calls warden.grant_consent. The relay polls warden.decided_runs() (run_id and decision only)
and sends the wake-up message, so the message always follows database state and cannot be forged by a caller.
Needs DBOS launched with a system database that is a direct or session-mode connection (D35).
"""
import time
from collections.abc import Callable

import psycopg
from dbos import DBOS, SetWorkflowID, WorkflowHandle
from dbos._error import DBOSNonExistentWorkflowError

WAIT_S = 7 * 24 * 3600  # proposals older than 7 days cannot be approved (D31)


def gate_workflow_id(run_id: str) -> str:
    return f"gate-{run_id}"


@DBOS.workflow()
def gate(run_id: str, wait_s: float = WAIT_S) -> str:
    """Block until the human decides. Returns 'approved', 'rejected', or 'expired' if nobody decided in time."""
    return DBOS.recv(f"approval:{run_id}", timeout_seconds=wait_s) or "expired"


def start_gate(run_id: str, wait_s: float = WAIT_S) -> WorkflowHandle:
    """Start the gate once per run: the workflow id is derived from the run, so a second call joins the first."""
    with SetWorkflowID(gate_workflow_id(run_id)):
        return DBOS.start_workflow(gate, run_id, wait_s)


def relay_once(conn: psycopg.Connection) -> int:
    """Send a wake-up for every decided run. Returns how many sends were accepted.

    Safe to repeat: the idempotency key makes DBOS keep one message per (run, decision). A run whose gate does not
    exist yet is skipped and picked up on the next poll.
    """
    sent = 0
    for run_id, decision in conn.execute("select run_id, decision from warden.decided_runs()").fetchall():
        try:
            DBOS.send(gate_workflow_id(str(run_id)), decision, f"approval:{run_id}", idempotency_key=f"{run_id}:{decision}")
            sent += 1
        except DBOSNonExistentWorkflowError:
            continue
    return sent


def relay_forever(conn: psycopg.Connection, stop: Callable[[], bool] = lambda: False, poll_s: float = 2.0) -> None:
    while not stop():
        relay_once(conn)
        time.sleep(poll_s)
