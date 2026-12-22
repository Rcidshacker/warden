"""Command wiring: the CLI loads no model library, and each command asks only for its own login."""
import os
import subprocess
import sys

import pytest

from warden.cli import main

LOGINS = ("WORKER", "APPLIER", "APPROVER", "READER", "REGISTRY")


def test_importing_the_cli_does_not_load_the_model_library():
    code = "import sys, warden.cli; print([m for m in ('litellm', 'dbos', 'presidio_analyzer') if m in sys.modules])"
    result = subprocess.run([sys.executable, "-c", code], check=False, capture_output=True, text=True, timeout=60)
    assert result.stdout.strip() == "[]", result.stderr


def test_loading_the_model_library_reads_no_env_file(tmp_path):
    (tmp_path / ".env").write_text("WARDEN_PLANTED=1\n", encoding="utf-8")
    code = "import os, warden.runtime; print('WARDEN_PLANTED' in os.environ)"
    result = subprocess.run([sys.executable, "-c", code], check=False, capture_output=True, text=True, timeout=60, cwd=tmp_path,
                            env={**os.environ, "LITELLM_MODE": "DEV"})
    assert result.stdout.strip() == "False", result.stderr


@pytest.mark.parametrize(("argv", "login"), [
    (["add-person", "Test", "Asia/Kolkata"], "REGISTRY"),
    (["baseline", "digest", "12.5", "--by", "test"], "APPROVER"),
    (["ledger", "report"], "APPROVER"),
    (["rollback", "00000000-0000-0000-0000-000000000001"], "APPROVER"),
    (["ledger", "record", "00000000-0000-0000-0000-000000000001", "digest", "--review", "3"], "APPROVER"),
])
def test_each_command_names_the_login_it_needs(monkeypatch, capsys, argv, login):
    for name in LOGINS:
        monkeypatch.delenv(f"WARDEN_{name}_DATABASE_URL", raising=False)
    assert main(argv) == 2
    assert capsys.readouterr().out.startswith(f"WARDEN_{login}_DATABASE_URL is not set")


@pytest.mark.parametrize("minutes", ["0", "0.001", "-1", "nan", "soon"])
def test_bad_minutes_are_refused_before_any_connection(minutes):
    with pytest.raises(SystemExit):
        main(["baseline", "digest", "--by", "test", "--", minutes])
