"""The human gate and what follows it: approve (approver login), apply and outbox dispatch (applier login).

Each function runs on a connection logged in as the one role allowed to do it; the database refuses anyone else.
The worker process uses none of these. The caller owns the transaction (the CLI commits).
"""
import json
import logging
from collections.abc import Callable
from datetime import timedelta
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from warden.redact import redact

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 5

# send(idempotency_key, target, payload) -> response dict. Raises on failure. The key is the outbox_id.
Sender = Callable[[str, str, dict], dict]


def approve(conn: psycopg.Connection, proposal_id: UUID) -> UUID:
    """Grant consent. The hash is computed inside the database from the staging row, never passed in."""
    return conn.execute("select warden.grant_consent(%s)", (proposal_id,)).fetchone()[0]


def reject(conn: psycopg.Connection, proposal_id: UUID) -> None:
    conn.execute("select warden.reject_proposal(%s)", (proposal_id,))


def apply(conn: psycopg.Connection, proposal_id: UUID) -> None:
    """Apply an approved proposal: canonical write, audit and outbox rows in one transaction, inside the database."""
    conn.execute("select warden.apply_proposal(%s)", (proposal_id,))


def rollback(conn: psycopg.Connection, proposal_id: UUID) -> dict:
    """Undo one applied proposal (approver login): canonical row, audit and outbox rows in one transaction, inside the database."""
    return conn.execute("select warden.rollback_proposal(%s)", (proposal_id,)).fetchone()[0]


def requeue(conn: psycopg.Connection, outbox_id: UUID) -> None:
    """Put a failed outbox row back in the queue (applier login)."""
    conn.execute("select warden.requeue_outbox(%s)", (outbox_id,))


# Due, and no earlier row for the same work item is still unsent: an older update must never land after a newer one.
_SENDABLE = """o.status = 'pending' and o.next_attempt_at <= now() and not exists (
    select 1 from warden.outbox e where e.seq < o.seq and e.status in ('pending', 'failed') and e.target = o.target
       and e.payload ->> 'external_ref' = o.payload ->> 'external_ref')"""


def dispatch_outbox(conn: psycopg.Connection, send: Sender) -> int:
    """Send every due outbox row once, oldest first. Returns how many were sent.

    Delivery is at-least-once: a crash after `send` but before the row is marked sent means the next run sends it
    again with the same key (outbox_id), so the receiver must dedupe on the key (W2.8). A failed row waits 1, 5, 25,
    then 125 minutes; after MAX_ATTEMPTS it is marked failed, logged as an error, and holds later rows for the same
    work item until `requeue`. Each row has its own transaction when the connection is autocommit.
    """
    sent = 0
    for (outbox_id,) in conn.execute("select outbox_id from warden.outbox where status = 'pending' order by seq").fetchall():
        with conn.transaction():
            row = conn.execute(
                f"select o.target, o.payload, o.attempts, o.response -> 'replaced' from warden.outbox o where o.outbox_id = %s and {_SENDABLE} for update of o skip locked",
                (outbox_id,),
            ).fetchone()
            if row is None:  # another dispatcher took it, it is not due yet, or an earlier row must go first
                continue
            target, payload, attempts, replaced = row
            previous = conn.execute(  # our own last title for this item: the sender must not take it for a person's edit
                "select e.payload ->> 'title' from warden.outbox e join warden.outbox o on o.outbox_id = %s and e.seq < o.seq"
                " and e.target = o.target and e.payload ->> 'external_ref' = o.payload ->> 'external_ref'"
                " where e.status = 'sent' and e.payload ? 'title' order by e.seq desc limit 1", (outbox_id,)).fetchone()
            try:
                response = send(str(outbox_id), target, {**payload, "previous_title": previous[0]} if previous else payload)
            except Exception as exc:  # noqa: BLE001  any sender failure is retried, whatever its type
                failed = attempts + 1 >= MAX_ATTEMPTS
                _record(conn, outbox_id, "failed" if failed else "pending", {"error": f"{type(exc).__name__}: {exc}", "replaced": {**getattr(exc, "replaced", {}), **(replaced or {})}},
                        timedelta(minutes=5 ** attempts))
                if failed:
                    log.error("outbox row %s failed %s times; fix the cause, then run: warden requeue %s", outbox_id, MAX_ATTEMPTS, outbox_id)
                continue
            if replaced and isinstance(response, dict):  # an earlier try may have written a part, so its values are the older ones
                response = {**response, "replaced": {**response.get("replaced", {}), **replaced}}
            _record(conn, outbox_id, "sent", response)
            if isinstance(response, dict) and response.get("stale"):
                log.warning("outbox row %s: %s changed outside Warden after the proposal was made, so it was left alone",
                            outbox_id, response["stale"])
            sent += 1
    return sent


def _record(conn: psycopg.Connection, outbox_id: UUID, status: str, response, delay: timedelta = timedelta(0)) -> None:
    """Record one try. A response that cannot be stored must not undo the record, or the effect would be sent forever."""
    query = ("update warden.outbox set status = %s, attempts = attempts + 1, response = %s, next_attempt_at = now() + %s,"
             " sent_at = case when %s then now() end where outbox_id = %s")
    rest = (delay, status == "sent", outbox_id)
    try:
        storable = Jsonb(redact(json.loads(json.dumps(response, default=str))))
        with conn.transaction():
            conn.execute(query, (status, storable, *rest))
    except (psycopg.DataError, TypeError, ValueError, RecursionError) as exc:
        conn.execute(query, (status, Jsonb({"note": f"response could not be stored: {type(exc).__name__}"}), *rest))
