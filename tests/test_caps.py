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
