"""W3.7: cost recomputed from token counts and price rows, against hand-computed numbers. Rolled back."""
import os
import uuid
from decimal import Decimal

import psycopg
import pytest
from conftest import DB_URL

from warden.runlog import log_run
from warden.runtime import LlmCall, RunResult
from warden.tools.cost_check import check, main

MODEL = "cost-check-test-model"  # not a real model: the prices below are made up for the test


@pytest.fixture
def db():
    try:
        conn = psycopg.connect(DB_URL, connect_timeout=3)
    except psycopg.OperationalError as e:
        if os.environ.get("CI"):
            pytest.fail(f"database not reachable in CI: {e}")
        pytest.skip(f"database not reachable: {e}")
    conn.execute("grant warden_worker to current_user with set true, inherit false")  # rolled back with the transaction
    conn.execute("set local role warden_owner")
    for date, price_in, price_out in (("2000-01-01", 100, 100), ("2020-01-01", 3, 15), ("2999-01-01", 900, 900)):
        conn.execute("insert into warden.price_table (model, effective_date, input, output) values (%s, %s, %s, %s)",
                     (MODEL, date, price_in, price_out))
    conn.execute("reset role")
    conn.execute("set local role warden_worker")
    yield conn
    conn.rollback()
    conn.close()


def logged(conn, *models):
    calls = [LlmCall(model=m, input_tokens=1000, output_tokens=200, cost_usd=0.0061, messages=[], reply={}) for m in models]
    return log_run(conn, "a", f"evt-{uuid.uuid4()}", RunResult(events=calls, output=None))


def test_computes_from_the_latest_price_in_force(db, capsys):
    run_id = logged(db, MODEL, MODEL)
    assert check(db, run_id) == 0  # (1000 * 3 + 200 * 15) / 1e6 = 0.006 per call
    out = capsys.readouterr().out
    assert "computed 0.00600000, logged 0.006100" in out and "total computed 0.01200000, logged 0.012200" in out


@pytest.mark.parametrize(("typed", "code"), [
    ("0.012", 0), ("0.0120", 0), ("0.01", 0),  # rounded as a dashboard would show it
    ("0.013", 1), ("0.0121", 1), ("0.0122", 1), ("0", 1),  # "0" must not pass on a loose tolerance
])
def test_dashboard_is_compared_at_the_precision_typed(db, capsys, typed, code):
    assert check(db, logged(db, MODEL, MODEL), Decimal(typed)) == code
    out = capsys.readouterr().out
    assert "tolerance" in out and ("MISMATCH" in out) == bool(code)


def test_model_without_a_price_is_never_counted_as_zero(db, capsys):
    assert check(db, logged(db, MODEL, "unpriced-test-model"), Decimal("0.006")) == 2
    out = capsys.readouterr().out
    assert "computed no price" in out and "total incomplete: 1 of 2" in out
    assert "total computed" not in out and "dashboard" not in out


def test_unknown_run(db, capsys):
    assert check(db, uuid.uuid4()) == 2
    assert "no LLM calls" in capsys.readouterr().out


@pytest.mark.parametrize("bad", ["abc", "NaN", "-1", "inf"])
def test_bad_dashboard_value_is_a_usage_error(bad):
    with pytest.raises(SystemExit) as caught:
        main(["--run", str(uuid.uuid4()), "--dashboard", bad])
    assert caught.value.code == 2


def test_missing_or_broken_url_exits_2_without_printing_it(monkeypatch, capsys):
    monkeypatch.setattr(os, "environ", {})
    assert main(["--run", str(uuid.uuid4())]) == 2
    secret = "Zq7" + "plantedZq7"
    monkeypatch.setattr(os, "environ", {"WARDEN_WORKER_DATABASE_URL": "nonsense " + secret})
    assert main(["--run", str(uuid.uuid4())]) == 2
    out = capsys.readouterr()
    assert secret not in out.out + out.err and "database error: ProgrammingError" in out.out
