"""W2.3 gate: a planted fake secret never reaches the run-log tables, and one run is
reconstructable from the tables alone.

Seam: warden.runtime.run_agent -> warden.runlog.log_run -> warden.* tables. The database part runs
as warden_worker inside a transaction that is rolled back, so it leaves no rows behind.
"""
import json
import os

import litellm
import psycopg
import pytest
from conftest import DB_URL
from pydantic import BaseModel, ValidationError

from warden.redact import redact
from warden.runlog import log_failed_run, log_run
from warden.runtime import run_agent

REAL_COMPLETION = litellm.completion  # captured before any monkeypatch replaces it
# Built at runtime so the source never contains a string the secrets scan would flag.
PLANT = "sk-" + "TEST" + "0123456789abcdefABCDEF"
GH = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
PEM = "-----BEGIN " + "PRIVATE KEY-----\nMIIabc123\n-----END " + "PRIVATE KEY-----"
MODEL = "claude-sonnet-4-5"
TOOLS_SPEC = [{"type": "function", "function": {"name": "lookup", "description": "x", "parameters": {"type": "object", "properties": {"q": {"type": "string"}}}}}]


# ---- redaction unit tests (no database) ------------------------------------------------

@pytest.mark.parametrize("secret", [
    PLANT,
    GH,
    "github_pat_" + "11ABCDEFG0abcdefghijkl_mnopqrstuvwxyz0123456789",
    "nvapi-" + "abcdefghijklmnopqrstuvwxyz0123456789ABCDEFGHIJ",
    "AIza" + "SyA-abcdefghijklmnopqrstuvwxyz01234",
    "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijklmnop",
    PEM,
    "postgresql://warden_worker:" + "hunter2pass@db.example.com:5432/postgres",
])
def test_known_secret_shapes_are_redacted(secret):
    out = redact(f"before {secret} after")
    assert "[REDACTED]" in out
    assert out.startswith("before ") and out.endswith(" after")
    # the distinctive part of the secret is gone (the URL keeps its host, not its password)
    assert "hunter2pass" not in out and "abcdefghijklmnop" not in out and "MIIabc123" not in out and PLANT not in out and GH not in out


EMAIL = "jane.doe" + "@example.com"
PHONE = "+91 98765 43210"


@pytest.mark.parametrize("pii", [
    EMAIL,
    PHONE,
    "4111 1111 1111 1111",           # card number (the standard test number)
    "GB82WEST12345698765432",        # IBAN (the standard example)
    "078-05-1120",                   # US SSN (a long-published example)
])
def test_personal_data_is_redacted(pii):
    out = redact(f"contact {pii} today")
    assert pii not in out and "[REDACTED]" in out
    assert out.startswith("contact ") and out.endswith(" today")


def test_a_text_too_long_for_spacy_is_redacted_whole():
    text = "word " * 210_000 + "asha@example.com end"  # over spaCy's 1,000,000 character limit
    assert redact(text) == text.replace("asha@example.com", "[REDACTED]")


def test_ordinary_issue_text_is_left_alone():
    text = "Fix crash in warden/runtime.py when issue #42 is opened by @octocat at 2026-12-21T10:00:00Z, see https://github.com/acme/repo/issues/42 commit 3b49659 version 1.114.2 cost 0.00033"
    assert redact(text) == text


def test_redaction_walks_nested_data_and_secret_keys():
    data = {"a": [PLANT, {"b": f"x {PLANT}"}], "api_key": "plainvalue1", "Authorization": "Bearer abc", "n": 3, "ok": "hello"}
    out = redact(data)
    assert PLANT not in json.dumps(out)
    assert out["api_key"] == "[REDACTED]" and out["Authorization"] == "[REDACTED]"
    assert out["n"] == 3 and out["ok"] == "hello"
    assert data["a"][0] == PLANT  # input is not mutated


# ---- database part ---------------------------------------------------------------------

class Out(BaseModel):
    answer: str


def lookup(q: str) -> str:
    return f"found {q} ok"


def scripted(monkeypatch, final_json):
    turns = iter([{"mock_tool_calls": [{"id": "call_1", "type": "function", "function": {"name": "lookup", "arguments": json.dumps({"q": PLANT})}}]}, {"mock_response": final_json}])
    monkeypatch.setattr(litellm, "completion", lambda **kw: REAL_COMPLETION(model=kw["model"], messages=kw["messages"], **next(turns)))


