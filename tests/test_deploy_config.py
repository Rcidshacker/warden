"""W4.4: the Fly and Docker configuration keeps the two processes apart. Reads files only; nothing is built or deployed."""
import re
import tomllib
from pathlib import Path

import pytest

from warden.tools.check_env import problems

ROOT = Path(__file__).resolve().parents[1]
APPS = {role: tomllib.loads((ROOT / "infra" / "fly" / file).read_text(encoding="utf-8"))
        for role, file in (("worker", "worker.toml"), ("applier", "apply.toml"))}
README = (ROOT / "infra" / "fly" / "README.md").read_text(encoding="utf-8")
IMPORTS = re.findall(r'^"([A-Z][A-Z0-9_]*)=.*\| fly secrets import -a (\S+)', README, re.MULTILINE)

SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|URL|DSN")
SECRET_VALUE = re.compile(r"://[^/]*@|PRIVATE KEY|^(sk-|gh[pousr]_|github_pat_|sb_|eyJ|AIza|nvapi-)|[A-Za-z0-9+=]{32,}")


@pytest.mark.parametrize("role", APPS)
def test_no_public_service(role):
    assert not {"services", "http_service"} & APPS[role].keys()


@pytest.mark.parametrize("role", APPS)
def test_env_holds_no_secret(role):
    paths = {f["guest_path"] for f in APPS[role].get("files", [])}
    for name, value in APPS[role].get("env", {}).items():
        assert not SECRET_VALUE.search(value), name
        if SECRET_NAME.search(name):  # only the path of a file that Fly writes may carry such a name
            assert name.endswith("_PATH") and value in paths, name


def test_the_two_apps_differ():
    assert APPS["worker"]["app"] != APPS["applier"]["app"]


def test_dockerignore_is_an_allowlist():
    text = (ROOT / ".dockerignore").read_text(encoding="utf-8")
    lines = [line.strip() for line in text.splitlines() if line.strip() and not line.startswith("#")]
    assert lines[0] == "*"
    allowed = [line for line in lines if line.startswith("!")]
    assert set(allowed) == {"!pyproject.toml", "!uv.lock", "!src", "!skills"}
    last_allowed = max(map(lines.index, allowed))
    for pattern in ("**/.env*", "**/*.pem", "**/*.key"):  # the last match wins, so these follow every ! line
        assert lines.index(pattern) > last_allowed


def test_readme_only_targets_the_two_apps():
    assert {app for _, app in IMPORTS} == {config["app"] for config in APPS.values()}


@pytest.mark.parametrize("role", APPS)
def test_readme_secrets_are_allowed_for_the_role(role):
    config = APPS[role]
    names = {name for name, app in IMPORTS if app == config["app"]}
    url = f"WARDEN_{role.upper()}_DATABASE_URL"
    assert {url, *(f["secret_name"] for f in config["files"])} <= names
    environ = {name: "dummy" for name in names} | config["env"]
    environ[url] = "postgresql://" + f"warden_{role}@db.invalid:5432/postgres"
    assert problems(role, environ) == []
