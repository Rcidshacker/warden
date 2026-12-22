"""The `warden` command. W2.4 adds `registry validate` (offline) and `registry sync` (writes warden.agents)."""
import argparse
import json
import os
from pathlib import Path
from uuid import UUID

import psycopg
from pydantic import ValidationError

from warden.gate import apply, approve, reject, requeue
from warden.registry import case_problems, check_integrity, load_skill, skill_dirs, sync
from warden.replay import replay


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


def _run(conn: psycopg.Connection, step, item_id: UUID) -> int:
    step(conn, item_id)
    print("ok")
    return 0


def _list(conn: psycopg.Connection) -> int:
    rows = conn.execute("select proposal_id, created_at, agent_role, payload from staging.proposals"
                        " where status = 'pending' order by created_at").fetchall()
    for proposal_id, created_at, role, payload in rows:
        print(proposal_id, f"{created_at:%Y-%m-%d %H:%M}", role, json.dumps(payload.get("external_ref")), json.dumps(payload.get("title")))
    print(f"{len(rows)} pending")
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="warden")
    commands = parser.add_subparsers(dest="command", required=True)
    registry = commands.add_parser("registry").add_subparsers(dest="action", required=True)
    for name in ("validate", "sync"):
        registry.add_parser(name).add_argument("--skills-dir", type=Path, default=Path("skills"))
    registry.choices["sync"].add_argument("--reactivate", action="append", default=[], metavar="NAME", help="turn a retired agent back on")
    registry.choices["sync"].add_argument("--approve-manifest", action="append", default=[], metavar="NAME", help="accept changed tool manifests")
    commands.add_parser("list", help="list pending proposals (approver login)")
    commands.add_parser("approve", help="show a proposal, then grant consent (approver login)").add_argument("id", type=UUID)
    commands.add_parser("reject", help="show a proposal, then reject it (approver login)").add_argument("id", type=UUID)
    commands.add_parser("apply", help="apply an approved proposal (applier login)").add_argument("id", type=UUID)
    commands.add_parser("requeue", help="retry a failed outbox row (applier login)").add_argument("id", type=UUID)
    replay_parser = commands.add_parser("replay", help="ask a model what was unclear in a logged run's prompt (worker login, read-only)")
    replay_parser.add_argument("id", type=UUID)
    replay_parser.add_argument("--step", type=int)
    replay_parser.add_argument("--model")
    replay_parser.add_argument("--allow-unpriced", action="store_true", help="run a model with no known price; the cost cap cannot trip")
    args = parser.parse_args(argv)
    if args.command == "list":
        return _as_login("WARDEN_APPROVER_DATABASE_URL", _list)
    if args.command in ("approve", "reject"):
        return _as_login("WARDEN_APPROVER_DATABASE_URL", _decide, {"approve": approve, "reject": reject}[args.command], args.id)
    if args.command in ("apply", "requeue"):
        return _as_login("WARDEN_APPLIER_DATABASE_URL", _run, {"apply": apply, "requeue": requeue}[args.command], args.id)
    if args.command == "replay":
        return _as_login("WARDEN_WORKER_DATABASE_URL", replay, args.id, args.step, args.model, args.allow_unpriced)
    return _validate(args.skills_dir) if args.action == "validate" else _sync(args.skills_dir, args.reactivate, args.approve_manifest)