@pytest.fixture
def db():
    try:
        conn = psycopg.connect(DB_URL, connect_timeout=3)
    except psycopg.OperationalError as e:
        if os.environ.get("CI"):
            pytest.fail(f"database not reachable in CI: {e}")
        pytest.skip(f"database not reachable: {e}")
    conn.execute("grant warden_worker to current_user with set true, inherit false")  # rolled back with the transaction
    conn.execute("set local role warden_worker")
    yield conn
    conn.rollback()
    conn.close()


def test_planted_secret_never_reaches_the_tables(db, monkeypatch):
    scripted(monkeypatch, json.dumps({"answer": f"done {PLANT}"}))
    result = run_agent(MODEL, [{"role": "user", "content": f"look up {PLANT}, mail {EMAIL}, call {PHONE}"}], {"lookup": lookup}, Out, tools_spec=TOOLS_SPEC)
    run_id = log_run(db, "agent_github_digest", "evt-redaction-1", result)
    dump = "\n".join(
        row[0] for t in ("runs", "steps", "llm_calls", "tool_calls")
        for row in db.execute(f"select x::text from warden.{t} x where run_id = %s", (run_id,))
    )
    assert PLANT not in dump and EMAIL not in dump and PHONE not in dump
    assert "[REDACTED]" in dump


def test_run_is_reconstructable_from_tables_alone(db, monkeypatch):
    scripted(monkeypatch, json.dumps({"answer": "all good"}))
    result = run_agent(MODEL, [{"role": "user", "content": "look something up"}], {"lookup": lookup}, Out, tools_spec=TOOLS_SPEC)
    run_id = log_run(db, "agent_github_digest", "evt-recon-1", result)

    run = db.execute("select agent_name, trigger_event_id, status, cap_hit, output_redacted from warden.runs where run_id = %s", (run_id,)).fetchone()
    assert run == ("agent_github_digest", "evt-recon-1", "succeeded", False, {"answer": "all good"})

    steps = db.execute("select step_no, kind from warden.steps where run_id = %s order by step_no", (run_id,)).fetchall()
    assert steps == [(1, "llm"), (2, "tool"), (3, "llm")]

    llm = db.execute("select step_no, model, input_tokens, prompt_redacted, response_redacted from warden.llm_calls where run_id = %s order by step_no", (run_id,)).fetchall()
    assert [r[0] for r in llm] == [1, 3]
    assert llm[0][1] == MODEL and llm[0][3] == [{"role": "user", "content": "look something up"}]
    assert llm[0][4]["tool_calls"][0]["function"]["name"] == "lookup"
    assert llm[1][4]["content"] == json.dumps({"answer": "all good"})
    assert len(llm[1][3]) == 3  # user, assistant tool request, tool result: the exact prompt of the second call

    tool = db.execute("select step_no, tool_name, args_redacted, result_redacted from warden.tool_calls where run_id = %s", (run_id,)).fetchone()
    assert tool[:2] == (2, "lookup") and "[REDACTED]" in json.dumps(tool[2]) and "ok" in tool[3]


def test_failed_run_is_logged_with_steps_so_far_and_redacted_error(db, monkeypatch):
    call = {"id": "c", "type": "function", "function": {"name": PLANT, "arguments": "{}"}}  # a tool name that is not allowlisted
    monkeypatch.setattr(litellm, "completion", lambda **kw: REAL_COMPLETION(model=kw["model"], messages=kw["messages"], mock_tool_calls=[call]))
    with pytest.raises(PermissionError) as caught:
        run_agent(MODEL, [{"role": "user", "content": "go"}], {}, Out, tools_spec=TOOLS_SPEC)
    run_id = log_failed_run(db, "agent_github_digest", "evt-fail-1", caught.value)
    status, cap_hit, error = db.execute("select status, cap_hit, error from warden.runs where run_id = %s", (run_id,)).fetchone()
    assert (status, cap_hit) == ("failed", False)
    assert error.startswith("PermissionError: tool not allowed") and PLANT not in error and "[REDACTED]" in error
    assert db.execute("select kind from warden.steps where run_id = %s order by step_no", (run_id,)).fetchall() == [("llm",), ("tool",)]  # the refused call is logged too
    assert PLANT not in str(db.execute("select * from warden.tool_calls where run_id = %s", (run_id,)).fetchone())


