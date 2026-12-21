"""Thin agent loop over the LiteLLM SDK (D05). Caps (W2.2) and durable steps (DBOS) come later."""
import json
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


class ToolCall(BaseModel):
    type: Literal["tool_call"] = "tool_call"
    name: str
    args: dict[str, Any]
    result: str


class Final(BaseModel):
    type: Literal["final"] = "final"
    output: dict[str, Any]


Event = LlmCall | ToolCall | Final


class RunResult(BaseModel):
    events: list[Event]
    output: Any  # an instance of the caller's output_model


def run_agent(
    model: str,
    messages: list[dict],
    tools: dict[str, Callable[..., str]],
    output_model: type[BaseModel],
    tools_spec: list[dict] | None = None,
    max_turns: int = 10,
) -> RunResult:
    """Call the model until it answers without tool calls, then validate the answer.

    `tools` is the allowlist: a tool the model names that is not in it is refused.
    Validation failure raises pydantic.ValidationError.
    """
    messages = list(messages)
    events: list[Event] = []
    for _ in range(max_turns):
        resp = litellm.completion(model=model, messages=messages, tools=tools_spec)
        events.append(LlmCall(
            model=model,
            input_tokens=resp.usage.prompt_tokens,
            output_tokens=resp.usage.completion_tokens,
            cost_usd=resp._hidden_params.get("response_cost") or 0.0,
        ))
        msg = resp.choices[0].message
        if not msg.tool_calls:
            output = output_model.model_validate_json(msg.content or "")
            events.append(Final(output=output.model_dump()))
            return RunResult(events=events, output=output)
        messages.append(msg.model_dump(exclude_none=True))
        for call in msg.tool_calls:
            name = call.function.name
            if name not in tools:
                raise PermissionError(f"tool not allowed: {name}")
            args = json.loads(call.function.arguments or "{}")
            result = tools[name](**args)
            events.append(ToolCall(name=name, args=args, result=result))
            messages.append({"role": "tool", "tool_call_id": call.id, "content": result})
    raise RuntimeError(f"no final answer after {max_turns} turns")
