"""Notification budget (W4.1). The database decides push or defer (warden.notify); this module only calls it.

The caller owns the transaction. A decision locks the person's row until commit, so commit soon after.
"""
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import psycopg


@dataclass(frozen=True)
class Decision:
    notification_id: UUID
    pushed: bool
    deferred_to: datetime | None


@dataclass(frozen=True)
class DigestLine:
    kind: str
    title: str
    agent_name: str
    created_at: datetime


def _one_line(text: str) -> str:
    # Titles are untrusted. isprintable() is false for every line break, control and bidi override character.
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())


def notify(conn: psycopg.Connection, person_id: UUID, agent: str, kind: str, title: str, dedupe_key: str,
           reason: str | None = None) -> Decision:
    # Cleaned and cut here too: a NUL or a title over 500 characters would make the database reject the message.
    row = conn.execute("select notification_id, pushed, deferred_to from warden.notify(%s, %s, %s, %s, %s, %s)",
                       (person_id, agent, kind, _one_line(title)[:500] or "(no title)", dedupe_key, reason)).fetchone()
    return Decision(*row)


def notify_everyone(conn: psycopg.Connection, agent: str, kind: str, title: str, dedupe_key: str,
                    reason: str | None = None) -> list[Decision]:
    # One fixed order, so two callers cannot deadlock on the person locks.
    people = conn.execute("select person_id from warden.people order by person_id").fetchall()
    return [notify(conn, person_id, agent, kind, title, dedupe_key, reason) for (person_id,) in people]


def take_digest(conn: psycopg.Connection, person_id: UUID) -> list[DigestLine]:
    rows = conn.execute("select kind, title, agent_name, created_at from warden.take_digest(%s)", (person_id,)).fetchall()
    return sorted((DigestLine(*row) for row in rows), key=lambda line: line.created_at)


def digest_text(lines: list[DigestLine]) -> str:
    return "\n".join(f"- {_one_line(x.kind)}: {_one_line(x.title)} ({_one_line(x.agent_name)})" for x in lines)
