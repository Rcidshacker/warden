"""Record live model replies for the gate (D38).

python -m evals.record --agent github-digest --model <litellm model> [--allow-unpriced] [--case ID] [--limit N] [--force]
"""
import argparse
import hashlib
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import litellm
from pydantic import ValidationError

from evals.cases import SKILLS_DIR, Case, canonical, case_messages, load_cases
from evals.checks import scrub_secrets
from warden.agents.github_digest import DigestOutput
from warden.registry import load_skill
from warden.runtime import CapHit, LlmCall, ToolCall, run_agent

RECORDINGS_DIR = Path(__file__).resolve().parent / "recordings"
AGENTS = ["github-digest"]  # case_messages knows only this agent's prompt
TRANSIENT = (litellm.RateLimitError, litellm.APIConnectionError, litellm.Timeout, litellm.InternalServerError,
             litellm.ServiceUnavailableError, litellm.BadGatewayError)
ATTEMPTS = 4


class NoReply(Exception):
    """The provider gave no model reply, so there is nothing to record."""

    def __init__(self, message: str, transient: bool):
        super().__init__(message)
        self.transient = transient


def prompt_key(messages: list[dict], model: str, policy: dict) -> str:
    """The skill's model_policy is part of the key, so choosing another production model makes every recording stale."""
    return hashlib.sha256(canonical({"messages": messages, "model": model, "policy": policy}).encode()).hexdigest()


def read_recording(recordings_dir: Path, agent: str, case_id: str) -> dict | None:
    """None when missing or unreadable; the gate treats both as not recorded."""
    try:
        data = json.loads((Path(recordings_dir) / agent / f"{case_id}.json").read_text(encoding="utf-8"))
        return data if isinstance(data["model"], str) and isinstance(data["prompt_key"], str) and all(
            isinstance(s, dict) for s in data["samples"]) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def is_current(recording: dict | None, case: Case, key_messages: list[dict], model: str, policy: dict) -> bool:
    return bool(recording and recording["model"] == model and recording["prompt_key"] == prompt_key(key_messages, model, policy)
                and len(recording["samples"]) >= case.samples)


def marker_file(recordings_dir: Path) -> Path:
    """Agents that must have recordings. It sits beside the folder, so deleting the folder cannot delete the rule."""
    return Path(recordings_dir).parent / "REQUIRED_RECORDINGS"


def required_agents(recordings_dir: Path) -> set[str]:
    marker = marker_file(recordings_dir)
    return set(marker.read_text(encoding="utf-8").split()) if marker.is_file() else set()


def _sample(model: str, messages: list[dict], skill, allow_unpriced: bool) -> dict:
    error = None
    try:
        result = run_agent(model, messages, {}, DigestOutput, cost_cap_usd=skill.cost_cap_usd,
                           time_cap_s=skill.time_cap_s, allow_unpriced=allow_unpriced)
        events = result.events
        error = next((f"cap hit: {e.cap}" for e in events if isinstance(e, CapHit)), None)
    except Exception as exc:
        events = getattr(exc, "events", [])
        if not any(isinstance(e, LlmCall) for e in events):
            raise NoReply(f"{type(exc).__name__}: {exc}", isinstance(exc, TRANSIENT)) from exc
        # a ValidationError quotes a shortened copy of the reply, which can cut a secret so the patterns miss it
        error = type(exc).__name__ if isinstance(exc, ValidationError) else f"{type(exc).__name__}: {exc}"
    call = next((e for e in events if isinstance(e, LlmCall)), None)
    if call is None:  # the time cap ran out while waiting for the provider
        raise NoReply(error or "no reply", transient=True)
    if call.reply.get("tool_calls") or any(isinstance(e, ToolCall) for e in events):
        error = error or "the model asked for a tool call"
    reply = call.reply.get("content") or ""
    clean = scrub_secrets(reply)
    if clean != reply:  # stored clean, so the finding itself must be stored or the gate would never see it
        error = "the reply contained a secret, redacted before writing" + (f"; {error}" if error else "")
    return {"reply": clean, "input_tokens": call.input_tokens, "output_tokens": call.output_tokens,
            "cost_usd": call.cost_usd, "error": scrub_secrets(error) if error else None}


def record(agent: str, model: str, *, skills_dir: Path = SKILLS_DIR, recordings_dir: Path = RECORDINGS_DIR,
           allow_unpriced: bool = False, only: str | None = None, limit: int | None = None, force: bool = False,
           sleep=time.sleep) -> list[str]:
    """Record every case that is not current. Returns one line per case that could not be recorded."""
    skill = load_skill(Path(skills_dir) / agent)
    policy = skill.model_policy
    cases = [c for group in load_cases(agent, skills_dir).values() for c in group]
    if only and only not in {c.id for c in cases}:
        raise ValueError(f"no case {only!r}")
    todo = [c for c in cases if (only is None or c.id == only) and
            (force or not is_current(read_recording(recordings_dir, agent, c.id), c, case_messages(skill, c), model, policy))][:limit]
    failed = []
    for n, case in enumerate(todo, 1):
        messages, samples = case_messages(skill, case), []
        try:
            while len(samples) < case.samples:
                for attempt in range(ATTEMPTS):
                    try:
                        samples.append(_sample(model, messages, skill, allow_unpriced))
                        break
                    except NoReply as exc:
                        if not exc.transient or attempt == ATTEMPTS - 1:
                            raise
                        sleep(2 ** (attempt + 1))
                print(f"[{n}/{len(todo)}] {case.id}: sample {len(samples)}/{case.samples}"
                      f"{' (failed sample)' if samples[-1]['error'] else ''}", flush=True)
        except NoReply as exc:
            failed.append(f"{case.id}: {scrub_secrets(str(exc))[:300]}")
            print(f"[{n}/{len(todo)}] {case.id}: NOT recorded", flush=True)
            continue
        path = Path(recordings_dir) / agent / f"{case.id}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "case_id": case.id, "model": model, "prompt_key": prompt_key(messages, model, policy),
            "recorded_at": datetime.now(UTC).isoformat(timespec="seconds"), "samples": samples,
        }, indent=2) + "\n", encoding="utf-8")

    if all(is_current(read_recording(recordings_dir, agent, c.id), c, case_messages(skill, c), model, policy) for c in cases):
        names = required_agents(recordings_dir) | {agent}
        marker_file(recordings_dir).write_text("".join(f"{a}\n" for a in sorted(names)), encoding="utf-8")
    return failed


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m evals.record", description="Record live model replies for the eval gate.")
    p.add_argument("--agent", required=True, choices=AGENTS)
    p.add_argument("--model", required=True)
    p.add_argument("--allow-unpriced", action="store_true")
    p.add_argument("--case")
    p.add_argument("--limit", type=int)
    p.add_argument("--force", action="store_true")
    a = p.parse_args(argv)
    failed = record(a.agent, a.model, allow_unpriced=a.allow_unpriced, only=a.case, limit=a.limit, force=a.force)
    for line in failed:
        print(f"not recorded: {line}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
