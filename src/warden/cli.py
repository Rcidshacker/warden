"""The `warden` command. Each command reads only the login it needs.

The apply service runs through this module, so anything that loads the model library is imported inside its own branch.
"""
import argparse
import json
import os
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import UUID

import psycopg
from pydantic import ValidationError

from warden import ledger
from warden.gate import apply, approve, reject, requeue, rollback
from warden.registry import case_problems, check_integrity, load_skill, skill_dirs, sync


def _validate(skills_dir: Path) -> int:
    failed = 0
    for folder in skill_dirs(skills_dir):
        try:
            load_skill(folder)
        except (ValidationError, FileNotFoundError) as e:
            failed += 1
            print(f"FAIL {folder.name}: {e}")
        for problem in case_problems(folder):
            failed += 1
            print(f"FAIL {problem}")
    print("registry invalid" if failed else f"registry ok: {len(skill_dirs(skills_dir))} agent(s)")
    return 1 if failed else 0


def _sync(skills_dir: Path, reactivate: list[str], approve_manifest: list[str]) -> int:
    url = os.environ.get("WARDEN_REGISTRY_DATABASE_URL")
    if not url:
        print("WARDEN_REGISTRY_DATABASE_URL is not set (a deploy login that can write warden.agents, never warden_worker)")
        return 2
    with psycopg.connect(url) as conn:
        conn.execute("set local role warden_owner")  # only the owner path writes warden.agents
        try:
            report = sync(conn, skills_dir, reactivate, approve_manifest)
            problems = check_integrity(conn, skills_dir)
        except PermissionError as e:
            problems = [str(e)]
        if problems:
            conn.rollback()
    for problem in problems:
        print(f"FAIL {problem}")
    if problems:
        print("nothing written")
        return 1
    print(f"added {report.added} changed {report.changed} removed {report.removed}")
    if report.still_retired:
        print(f"still retired {report.still_retired} (use --reactivate <name> to turn one back on)")
    return 0


def _as_login(env_name: str, step, *args) -> int:
    """Run one gate step on the login named by env_name. Each command reads only its own login, never another's."""
    url = os.environ.get(env_name)
    if not url:
        print(f"{env_name} is not set")
        return 2
    # autocommit: each step is one statement, and no transaction stays open while a human reads
    with psycopg.connect(url, autocommit=True) as conn:
        return step(conn, *args)


def _minutes(text: str) -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation:
        value = Decimal("NaN")
    if not value.is_finite() or not 0 <= value < 100000:
        raise argparse.ArgumentTypeError("must be a number of minutes, zero or more")
    return round(value, 2)  # what the column stores, so 0.001 is caught as zero


def _add_person(conn: psycopg.Connection, name: str, timezone: str) -> int:
    conn.execute("set role warden_owner")  # no running process may add people or raise a budget
    try:
        person = conn.execute("insert into warden.people (name, iana_timezone) values (%s, %s) returning person_id", (name, timezone)).fetchone()[0]
    except (psycopg.errors.InvalidParameterValue, psycopg.errors.UniqueViolation, psycopg.errors.CheckViolation) as e:
        print(f"nothing written: {e.diag.message_primary}")
        return 1
    print(f"ok {person}")
    return 0


def _run(conn: psycopg.Connection, step, item_id: UUID) -> int:
    step(conn, item_id)
    print("ok")
    return 0


def _list(conn: psycopg.Connection) -> int:
    rows = conn.execute("select proposal_id, created_at, agent_role, payload, status from staging.proposals"
                        " where status in ('pending', 'approved') order by created_at").fetchall()
    for proposal_id, created_at, role, payload, status in rows:
        print(proposal_id, f"{created_at:%Y-%m-%d %H:%M}", role, json.dumps(payload.get("external_ref")), json.dumps(payload.get("title")),
              *(["approved, not applied"] if status == "approved" else []))
    waiting = sum(row[4] == "pending" for row in rows)
    print(f"{waiting} pending")
    if waiting < len(rows):
        print(f"{len(rows) - waiting} approved but not applied: is the apply service running? A consent lasts one hour; after that, approve again, or reject it if it is older than 7 days.")
    return 0


