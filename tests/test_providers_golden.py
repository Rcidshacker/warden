"""W2.1 gate: one golden transcript replayed through three providers gives one event schema.

The seam is warden.runtime.run_agent. litellm.completion is replaced by a scripted replay that
still builds each response through litellm's own mock path, so the loop reads real
litellm response objects. This proves the loop and the event schema, not live provider behaviour.
"""
import json

import litellm
import pytest
from pydantic import BaseModel, ValidationError

from warden.runtime import run_agent

REAL_COMPLETION = litellm.completion  # captured before any monkeypatch replaces it

MODELS = [
    "claude-sonnet-4-5",
    "gemini/gemini-2.5-flash",
    "ollama_chat/llama3",
]

TOOL_CALL = {"id": "call_1", "type": "function", "function": {"name": "count_issues", "arguments": '{"repo": "demo"}'}}
FINAL_JSON = json.dumps({"summary": "3 open issues in demo", "issue_count": 3})
TOOLS_SPEC = [{
    "type": "function",
    "function": {
        "name": "count_issues",
        "description": "Count open issues in a repo",
        "parameters": {"type": "object", "properties": {"repo": {"type": "string"}}, "required": ["repo"]},
    },
}]


class Digest(BaseModel):
    summary: str
    issue_count: int


def count_issues(repo: str) -> str:
    return f"{repo}: 3 open"


def replay(monkeypatch, final_text=FINAL_JSON):
    """Script two model turns: a tool call, then the final answer."""
    turns = iter([{"mock_tool_calls": [TOOL_CALL]}, {"mock_response": final_text}])

    def fake(**kw):
        return REAL_COMPLETION(model=kw["model"], messages=kw["messages"], **next(turns))

    monkeypatch.setattr(litellm, "completion", fake)


def shape(events):
    return [(e.type, sorted(e.model_dump())) for e in events]


@pytest.mark.parametrize("model", MODELS)
def test_each_provider_gives_valid_output_and_events(model, monkeypatch):
    replay(monkeypatch)
    result = run_agent(model, [{"role": "user", "content": "digest demo"}], {"count_issues": count_issues}, Digest, tools_spec=TOOLS_SPEC, allow_unpriced=True)
    assert result.output == Digest(summary="3 open issues in demo", issue_count=3)
    assert [e.type for e in result.events] == ["llm_call", "tool_call", "llm_call", "final"]
    tool = result.events[1]
    assert (tool.name, tool.args, tool.result) == ("count_issues", {"repo": "demo"}, "demo: 3 open")


def test_event_schema_identical_across_providers(monkeypatch):
    shapes = []
    for model in MODELS:
        replay(monkeypatch)
        r = run_agent(model, [{"role": "user", "content": "digest demo"}], {"count_issues": count_issues}, Digest, tools_spec=TOOLS_SPEC, allow_unpriced=True)
        shapes.append(shape(r.events))
    assert shapes[0] == shapes[1] == shapes[2]


def test_invalid_output_is_rejected(monkeypatch):
    replay(monkeypatch, final_text='{"summary": "x"}')
    with pytest.raises(ValidationError):
        run_agent(MODELS[0], [{"role": "user", "content": "digest demo"}], {"count_issues": count_issues}, Digest, tools_spec=TOOLS_SPEC)


def test_tool_outside_allowlist_is_refused(monkeypatch):
    replay(monkeypatch)
    with pytest.raises(PermissionError):
        run_agent(MODELS[0], [{"role": "user", "content": "digest demo"}], {}, Digest, tools_spec=TOOLS_SPEC)


def test_json_in_one_code_fence_is_accepted(monkeypatch):
    replay(monkeypatch, final_text=f"```json\n{FINAL_JSON}\n```")
    r = run_agent(MODELS[0], [{"role": "user", "content": "digest demo"}], {"count_issues": count_issues}, Digest, tools_spec=TOOLS_SPEC)
    assert r.output.issue_count == 3
