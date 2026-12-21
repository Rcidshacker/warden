"""The `warden` command. W2.4 adds `registry validate` (offline) and `registry sync` (writes warden.agents)."""
import argparse
import os
from pathlib import Path
from uuid import UUID

import psycopg
from pydantic import ValidationError

from warden.gate import apply, approve
from warden.registry import case_problems, load_skill, skill_dirs, sync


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


def _sync(skills_dir: Path) -> int:
    url = os.environ.get("WARDEN_REGISTRY_DATABASE_URL")
    if not url:
        print("WARDEN_REGISTRY_DATABASE_URL is not set (a deploy login that can write warden.agents, never warden_worker)")
        return 2
    with psycopg.connect(url) as conn:
        conn.execute("set local role warden_owner")  # only the owner path writes warden.agents
        report = sync(conn, skills_dir)
    print(f"added {report.added} changed {report.changed} removed {report.removed}")
    return 0


def _as_login(env_name: str, proposal_id: UUID, step) -> int:
    """Run one gate step on the login named by env_name. Each command reads only its own login, never another's."""
    url = os.environ.get(env_name)
    if not url:
        print(f"{env_name} is not set")
        return 2
    with psycopg.connect(url) as conn:  # commits on success
        result = step(conn, proposal_id)
    print(f"ok {result}" if result else "ok")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="warden")
    commands = parser.add_subparsers(dest="command", required=True)
    registry = commands.add_parser("registry").add_subparsers(dest="action", required=True)
    for name in ("validate", "sync"):
        registry.add_parser(name).add_argument("--skills-dir", type=Path, default=Path("skills"))
    commands.add_parser("approve", help="grant consent to a pending proposal (approver login)").add_argument("proposal_id", type=UUID)
    commands.add_parser("apply", help="apply an approved proposal (applier login)").add_argument("proposal_id", type=UUID)
    args = parser.parse_args(argv)
    if args.command == "approve":
        return _as_login("WARDEN_APPROVER_DATABASE_URL", args.proposal_id, approve)
    if args.command == "apply":
        return _as_login("WARDEN_APPLIER_DATABASE_URL", args.proposal_id, apply)
    return (_validate if args.action == "validate" else _sync)(args.skills_dir)
