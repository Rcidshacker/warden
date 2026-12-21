"""Thin agent loop over the LiteLLM SDK (D05). Caps (W2.2) and durable steps (DBOS) come later."""
import json
import time
from collections.abc import Callable
from typing import Any, Literal

import litellm
from pydantic import BaseModel


class LlmCall(BaseModel):
    type: Literal["llm_call"] = "llm_call"
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    messages: list[dict]  # the exact prompt sent, so a run can be rebuilt from its log
    reply: dict           # the assistant message that came back


class ToolCall(BaseModel):
    type: Literal["tool_call"] = "tool_call"
    name: str
    args: dict[str, Any]
    result: str
    latency_ms: int


class Final(BaseModel):
    type: Literal["final"] = "final"
    output: dict[str, Any]


class CapHit(BaseModel):
    type: Literal["cap_hit"] = "cap_hit"
    cap: Literal["cost", "time"]
    limit: float
    spent: float


Event = LlmCall | ToolCall | Final | CapHit


class RunResult(BaseModel):
    events: list[Event]
    output: Any  # an instance of the caller's output_model, or None when a cap halted the run
    cap_hit: bool = False


def run_agent(
    model: str,
    messages: list[dict],
    tools: dict[str, Callable[..., str]],
    output_model: type[BaseModel],
    tools_spec: list[dict] | None = None,
    max_turns: int = 10,
    cost_cap_usd: float = 5.0,  # runaway backstop, not steering (D17); defaults are a guess, tune on real cap-hit rate
    time_cap_s: float = 1800.0,
) -> RunResult:
    """Call the model until it answers without tool calls, then validate the answer.

    `tools` is the allowlist: a tool the model names that is not in it is refused.
    Validation failure raises pydantic.ValidationError.
    Caps are checked before each model call, so one slow call or tool can overshoot a cap by one step.
    A cap halts the run: the result has cap_hit=True, output=None and a final cap_hit event.
    Any exception is re-raised with the events so far on `exc.events`, so the worker can log the failed run.
    """
    events: list[Event] = []
    try:
        return _loop(model, list(messages), tools, output_model, tools_spec, max_turns, cost_cap_usd, time_cap_s, events)
    except Exception as exc:
        exc.events = events  # type: ignore[attr-defined]
        raise


def _loop(model, messages, tools, output_model, tools_spec, max_turns, cost_cap_usd, time_cap_s, events) -> RunResult:
    start = time.monotonic()
    for _ in range(max_turns):
        spent = sum(e.cost_usd for e in events if isinstance(e, LlmCall))
        elapsed = time.monotonic() - start
        for cap, limit, used in (("cost", cost_cap_usd, spent), ("time", time_cap_s, elapsed)):
            if used >= limit:
                events.append(CapHit(cap=cap, limit=limit, spent=used))
                return RunResult(events=events, output=None, cap_hit=True)
        resp = litellm.completion(model=model, messages=messages, tools=tools_spec)
        msg = resp.choices[0].message
        reply = msg.model_dump(exclude_none=True)
        events.append(LlmCall(
            model=model,
            input_tokens=resp.usage.prompt_tokens,
            output_tokens=resp.usage.completion_tokens,
            cost_usd=resp._hidden_params.get("response_cost") or 0.0,
            messages=list(messages),
            reply=reply,
        ))
        if not msg.tool_calls:
            output = output_model.model_validate_json(msg.content or "")
            events.append(Final(output=output.model_dump()))
            return RunResult(events=events, output=output)
        messages.append(reply)
        for call in msg.tool_calls:
            name = call.function.name
            if name not in tools:
                raise PermissionError(f"tool not allowed: {name}")
            args = json.loads(call.function.arguments or "{}")
            t0 = time.monotonic()
            result = tools[name](**args)
            events.append(ToolCall(name=name, args=args, result=result, latency_ms=round((time.monotonic() - t0) * 1000)))
            messages.append({"role": "tool", "tool_call_id": call.id, "content": result})
    raise RuntimeError(f"no final answer after {max_turns} turns")
