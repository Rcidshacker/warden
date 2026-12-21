"""Redact secrets from anything written to the run log. Applied at write time (docs/01 Observability).

Pattern based, so it catches known secret shapes and secret-named keys, not every possible secret.
PII (Presidio) is not covered yet.
"""
import re
from typing import Any

REDACTED = "[REDACTED]"

_PATTERNS = [re.compile(p, re.DOTALL) for p in (
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
    r"\bsk-[A-Za-z0-9_\-]{8,}",                       # OpenAI/Anthropic style
    r"\bgh[pousr]_[A-Za-z0-9]{20,}",                  # GitHub tokens
    r"\bgithub_pat_[A-Za-z0-9_]{20,}",
    r"\bnvapi-[A-Za-z0-9_\-]{20,}",                   # NVIDIA
    r"\bAIza[0-9A-Za-z_\-]{30,}",                     # Google API keys
    r"\beyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+",  # JWTs
    r"\bBearer\s+[A-Za-z0-9._\-]+",
)]
_URL_PASSWORD = re.compile(r"(\b[a-z][a-z0-9+.\-]*://[^\s:/@]+:)[^\s@/]+(@)")
# "tokens" (token counts) must not match; "access_token" and "token" must.
_SECRET_KEY = re.compile(r"password|passwd|secret|(?<![a-z])token(?!s)|api[_-]?key|authorization|private[_-]?key", re.IGNORECASE)


def redact(value: Any) -> Any:
    """Return a copy of value with secrets replaced by [REDACTED]. Never mutates the input."""
    if isinstance(value, str):
        for p in _PATTERNS:
            value = p.sub(REDACTED, value)
        return _URL_PASSWORD.sub(rf"\1{REDACTED}\2", value)
    if isinstance(value, dict):
        return {k: REDACTED if isinstance(k, str) and _SECRET_KEY.search(k) else redact(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    return value
