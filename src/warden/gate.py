"""The human gate and what follows it: approve (approver login), apply and outbox dispatch (applier login).

Each function runs on a connection logged in as the one role allowed to do it; the database refuses anyone else.
The worker process uses none of these. The caller owns the transaction (the CLI commits).
"""
from collections.abc import Callable
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

MAX_ATTEMPTS = 5

# send(idempotency_key, target, payload) -> response dict. Raises on failure. The key is the outbox_id.
Sender = Callable[[str, str, dict], dict]


def approve(conn: psycopg.Connection, proposal_id: UUID) -> UUID:
    """Grant consent. The hash is computed inside the database from the staging row, never passed in."""
    return conn.execute("select warden.grant_consent(%s)", (proposal_id,)).fetchone()[0]


def apply(conn: psycopg.Connection, proposal_id: UUID) -> None:
    """Apply an approved proposal: canonical write, audit and outbox rows in one transaction, inside the database."""
    conn.execute("select warden.apply_proposal(%s)", (proposal_id,))


def dispatch_outbox(conn: psycopg.Connection, send: Sender) -> int:
    """Send every pending outbox row once. Returns how many were sent.

    Delivery is at-least-once: a crash after `send` but before the row is marked sent means the next run sends it
    again with the same key (outbox_id), so the receiver must dedupe on the key (W2.8). A row that fails
    MAX_ATTEMPTS times is marked failed and not retried. Each row has its own transaction when the connection is autocommit.
    """
    sent = 0
    for (outbox_id,) in conn.execute("select outbox_id from warden.outbox where status = 'pending'").fetchall():
        with conn.transaction():
            row = conn.execute(
                "select target, payload, attempts from warden.outbox where outbox_id = %s and status = 'pending' for update skip locked",
                (outbox_id,),
            ).fetchone()
            if row is None:  # another dispatcher took it
                continue
            target, payload, attempts = row
            try:
                response = send(str(outbox_id), target, payload)
            except Exception as exc:  # noqa: BLE001  any sender failure is retried, whatever its type
                failed = attempts + 1 >= MAX_ATTEMPTS
                conn.execute(
                    "update warden.outbox set attempts = attempts + 1, status = %s, response = %s where outbox_id = %s",
                    ("failed" if failed else "pending", Jsonb({"error": f"{type(exc).__name__}: {exc}"}), outbox_id),
                )
                continue
            conn.execute(
                "update warden.outbox set status = 'sent', attempts = attempts + 1, sent_at = now(), response = %s where outbox_id = %s",
                (Jsonb(response), outbox_id),
            )
            sent += 1
    return sent
