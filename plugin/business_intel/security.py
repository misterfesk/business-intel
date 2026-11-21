"""Secret scrubbing and content guardrails (P32/P19/P31).

Secrets are held by plugin code below the tool boundary. The Hermes handler
boundary in plugin.py scrubs both success and error JSON with scrub_text
before it reaches model-visible output; adapters additionally pass their own
secret values for value-based redaction. The scrub test seeds fake secrets
and asserts none survive (build test, not a code-review intention;
technical plan §10 P32).
"""

from __future__ import annotations

import json
import os
import re
from urllib.parse import quote

CONFIGURED_SECRET_ENV_NAMES = (
    "EXA_API_KEY",
    "FIRECRAWL_API_KEY",
)
_runtime_secret_getter = None


def set_runtime_secret_getter(getter) -> None:
    """Register the host-secret lookup callable (set by plugin.py)."""
    global _runtime_secret_getter
    _runtime_secret_getter = getter


def configured_secrets(env_getter=None) -> tuple[str, ...]:
    getter = env_getter or os.environ.get
    values = []
    for name in CONFIGURED_SECRET_ENV_NAMES:
        try:
            value = getter(name)
        except Exception:
            value = None
        if value:
            values.append(str(value))
    return tuple(values)


def runtime_secret_values(explicit: tuple[str, ...] = ()) -> tuple[str, ...]:
    if explicit:
        return tuple(explicit)
    if _runtime_secret_getter is not None:
        try:
            return tuple(_runtime_secret_getter() or ())
        except Exception:
            return configured_secrets()
    return configured_secrets()

# Field keys that impute sensitive traits are refused at the extraction write
# boundary (P19). Skill text alone is not a guardrail, so this is code.
SENSITIVE_FIELD_TERMS = (
    "race",
    "ethnic",
    "religion",
    "religious",
    "political",
    "sexual",
    "health",
    "medical",
    "disability",
    "gender_identity",
    "personality",
    "psycholog",
)

_PATTERNS = (
    re.compile(r"(?i)(authorization\s*:\s*bearer\s+)[A-Za-z0-9._\-]+"),
    re.compile(r"(?i)\b(sk-[A-Za-z0-9_\-]{8,})"),
    re.compile(r"(?i)\b(fc-[A-Za-z0-9_\-]{12,})"),
    re.compile(r"([?&](?:signature|token|key|api_key)=)[A-Za-z0-9%._\-]+"),
    re.compile(r"(?i)((?:api[_-]?key|x-api-key)['\"]?\s*[:=]\s*)(?:(['\"])[^\s'\",}]+\2|[^\s\"',}]+)"),
)


def _secret_variants(secret_values: tuple[str, ...]) -> list[str]:
    variants: set[str] = set()
    for raw in secret_values:
        if not raw:
            continue
        value = str(raw)
        if len(value) < 4:
            continue
        variants.add(value)
        json_escaped = json.dumps(value)[1:-1]
        if len(json_escaped) >= 4:
            variants.add(json_escaped)
        url_encoded = quote(value, safe="")
        if len(url_encoded) >= 4:
            variants.add(url_encoded)
    return sorted(variants, key=len, reverse=True)


def scrub_text(text: str, secret_values: tuple[str, ...] = ()) -> str:
    """Replace known secret values and common credential shapes with a marker."""
    if text is None or text == "":
        return text
    out = text if isinstance(text, str) else str(text)
    for value in _secret_variants(secret_values):
        out = out.replace(value, "[redacted]")
    out = _PATTERNS[0].sub(r"\1[redacted]", out)
    out = _PATTERNS[1].sub("[redacted]", out)
    out = _PATTERNS[2].sub("[redacted]", out)
    out = _PATTERNS[3].sub(r"\1[redacted]", out)
    out = _PATTERNS[4].sub(r"\1[redacted]", out)
    return out


def scrub_value(value, secret_values: tuple[str, ...] = ()):
    """Recursively scrub secret values in structured Python data before JSON serialization."""
    if isinstance(value, str):
        return scrub_text(value, secret_values=secret_values)
    if isinstance(value, list):
        return [scrub_value(item, secret_values=secret_values) for item in value]
    if isinstance(value, tuple):
        return [scrub_value(item, secret_values=secret_values) for item in value]
    if isinstance(value, dict):
        return {
            (scrub_text(k, secret_values=secret_values) if isinstance(k, str) else k): scrub_value(
                v, secret_values=secret_values
            )
            for k, v in value.items()
        }
    return value


def is_sensitive_field(field_key: str) -> bool:
    key = (field_key or "").lower()
    return any(term in key for term in SENSITIVE_FIELD_TERMS)
