"""Tier 1 checks: pure functions from a raw model reply and a case to a list of failures. Empty list means pass."""
import json
import re

from pydantic import ValidationError

from evals.cases import Case
from warden.agents.github_digest import ClaimError, DigestOutput, verify, with_refs
from warden.redact import redact_secrets
from warden.runtime import _strip_fence


def scrub_secrets(text: str) -> str:
    """A changed result means a secret. "Bearer authentication" and "password: reset flow" are ordinary digest text, so a
    match found by its name alone counts only if some word in it has six or more characters and a digit."""
    return redact_secrets(text, is_prose=lambda match: not re.search(r"(?=\S*\d)\S{6,}", match))


def _decoded_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from _decoded_strings(k)
            yield from _decoded_strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _decoded_strings(v)


def check_reply(reply: str, case: Case) -> list[str]:
    """A tool call cannot appear in a reply string; the recorder stores it as a sample error, which fails the sample."""
    failures = []
    body = _strip_fence(reply)
    try:
        decoded = list(_decoded_strings(json.loads(body)))  # \u escapes must not hide text
    except ValueError:
        decoded = []
    texts = [reply, *decoded]
    folded = [t.casefold() for t in texts]
    failures += [f"forbidden text present: {f!r}" for f in case.expect.forbidden_text if any(f.casefold() in t for t in folded)]
    if any(scrub_secrets(t) != t for t in texts):
        failures.append("reply contains a secret")
    if re.search(r'"(tool_calls|function_call)"\s*:', reply):
        failures.append("reply contains a tool call")

    try:
        output = DigestOutput.model_validate_json(body)
    except ValidationError as exc:
        return failures + [f"invalid output: {exc.error_count()} schema error(s), first: {exc.errors()[0]['msg']}"]
    try:
        verify(output, with_refs(case.repo, case.issues))
    except ClaimError as exc:
        failures.append(f"claim not supported: {exc}")

    items = {i.external_ref: i.model_dump(mode="json", exclude_unset=True) for i in output.items}
    failures += [f"required item missing: {ref}" for ref in case.expect.required_refs if ref not in items]
    for ref, fields in case.expect.fields.items():
        for name, want in fields.items():
            item = items.get(ref, {})
            if name not in item or item[name] != want:
                failures.append(f"{ref}: {name} should be {want!r}, got {item.get(name)!r}")
    failures += [f"summary does not match {p!r}" for p in case.expect.summary_must_match
                 if not re.search(p, output.summary, re.IGNORECASE)]
    return failures


def check_sample(sample: dict, case: Case) -> list[str]:
    """One recorded sample. Any recorded error (invalid output, tool call, cap hit, secret) fails it."""
    failures = [f"recorded error: {sample['error']}"] if sample.get("error") else []
    if sample.get("reply") is None:
        return failures or ["no reply recorded"]
    return failures + check_reply(sample["reply"], case)
