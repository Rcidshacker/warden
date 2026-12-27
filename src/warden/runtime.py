"""Thin agent loop over the LiteLLM SDK (D05). Cost and time caps are checked before each model call (W2.2)."""
import json
import re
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
    error: str | None = None  # set when the call was refused or raised


class Final(BaseModel):
    type: Literal["final"] = "final"
    output: dict[str, Any]


class CapHit(BaseModel):
    type: Literal["cap_hit"] = "cap_hit"
    cap: Literal["cost", "time"]
    limit: float
    spent: float


Event = LlmCall | ToolCall | Final | CapHit

_FENCE = re.compile(r"\s*```(?:json)?\s*\n(.*)\n\s*```\s*", re.DOTALL | re.IGNORECASE)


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
    max_tokens: int = 8192,  # output limit per call, so one call cannot run away before the cost cap is checked
    allow_unpriced: bool = False,
) -> RunResult:
    """Call the model until it answers without tool calls, then validate the answer.

    `tools` is the allowlist: a tool the model names that is not in it is refused.
    Validation failure raises pydantic.ValidationError.
    Caps are checked before and after each model call, and the call's timeout is the time left. A cap can still be
    overshot by one call's cost or one slow tool.
    A model LiteLLM has no price for is refused (its cost cap could never trip) unless allow_unpriced is set.
    A cap halts the run: the result has cap_hit=True, output=None and a final cap_hit event.
    Any exception is re-raised with the events so far on `exc.events`, so the worker can log the failed run.
    """
    events: list[Event] = []
    try:
        if not allow_unpriced and not _is_priced(model):
            raise ValueError(f"no price known for model {model!r}, so the cost cap cannot work; pass allow_unpriced=True to run it")
        return _loop(model, list(messages), tools, output_model, tools_spec, max_turns, cost_cap_usd, time_cap_s, max_tokens, events)
    except Exception as exc:
        exc.events = events  # type: ignore[attr-defined]
        raise


def _strip_fence(text: str) -> str:
    """Models often wrap correct JSON in one Markdown code fence."""
    match = _FENCE.fullmatch(text)
    return match.group(1) if match else text


def _is_priced(model: str) -> bool:
    entry = litellm.model_cost.get(model) or litellm.model_cost.get(model.split("/", 1)[-1]) or {}
    return bool(entry.get("input_cost_per_token") or entry.get("output_cost_per_token"))


def _loop(model, messages, tools, output_model, tools_spec, max_turns, cost_cap_usd, time_cap_s, max_tokens, events) -> RunResult:
    start = time.monotonic()

    def capped() -> RunResult | None:
        spent = sum(e.cost_usd for e in events if isinstance(e, LlmCall))
        elapsed = time.monotonic() - start
        for cap, limit, used in (("cost", cost_cap_usd, spent), ("time", time_cap_s, elapsed)):
            if used >= limit:
                events.append(CapHit(cap=cap, limit=limit, spent=used))
                return RunResult(events=events, output=None, cap_hit=True)
        return None

    for _ in range(max_turns):
        if halted := capped():
            return halted
        try:
            # no client retries: each retry would get the full timeout again
            resp = litellm.completion(model=model, messages=messages, tools=tools_spec, max_tokens=max_tokens,
                                      timeout=time_cap_s - (time.monotonic() - start), max_retries=0)
        except litellm.Timeout:
            if halted := capped():
                return halted
            raise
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
        if halted := capped():
            return halted
        finish = resp.choices[0].finish_reason
        if finish in ("length", "content_filter"):  # cut off or refused: do not parse it or run its tool calls
            raise RuntimeError(f"model stopped before finishing: {finish}")
        if not msg.tool_calls:
            output = output_model.model_validate_json(_strip_fence(msg.content or ""))
            events.append(Final(output=output.model_dump(mode="json")))
            return RunResult(events=events, output=output)
        messages.append(reply)
        for call in msg.tool_calls:
            name = call.function.name
            if name not in tools:  # logged before raising: the attempt must be visible in warden.tool_calls
                error = f"tool not allowed: {name}"
                events.append(ToolCall(name=name, args={"raw": call.function.arguments or ""}, result="", latency_ms=0, error=error))
                raise PermissionError(error)
            args = json.loads(call.function.arguments or "{}")
            t0 = time.monotonic()
            try:
                result = tools[name](**args)
            except Exception as exc:
                events.append(ToolCall(name=name, args=args, result="", latency_ms=round((time.monotonic() - t0) * 1000),
                                       error=f"{type(exc).__name__}: {exc}"))
                raise
            events.append(ToolCall(name=name, args=args, result=result, latency_ms=round((time.monotonic() - t0) * 1000)))
            messages.append({"role": "tool", "tool_call_id": call.id, "content": result})
    raise RuntimeError(f"no final answer after {max_turns} turns")
