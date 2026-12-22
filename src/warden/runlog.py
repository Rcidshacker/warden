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

    Runs on a connection logged in as warden_worker. A second finished run for the same
    trigger_event_id fails on the unique key; failed runs do not count, so a failed event can be tried again (D36).
    """
    cap = next((e for e in result.events if e.type == "cap_hit"), None)
    final = next((e for e in result.events if e.type == "final"), None)
    return _write(conn, agent_name, trigger_event_id, result.events, "cap_hit" if cap else "succeeded",
                  f"cap_hit:{cap.cap}" if cap else None, final.output if final else None)


def log_failed_run(conn: psycopg.Connection, agent_name: str, trigger_event_id: str, exc: Exception) -> UUID:
    """Log a run that raised: status failed, the redacted error, and the steps taken before it failed (exc.events from run_agent)."""
    return _write(conn, agent_name, trigger_event_id, getattr(exc, "events", []), "failed", redact(f"{type(exc).__name__}: {exc}"), None)


def _write(conn, agent_name, trigger_event_id, events, status, error, output) -> UUID:
    llm = [e for e in events if e.type == "llm_call"]
    run_id = conn.execute(
        "insert into warden.runs (agent_name, trigger_event_id, status, cost_usd, cap_hit, error, output_redacted)"
        " values (%s, %s, %s, %s, %s, %s, %s) returning run_id",
        (agent_name, trigger_event_id, status, sum(e.cost_usd for e in llm), status == "cap_hit", error,
         _jsonb(output) if output is not None else None),
    ).fetchone()[0]
    step_no = 0
    for e in events:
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
                "insert into warden.tool_calls (run_id, step_no, tool_name, args_redacted, result_redacted, latency_ms, error)"
                " values (%s, %s, %s, %s, %s, %s, %s)",
                (run_id, step_no, redact(e.name), _jsonb(e.args), redact(e.result), e.latency_ms, redact(e.error) if e.error else None),
            )
    return run_id
