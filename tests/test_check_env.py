"""The planned worker-env gate (GATES.md): each process holds only its own credentials, and no value is printed."""
import base64
import json
import os

import pytest

from warden.tools.check_env import main, problems

PASS = "Zq7" + "plantedZq7"  # must never appear in any output


def url(login):
    return "postgresql://" + f"{login}:{PASS}@db.example.com:5432/postgres"


def jwt(role):
    def part(data):
        return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")
    return f"{part({'alg': 'HS256'})}.{part({'role': role})}.{PASS}"


GOOD = {
    "worker": {"WARDEN_WORKER_DATABASE_URL": url("warden_worker.abcref"), "ANTHROPIC_API_KEY": PASS,
               "GITHUB_READ_APP_ID": "1", "OLLAMA_BASE_URL": "http://localhost:11434", "SUPABASE_ANON": jwt("anon")},
    "applier": {"WARDEN_APPLIER_DATABASE_URL": url("warden_applier"), "GITHUB_WRITE_APP_PRIVATE_KEY_PATH": PASS},
    "approver": {"WARDEN_APPROVER_DATABASE_URL": url("warden_approver")},
    "reader": {"WARDEN_READER_DATABASE_URL": url("warden_reader")},
}


def run(monkeypatch, capsys, role, env):
    monkeypatch.setattr(os, "environ", dict(env))
    code = main([role])
    out = capsys.readouterr()
    for value in env.values():
        if len(value) > 3:
            assert value not in out.out + out.err
    assert PASS not in out.out + out.err
    return code, out.out


@pytest.mark.parametrize("role", GOOD)
def test_own_environment_passes_and_blank_foreign_names_are_ignored(monkeypatch, capsys, role):
    blanks = {"FLY_API_TOKEN": "", "WARDEN_REGISTRY_DATABASE_URL": ""}  # .env.example ships blanks
    assert run(monkeypatch, capsys, role, GOOD[role] | blanks)[0] == 0


@pytest.mark.parametrize(("role", "name", "value"), [
    ("worker", "WARDEN_APPLIER_DATABASE_URL", url("warden_applier")),
    ("worker", "WARDEN_APPROVER_DATABASE_URL", url("warden_approver")),
    ("worker", "WARDEN_REGISTRY_DATABASE_URL", url("postgres")),
    ("worker", "GITHUB_WRITE_APP_ID", "12345"),
    ("worker", "GITHUB_WRITE_APP_PRIVATE_KEY_PATH", PASS),
    ("worker", "SUPABASE_SERVICE_ROLE_KEY", PASS),
    ("worker", "INNOCENT", "sb_" + "secret_" + PASS),
    ("worker", "INNOCENT", jwt("service" + "_role")),
    ("worker", "DATABASE_URL", url("warden_applier.abcref")),
    ("worker", "DB", f"host=db user=warden_approver password={PASS}"),
    ("worker", "PGUSER", "warden_applier"),
    ("worker", "WARDEN_WORKER_DATABASE_URL", url("warden_applier")),  # own name, another login
    ("worker", "FLY_API_TOKEN", PASS),
    ("worker", "GITHUB_WRITE_APP_PRIVATE_KEY", PASS),
    ("worker", "INNOCENT", "-----BEGIN RSA " + "PRIVATE KEY-----\n" + PASS),
    ("worker", "GH_TOKEN", PASS),
    ("applier", "GITHUB_TOKEN", PASS),
    ("worker", "WARDEN_WORKER_DATABASE_URL", url("postgres")),
    ("worker", "WARDEN_WORKER_DATABASE_URL", "postgresql://[" + PASS),
    ("worker", "DATABASE_URL", url("postgres.abcref")),
    ("worker", "DB", "postgresql+psycopg://" + f"warden_applier:{PASS}@db.example.com/postgres"),
    ("worker", "SUPABASE_ACCESS_TOKEN", PASS),
    ("applier", "ANTHROPIC_API_KEY", PASS),
    ("applier", "OPENAI_API_KEY", PASS),
    ("applier", "WARDEN_APPROVER_DATABASE_URL", url("warden_approver")),
    ("applier", "WARDEN_WORKER_DATABASE_URL", url("warden_worker")),
    ("approver", "GEMINI_API_KEY", PASS),
    ("approver", "GITHUB_READ_APP_ID", "1"),
    ("reader", "WARDEN_WORKER_DATABASE_URL", url("warden_worker")),
])
def test_another_processes_credential_fails_and_is_named(monkeypatch, capsys, role, name, value):
    code, out = run(monkeypatch, capsys, role, GOOD[role] | {name: value})
    assert code == 1 and f"FAIL {name}:" in out


@pytest.mark.parametrize("role", GOOD)
def test_missing_own_url_is_exit_2_but_a_foreign_credential_wins(monkeypatch, capsys, role):
    name = f"WARDEN_{role.upper()}_DATABASE_URL"
    code, out = run(monkeypatch, capsys, role, {name: ""})
    assert code == 2 and name in out
    assert run(monkeypatch, capsys, role, {"FLY_API_TOKEN": PASS})[0] == 1
    assert len(problems(role, {})) == 1 and name in problems(role, {})[0]


def test_pooler_suffix_on_pguser_is_the_own_login(monkeypatch, capsys):
    assert run(monkeypatch, capsys, "worker", GOOD["worker"] | {"PGUSER": "warden_worker.abcref"})[0] == 0


def test_unreadable_connection_string_does_not_crash_or_leak(monkeypatch, capsys):
    assert run(monkeypatch, capsys, "worker", GOOD["worker"] | {"X": "postgresql://[" + PASS, "Y": "user=" + PASS + " ="})[0] == 0
