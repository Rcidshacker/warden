"""W2.2 gate: a looping fixture halts at the cost cap or the time cap and logs cap_hit.

Seam: warden.runtime.run_agent. The fake model asks for a tool on every turn and never answers.
"""
import time

import litellm
import pytest
from pydantic import BaseModel

from warden.runtime import run_agent

REAL_COMPLETION = litellm.completion  # captured before any monkeypatch replaces it
MODEL = "claude-sonnet-4-5"
TOOL_CALL = {"id": "call_1", "type": "function", "function": {"name": "slow", "arguments": "{}"}}
TOOLS_SPEC = [{"type": "function", "function": {"name": "slow", "description": "x", "parameters": {"type": "object", "properties": {}}}}]
ASK = [{"role": "user", "content": "go"}]


class Out(BaseModel):
    x: int


@pytest.fixture
def looping_model(monkeypatch):
    monkeypatch.setattr(litellm, "completion", lambda **kw: REAL_COMPLETION(model=kw["model"], messages=kw["messages"], mock_tool_calls=[TOOL_CALL]))


def slow() -> str:
    time.sleep(0.05)
    return "done"


def test_cost_cap_halts_and_logs(looping_model):
    # one mocked call costs about $0.00033 on this model, so a $0.0005 cap trips on the second call
    r = run_agent(MODEL, ASK, {"slow": slow}, Out, tools_spec=TOOLS_SPEC, cost_cap_usd=0.0005, time_cap_s=60)
    assert r.cap_hit is True
    assert r.output is None
    assert r.events[-1].type == "cap_hit"
    assert r.events[-1].cap == "cost"
    assert [e.type for e in r.events].count("llm_call") == 2


def test_time_cap_halts_and_logs(looping_model):
    r = run_agent(MODEL, ASK, {"slow": slow}, Out, tools_spec=TOOLS_SPEC, cost_cap_usd=100, time_cap_s=0.2)
    assert r.cap_hit is True
    assert r.events[-1].type == "cap_hit"
    assert r.events[-1].cap == "time"


def test_normal_run_does_not_hit_cap(monkeypatch):
    monkeypatch.setattr(litellm, "completion", lambda **kw: REAL_COMPLETION(model=kw["model"], messages=kw["messages"], mock_response='{"x": 1}'))
    r = run_agent(MODEL, ASK, {}, Out)
    assert r.cap_hit is False
    assert r.output == Out(x=1)


def answers(cost=0.0, sleep=0.0, seen=None):
    def fake(**kw):
        if seen is not None:
            seen.append(kw)
        time.sleep(sleep)
        r = REAL_COMPLETION(model=kw["model"], messages=kw["messages"], mock_response='{"x": 1}')
        r._hidden_params["response_cost"] = cost
        return r
    return fake


@pytest.mark.parametrize(("cost", "sleep", "cap"), [(99.0, 0, "cost"), (0.0, 0.3, "time")])
def test_a_single_call_over_a_cap_halts(monkeypatch, cost, sleep, cap):
    monkeypatch.setattr(litellm, "completion", answers(cost, sleep))
    r = run_agent(MODEL, ASK, {}, Out, cost_cap_usd=0.5, time_cap_s=0.2)
    assert (r.cap_hit, r.output, r.events[-1].cap) == (True, None, cap)


def test_call_gets_the_time_left_and_a_token_limit(monkeypatch):
    seen = []
    monkeypatch.setattr(litellm, "completion", answers(seen=seen))
    run_agent(MODEL, ASK, {}, Out, time_cap_s=60, max_tokens=100)
    assert 0 < seen[0]["timeout"] <= 60 and seen[0]["max_tokens"] == 100 and seen[0]["max_retries"] == 0


def test_timeout_at_the_cap_is_a_cap_hit(monkeypatch):
    def hang(**kw):
        time.sleep(kw["timeout"] + 0.05)
        raise litellm.Timeout("timed out", model=kw["model"], llm_provider="anthropic")
    monkeypatch.setattr(litellm, "completion", hang)
    r = run_agent(MODEL, ASK, {}, Out, time_cap_s=0.1)
    assert r.cap_hit and r.events[-1].cap == "time"


@pytest.mark.parametrize("finish", ["length", "content_filter"])
def test_unfinished_reply_is_never_parsed(monkeypatch, finish):
    def fake(**kw):
        r = REAL_COMPLETION(model=kw["model"], messages=kw["messages"], mock_response='{"x": 1}')
        r.choices[0].finish_reason = finish
        return r
    monkeypatch.setattr(litellm, "completion", fake)
    with pytest.raises(RuntimeError, match=finish) as exc:
        run_agent(MODEL, ASK, {}, Out)
    assert [e.type for e in exc.value.events] == ["llm_call"]  # the call is still logged and costed


def test_unpriced_model_is_refused_before_any_call(monkeypatch):
    seen = []
    monkeypatch.setattr(litellm, "completion", answers(seen=seen))
    with pytest.raises(ValueError, match="no price"):
        run_agent("nvidia_nim/some/unknown-model", ASK, {}, Out)
    assert seen == []
    assert run_agent("nvidia_nim/some/unknown-model", ASK, {}, Out, allow_unpriced=True).output == Out(x=1)
