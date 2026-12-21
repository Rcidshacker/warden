"""Write one finished run to the warden.* log tables, redacted. Append-only: INSERT and SELECT are all the worker is granted."""
import hashlib
import json
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from warden.redact import redact
from warden.runtime import RunResult


def _jsonb(value) -> Jsonb:
    return Jsonb(redact(value))


def log_run(conn: psycopg.Connection, agent_name: str, trigger_event_id: str, result: RunResult) -> UUID:
    """Insert the run, its steps, llm_calls and tool_calls. The caller owns the transaction (commit or roll back).

    Runs on a connection logged in as warden_worker. A second call with the same trigger_event_id fails on the unique key.
    """
    llm = [e for e in result.events if e.type == "llm_call"]
    cap = next((e for e in result.events if e.type == "cap_hit"), None)
    final = next((e for e in result.events if e.type == "final"), None)
    run_id = conn.execute(
        "insert into warden.runs (agent_name, trigger_event_id, status, cost_usd, cap_hit, error, output_redacted)"
        " values (%s, %s, %s, %s, %s, %s, %s) returning run_id",
        (agent_name, trigger_event_id, "cap_hit" if cap else "succeeded", sum(e.cost_usd for e in llm),
         cap is not None, f"cap_hit:{cap.cap}" if cap else None, _jsonb(final.output) if final else None),
    ).fetchone()[0]
    step_no = 0
    for e in result.events:
        if e.type not in ("llm_call", "tool_call"):
            continue
        step_no += 1
        conn.execute("insert into warden.steps (run_id, step_no, kind) values (%s, %s, %s)",
                     (run_id, step_no, "llm" if e.type == "llm_call" else "tool"))
        if e.type == "llm_call":
            raw = hashlib.sha256(json.dumps(e.reply, sort_keys=True, default=str).encode()).hexdigest()
            conn.execute(
                "insert into warden.llm_calls (run_id, step_no, model, input_tokens, output_tokens, cost_usd,"
                " prompt_redacted, response_redacted, raw_sha256) values (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (run_id, step_no, e.model, e.input_tokens, e.output_tokens, e.cost_usd,
                 _jsonb(e.messages), _jsonb(e.reply), raw),
            )
        else:
            conn.execute(
                "insert into warden.tool_calls (run_id, step_no, tool_name, args_redacted, result_redacted, latency_ms)"
                " values (%s, %s, %s, %s, %s, %s)",
                (run_id, step_no, e.name, _jsonb(e.args), redact(e.result), e.latency_ms),
            )
    return run_id