def test_invalid_output_run_is_logged_as_failed(db, monkeypatch):
    monkeypatch.setattr(litellm, "completion", lambda **kw: REAL_COMPLETION(model=kw["model"], messages=kw["messages"], mock_response='{"nope": 1}'))
    with pytest.raises(ValidationError) as caught:
        run_agent(MODEL, [{"role": "user", "content": "go"}], {}, Out)
    run_id = log_failed_run(db, "agent_github_digest", "evt-fail-2", caught.value)
    status, error = db.execute("select status, error from warden.runs where run_id = %s", (run_id,)).fetchone()
    assert status == "failed" and error.startswith("ValidationError")


def test_a_token_cut_short_by_pydantic_does_not_reach_the_error_column(db, monkeypatch):
    token = "ghp_" + "Ab1" * 12
    monkeypatch.setattr(litellm, "completion", lambda **kw: REAL_COMPLETION(
        model=kw["model"], messages=kw["messages"], mock_response=f"xx {token} {'y' * 200} {token}"))
    with pytest.raises(ValidationError) as caught:
        run_agent(MODEL, [{"role": "user", "content": "go"}], {}, Out)
    assert "ghp_" in str(caught.value)  # the raw message does carry a fragment
    run_id = log_failed_run(db, "agent_github_digest", "evt-fail-cut", caught.value)
    assert "ghp_" not in db.execute("select error from warden.runs where run_id = %s", (run_id,)).fetchone()[0]


def test_failure_without_events_still_logs_a_failed_run(db):
    run_id = log_failed_run(db, "agent_github_digest", "evt-fail-3", RuntimeError("boom"))  # raised before any model call
    assert db.execute("select status, error from warden.runs where run_id = %s", (run_id,)).fetchone() == ("failed", "RuntimeError: boom")
    assert db.execute("select count(*) from warden.steps where run_id = %s", (run_id,)).fetchone() == (0,)


def test_cap_hit_run_is_logged(db, monkeypatch):
    call = {"id": "c", "type": "function", "function": {"name": "lookup", "arguments": "{}"}}
    monkeypatch.setattr(litellm, "completion", lambda **kw: REAL_COMPLETION(model=kw["model"], messages=kw["messages"], mock_tool_calls=[call]))
    result = run_agent(MODEL, [{"role": "user", "content": "loop"}], {"lookup": lambda: "x"}, Out, tools_spec=TOOLS_SPEC, cost_cap_usd=0.0005)
    run_id = log_run(db, "agent_github_digest", "evt-cap-1", result)
    row = db.execute("select status, cap_hit, error from warden.runs where run_id = %s", (run_id,)).fetchone()
    assert row == ("cap_hit", True, "cap_hit:cost")


P = "Zq7" + "hunter2Zq7"


@pytest.mark.parametrize("text", [
    "sb_secret_" + "AbCdEf0123456789" + P,
    "sbp_" + "0123456789abcdef0123" + P,
    "xoxb-" + "123456789012-abcdef" + P,
    f"password={P}", f"password: {P}", f"Authorization: Basic {P}", f"redis://:{P}@h:6379",
    json.dumps({"password": P}), json.dumps(json.dumps({"api_key": P})), json.dumps({"secret": f'a"b {P}'}),
])
def test_more_secret_shapes_are_redacted(text):
    out = redact(f"before {text}")
    assert P not in out and "[REDACTED]" in out and out.startswith("before ")


def test_aws_key_and_nul_are_removed():
    assert redact("id " + "AKIA" + "IOSFODNN7EXAMPLE" + " end") == "id [REDACTED] end"
    assert redact({"a\x00": "b\x00c"}) == {"a": "bc"}


def test_failed_event_can_be_logged_again_but_a_finished_one_cannot(db, monkeypatch):
    log_failed_run(db, "a", "evt-retry", RuntimeError("one"))
    log_failed_run(db, "a", "evt-retry", RuntimeError("two"))
    monkeypatch.setattr(litellm, "completion", lambda **kw: REAL_COMPLETION(model=kw["model"], messages=kw["messages"], mock_response='{"answer": "ok"}'))
    result = run_agent(MODEL, [{"role": "user", "content": "go"}], {}, Out)
    log_run(db, "a", "evt-retry", result)
    with pytest.raises(psycopg.errors.UniqueViolation):
        log_run(db, "a", "evt-retry", result)