def _decide(conn: psycopg.Connection, step, proposal_id: UUID) -> int:
    """Show what would change, then ask. Values are printed as JSON so text from a model cannot fake terminal output."""
    row = conn.execute("select status, agent_role, created_at, payload, current_item from warden.proposal_preview(%s)", (proposal_id,)).fetchone()
    if row is None:
        print("no such proposal")
        return 1
    status, role, created_at, payload, current = row
    print(f"proposal {proposal_id} ({status}) from {role}, {created_at:%Y-%m-%d %H:%M}")
    print("changes an existing work item:" if current else "creates a new work item:")
    for key, new in payload.items():
        if key == "seen":  # what the agent read, not a change
            print(f"  read from the source: {json.dumps(new)}")
            continue
        old = (current or {}).get(key)
        change = json.dumps(new) if current is None else f"{json.dumps(old)} -> {json.dumps(new)}" if old != new else f"{json.dumps(new)} (same)"
        print(f"  {json.dumps(key)}: {change}")
    try:
        answer = input(f"{step.__name__} this proposal? [y/N] ")
    except EOFError:
        answer = ""
    if answer.strip().lower() not in ("y", "yes"):
        print("nothing done")
        return 1
    result = step(conn, proposal_id)
    print(f"ok {result}" if result else "ok")
    return 0


