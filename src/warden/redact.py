"""Redact secrets from anything written to the run log. Applied at write time (docs/01 Observability).

Pattern based, so it catches known secret shapes and secret-named keys, not every possible secret.
Personal data: email, phone, card, IBAN and US SSN through Presidio. Names and addresses are not covered (D34).
"""
import logging
import re
from collections.abc import Callable
from functools import lru_cache
from typing import Any

from pydantic import ValidationError

logging.getLogger("presidio-analyzer").setLevel(logging.ERROR)  # it warns about every unsupported recogniser at startup

REDACTED = "[REDACTED]"

_PATTERNS = [re.compile(p, re.DOTALL) for p in (
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
    r"\bsk-[A-Za-z0-9_\-]{8,}",                       # OpenAI/Anthropic style
    r"\bsb_secret_[A-Za-z0-9_\-]{10,}",                # Supabase
    r"\bsbp_[A-Za-z0-9_]{20,}",
    r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b",                  # AWS access key ids
    r"\bxox[a-z]-[A-Za-z0-9\-]{10,}",                 # Slack
    r"\bgh[pousr]_[A-Za-z0-9]{20,}",                  # GitHub tokens
    r"\bgithub_pat_[A-Za-z0-9_]{20,}",
    r"\bnvapi-[A-Za-z0-9_\-]{20,}",                   # NVIDIA
    r"\bAIza[0-9A-Za-z_\-]{30,}",                     # Google API keys
    r"\beyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+",  # JWTs
)]
_BEARER = re.compile(r"\bBearer\s+[A-Za-z0-9._\-]+")
_URL_PASSWORD = re.compile(r"(\b[a-z][a-z0-9+.\-]*://[^\s:/@]*:)[^\s@/]+(@)")
# "tokens" (token counts) must not match; "access_token" and "token" must.
_SECRET_NAME = r"(?:password|passwd|secret|(?<![a-z])token(?!s)|api[_-]?key|authorization|private[_-]?key)"
_SECRET_KEY = re.compile(_SECRET_NAME, re.IGNORECASE)
# The same names inside a string: `password=x`, `"password": "x"` and the escaped form JSON takes when nested in JSON.
_SECRET_PAIR = re.compile(
    rf"""({_SECRET_NAME}[\w-]{{0,40}}(?:\\*["'])?\s*[:=]\s*)"""
    r"""(?:(?P<q>\\*["'])[^\n]*?(?<!\\)(?P=q)|\\*["']?(?:(?:Basic|Bearer)\s+)?(?:[^\s"'\\&]|\\\\)+)""", re.IGNORECASE)


# Personal data found by Presidio's pattern recognisers (D34). PERSON and LOCATION are left out on purpose:
# spaCy's small model flags repo and tool names. India Aadhaar and PAN are not in Presidio's English registry here.
_PII_ENTITIES = ["EMAIL_ADDRESS", "PHONE_NUMBER", "CREDIT_CARD", "IBAN_CODE", "US_SSN"]


@lru_cache(maxsize=1)
def _analyzer():  # loading the spaCy model takes about a second, so do it once
    # imported here: it takes seconds, and approve and apply never need it
    from presidio_analyzer import AnalyzerEngine
    from presidio_analyzer.nlp_engine import NlpEngineProvider

    nlp = NlpEngineProvider(nlp_configuration={
        "nlp_engine_name": "spacy", "models": [{"lang_code": "en", "model_name": "en_core_web_sm"}],
    }).create_engine()
    return AnalyzerEngine(nlp_engine=nlp, supported_languages=["en"])


# spaCy refuses a text over 1,000,000 characters, and a digest prompt can be longer. Pieces end at whitespace.
# shortcut: personal data with a space in it that lies across a piece boundary is missed; overlap the pieces if that matters.
_PIECE = re.compile(r".{1,100000}(?:\s|\Z)|.{1,100000}", re.DOTALL)


def _redact_pii(text: str) -> str:
    return "".join(_redact_piece(piece) for piece in _PIECE.findall(text))


def _redact_piece(text: str) -> str:
    for r in sorted(_analyzer().analyze(text=text, language="en", entities=_PII_ENTITIES), key=lambda r: r.start, reverse=True):
        text = text[:r.start] + REDACTED + text[r.end:]
    return text


def redact_secrets(text: str, is_prose: Callable[[str], bool] = lambda match: False) -> str:
    """Secrets only, no personal data. is_prose may spare a match found by its name alone ("password: ...", "Bearer ...")."""
    for p in _PATTERNS:
        text = p.sub(REDACTED, text)
    text = _BEARER.sub(lambda m: m[0] if is_prose(m[0]) else REDACTED, text)
    text = _SECRET_PAIR.sub(lambda m: m[0] if is_prose(m[0]) else m[1] + REDACTED, text)
    return _URL_PASSWORD.sub(rf"\1{REDACTED}\2", text)


def describe_error(exc: BaseException) -> str:
    """One redacted line for a log. A ValidationError quotes a shortened copy of the reply, which can cut a secret so that
    no pattern matches it, so only the error count and the first message are kept."""
    if isinstance(exc, ValidationError):
        return redact(f"ValidationError: {exc.error_count()} error(s), first: {exc.errors()[0]['msg']}")
    return redact(f"{type(exc).__name__}: {exc}")


def redact(value: Any) -> Any:
    """Return a copy of value with secrets and personal data replaced by [REDACTED]. Never mutates the input."""
    if isinstance(value, str):
        return _redact_pii(redact_secrets(value.replace("\x00", "")))  # Postgres text and jsonb cannot store NUL
    if isinstance(value, dict):
        return {k.replace("\x00", "") if isinstance(k, str) else k: REDACTED if isinstance(k, str) and _SECRET_KEY.search(k) else redact(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    return value
