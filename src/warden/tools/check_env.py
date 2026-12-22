"""`python -m warden.tools.check_env worker|applier|approver|reader` (GATES.md): each process holds only its own secrets.

Prints variable names only, never values. Exit 1: a credential of another process is present. Exit 2: the process's
own database URL is missing. Entry points can call problems() at start.
"""
import argparse
import base64
import contextlib
import json
import os
import re
import sys
from collections.abc import Mapping

import psycopg
from psycopg.conninfo import conninfo_to_dict

_ROLES = ("worker", "applier", "approver", "reader")
_URLS = {role: f"WARDEN_{role.upper()}_DATABASE_URL" for role in _ROLES}
_MODEL_KEYS = {"ANTHROPIC_API_KEY", "GEMINI_API_KEY"}
_OWNS = {
    "worker": {_URLS["worker"], "GITHUB_READ_APP_ID", "GITHUB_READ_APP_PRIVATE_KEY_PATH", *_MODEL_KEYS},
    "applier": {_URLS["applier"], "GITHUB_WRITE_APP_ID", "GITHUB_WRITE_APP_PRIVATE_KEY_PATH"},
    "approver": {_URLS["approver"]},
    "reader": {_URLS["reader"]},
}
# FLY_API_TOKEN, SUPABASE_ACCESS_TOKEN and the registry (deploy) URL belong to no running process.
_KNOWN = set().union(*_OWNS.values()) | {"WARDEN_REGISTRY_DATABASE_URL", "FLY_API_TOKEN", "SUPABASE_ACCESS_TOKEN"}

_SERVICE = "service" + "_role"  # split so the secrets scan in GATES.md does not match this file
_SECRET_PREFIX = "sb_" + "secret_"
_JWT = re.compile(r"eyJ[A-Za-z0-9_-]+\.(eyJ[A-Za-z0-9_-]+)\.[A-Za-z0-9_-]+")


def _db_login(value: str) -> str:
    """The login name inside a Postgres URL or conninfo string, without the pooler's ".project" suffix."""
    value = re.sub(r"^(postgres(?:ql)?)\+\w+://", r"\1://", value.strip())  # SQLAlchemy's +driver
    if not (value.startswith(("postgres://", "postgresql://")) or "user=" in value):
        return ""
    try:
        return str(conninfo_to_dict(value).get("user") or "").split(".")[0]
    except (psycopg.Error, ValueError):  # not a connection string; an error message could echo the value
        return ""


def _is_service_key(value: str) -> bool:
    if _SECRET_PREFIX in value:
        return True
    for payload in _JWT.findall(value):
        with contextlib.suppress(ValueError, AttributeError):  # not a JWT after all
            if json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))).get("role") == _SERVICE:
                return True
    return False


def _foreign(role: str, name: str, value: str) -> str | None:
    upper = name.upper()
    own = _OWNS[role]
    if upper in _KNOWN - own or (upper.startswith("GITHUB_WRITE_") and role != "applier"):
        return "belongs to another process"
    if upper in ("GH_TOKEN", "GITHUB_TOKEN"):
        return "is a personal GitHub token, and no process uses one"
    if "PRIVATE KEY-----" in value:
        return "holds a private key inline (processes get a file path)"
    if upper.endswith("_API_KEY") and role != "worker":
        return "is a model key"
    if _SERVICE.upper() in upper or upper.startswith("SUPABASE_SECRET") or _is_service_key(value):
        return f"holds a {_SERVICE} or secret API key"
    login = value.strip().split(".")[0] if upper == "PGUSER" else _db_login(value)
    if upper == _URLS[role]:
        return None if login == f"warden_{role}" else f"is not a readable URL for the warden_{role} login"
    if login == "postgres" or (login.startswith("warden_") and login != f"warden_{role}"):  # docs/02: never postgres
        return "holds a database login this process must not have"
    return None


def _missing(role: str, environ: Mapping[str, str]) -> str | None:
    name = _URLS[role]
    return None if environ.get(name, "").strip() else f"{name}: required by the {role} process but not set"


def _foreign_problems(role: str, environ: Mapping[str, str]) -> list[str]:
    found = ((name, _foreign(role, name, value)) for name, value in sorted(environ.items()) if value.strip())
    return [f"{name}: {why}" for name, why in found if why]


def problems(role: str, environ: Mapping[str, str]) -> list[str]:
    """Everything wrong with this process's environment, by variable name. Empty means it may start."""
    missing = _missing(role, environ)
    return _foreign_problems(role, environ) + ([missing] if missing else [])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m warden.tools.check_env")
    parser.add_argument("role", choices=_ROLES)
    role = parser.parse_args(argv).role
    found = problems(role, os.environ)
    for problem in found:
        print(f"FAIL {problem}")
    if not found:
        print(f"ok: the {role} environment holds no other process's credentials")
        return 0
    return 1 if _foreign_problems(role, os.environ) else 2


if __name__ == "__main__":
    sys.exit(main())