def _rollback(conn: psycopg.Connection, proposal_id: UUID) -> int:
    """Do it, take it back, show it and ask; then do it for good. So no lock is held while a person reads."""
    try:
        with conn.transaction(force_rollback=True):
            plan = rollback(conn, proposal_id)
        print("restores the work item:" if plan["to"] else "removes the work item, which Warden did not know before:")
        for key in ("external_ref", "title", "status", "owner", "due_date"):
            old, new = plan["from"][key], (plan["to"] or {}).get(key)
            print(f"  {json.dumps(key)}: {json.dumps(old)}" + ("" if old == new else f" -> {json.dumps(new)}"))
        if plan["github"]:
            print(f"on GitHub: puts back {json.dumps(plan['github'])}")
        if plan["github_note"]:
            print(f"on GitHub: {plan['github_note']}")
        try:
            answer = input("roll back this change? [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            print("nothing done")
            return 1
        with conn.transaction():
            rollback(conn, proposal_id)
    except (psycopg.errors.NoDataFound, psycopg.errors.InvalidParameterValue) as e:
        print(f"nothing done: {e.diag.message_primary}")
        return 1
    print("ok")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="warden")
    commands = parser.add_subparsers(dest="command", required=True)
    registry = commands.add_parser("registry").add_subparsers(dest="action", required=True)
    for name in ("validate", "sync"):
        registry.add_parser(name).add_argument("--skills-dir", type=Path, default=Path("skills"))
    registry.choices["sync"].add_argument("--reactivate", action="append", default=[], metavar="NAME", help="turn a retired agent back on")
    registry.choices["sync"].add_argument("--approve-manifest", action="append", default=[], metavar="NAME", help="accept changed tool manifests")
    commands.add_parser("list", help="list proposals that are pending, or approved and not applied yet (approver login)")
    commands.add_parser("approve", help="show a proposal, then grant consent (approver login)").add_argument("id", type=UUID)
    commands.add_parser("reject", help="show a proposal, then reject it (approver login)").add_argument("id", type=UUID)
    commands.add_parser("rollback", help="show how to undo an applied proposal, then undo it (approver login)").add_argument("id", type=UUID)
    commands.add_parser("apply", help="apply an approved proposal (applier login)").add_argument("id", type=UUID)
    commands.add_parser("requeue", help="retry a failed outbox row (applier login)").add_argument("id", type=UUID)
    replay_parser = commands.add_parser("replay", help="ask a model what was unclear in a logged run's prompt (worker login, read-only)")
    replay_parser.add_argument("id", type=UUID)
    replay_parser.add_argument("--step", type=int)
    replay_parser.add_argument("--model")
    replay_parser.add_argument("--allow-unpriced", action="store_true", help="run a model with no known price; the cost cap cannot trip")
    commands.add_parser("worker", help="run the agent worker process (worker login)")
    emit = commands.add_parser("emit", help="queue one event: a digest of a repo (worker login)")
    emit.add_argument("event_id", help="the sender's own id, unique across repos; the same id again queues nothing")
    emit.add_argument("repo", help="a name from WARDEN_REPOS")
    commands.add_parser("apply-service", help="run the apply and dispatch process (applier login)")
    commands.add_parser("mcp", help="serve the read-only MCP tools over stdio (reader login)")
    commands.add_parser("mcp-approve", help="pin the current MCP tool manifests; review and commit the changed file")
    person = commands.add_parser("add-person", help="add someone who may be notified (registry login)")
    person.add_argument("name")
    person.add_argument("timezone", help="IANA name, for example Asia/Kolkata")
    baseline = commands.add_parser("baseline", help="record one task a person timed by hand (approver login)")
    baseline.add_argument("task_type")
    baseline.add_argument("minutes", type=_minutes)
    baseline.add_argument("--by", required=True, help="who did the timed run")
    book = commands.add_parser("ledger", help="value ledger (approver login)").add_subparsers(dest="action", required=True)
    book.add_parser("report", help="net minutes saved, as a range")
    entry = book.add_parser("record", help="record a reviewed run")
    entry.add_argument("run_id", type=UUID)
    entry.add_argument("task_type")
    entry.add_argument("--review", type=_minutes, required=True, help="minutes spent reviewing")
    entry.add_argument("--rework", type=_minutes, default=Decimal(0), help="minutes spent fixing the result")
    args = parser.parse_args(argv)
    if args.command == "list":
        return _as_login("WARDEN_APPROVER_DATABASE_URL", _list)
    if args.command in ("approve", "reject"):
        return _as_login("WARDEN_APPROVER_DATABASE_URL", _decide, {"approve": approve, "reject": reject}[args.command], args.id)
    if args.command == "rollback":
        return _as_login("WARDEN_APPROVER_DATABASE_URL", _rollback, args.id)
    if args.command in ("apply", "requeue"):
        return _as_login("WARDEN_APPLIER_DATABASE_URL", _run, {"apply": apply, "requeue": requeue}[args.command], args.id)
    if args.command == "worker":
        from warden.processes import run_worker
        return run_worker()
    if args.command == "emit":
        from warden.processes import run_emit
        return run_emit(args.event_id, args.repo)
    if args.command == "apply-service":
        from warden.processes import run_apply_service
        return run_apply_service()
    if args.command in ("mcp", "mcp-approve"):
        from warden import mcp_server
        return mcp_server.serve() if args.command == "mcp" else mcp_server.approve_manifests()
    if args.command == "add-person":
        return _as_login("WARDEN_REGISTRY_DATABASE_URL", _add_person, args.name, args.timezone)
    if args.command == "baseline":
        if args.minutes == 0:
            parser.error("a timed run takes more than zero minutes")
        return _as_login("WARDEN_APPROVER_DATABASE_URL", ledger.add_baseline, args.task_type, args.minutes, args.by)
    if args.command == "ledger":
        if args.action == "report":
            return _as_login("WARDEN_APPROVER_DATABASE_URL", ledger.report)
        return _as_login("WARDEN_APPROVER_DATABASE_URL", ledger.record, args.run_id, args.task_type, args.review, args.rework)
    if args.command == "replay":
        from warden.replay import replay
        return _as_login("WARDEN_WORKER_DATABASE_URL", replay, args.id, args.step, args.model, args.allow_unpriced)
    return _validate(args.skills_dir) if args.action == "validate" else _sync(args.skills_dir, args.reactivate, args.approve_manifest)
