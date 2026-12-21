"""Redact secrets from anything written to the run log. Applied at write time (docs/01 Observability).

Pattern based, so it catches known secret shapes and secret-named keys, not every possible secret.
Personal data: email, phone, card, IBAN and US SSN through Presidio. Names and addresses are not covered (D34).
"""
import logging
import re
from functools import lru_cache
from typing import Any

from presidio_analyzer import AnalyzerEngine
from presidio_analyzer.nlp_engine import NlpEngineProvider

logging.getLogger("presidio-analyzer").setLevel(logging.ERROR)  # it warns about every unsupported recogniser at startup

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


# Personal data found by Presidio's pattern recognisers (D34). PERSON and LOCATION are left out on purpose:
# spaCy's small model flags repo and tool names. India Aadhaar and PAN are not in Presidio's English registry here.
_PII_ENTITIES = ["EMAIL_ADDRESS", "PHONE_NUMBER", "CREDIT_CARD", "IBAN_CODE", "US_SSN"]


@lru_cache(maxsize=1)
def _analyzer() -> AnalyzerEngine:  # loading the spaCy model takes about a second, so do it once
    nlp = NlpEngineProvider(nlp_configuration={
        "nlp_engine_name": "spacy", "models": [{"lang_code": "en", "model_name": "en_core_web_sm"}],
    }).create_engine()
    return AnalyzerEngine(nlp_engine=nlp, supported_languages=["en"])


def _redact_pii(text: str) -> str:
    for r in sorted(_analyzer().analyze(text=text, language="en", entities=_PII_ENTITIES), key=lambda r: r.start, reverse=True):
        text = text[:r.start] + REDACTED + text[r.end:]
    return text


def redact(value: Any) -> Any:
    """Return a copy of value with secrets and personal data replaced by [REDACTED]. Never mutates the input."""
    if isinstance(value, str):
        for p in _PATTERNS:
            value = p.sub(REDACTED, value)
        return _redact_pii(_URL_PASSWORD.sub(rf"\1{REDACTED}\2", value))
    if isinstance(value, dict):
        return {k: REDACTED if isinstance(k, str) and _SECRET_KEY.search(k) else redact(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    return value
