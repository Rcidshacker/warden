"""The `warden` command. W2.4 adds `registry validate` (offline) and `registry sync` (writes warden.agents)."""
import argparse
import os
from pathlib import Path

import psycopg
from pydantic import ValidationError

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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="warden")
    commands = parser.add_subparsers(dest="command", required=True).add_parser("registry").add_subparsers(dest="action", required=True)
    for name in ("validate", "sync"):
        commands.add_parser(name).add_argument("--skills-dir", type=Path, default=Path("skills"))
    args = parser.parse_args(argv)
    return (_validate if args.action == "validate" else _sync)(args.skills_dir)
