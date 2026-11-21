"""Tool result envelope shared by all model-facing handlers (plan Â§5)."""

from __future__ import annotations

from .constants import SCHEMA_VERSION
from .security import runtime_secret_values, scrub_text

SKILL_LOAD_HINT = 'Load the bundled workflow first: skill_view("business-intel:client-homework")'


def envelope(status: str, **fields) -> dict:
    result = {"status": status, "schema_version": SCHEMA_VERSION}
    result.update(fields)
    return result


def error(error_code: str, message: str, **fields) -> dict:
    return envelope(
        "error",
        error_code=error_code,
        error=scrub_text(message, secret_values=runtime_secret_values()),
        **fields,
    )


def optional_str(args: dict, key: str) -> str | None:
    value = args.get(key)
    if value is None or not isinstance(value, str):
        return None
    return value.strip() or None


def validate_args(
    args,
    schema: dict,
    *,
    forbidden_messages: dict[str, str] | None = None,
) -> dict | None:
    """Strict input validation shared across all model-facing handlers."""
    if not isinstance(args, dict):
        return error("validation_error", "args must be an object")
    if forbidden_messages:
        for key, message in forbidden_messages.items():
            if key in args:
                return error("validation_error", message)
    props = (schema.get("parameters") or {}).get("properties") or {}
    extra = sorted(str(k) for k in args if k not in props)
    if extra:
        return error("validation_error", f"unexpected argument(s): {', '.join(extra)}")
    for key, spec in props.items():
        if key not in args or args[key] is None:
            continue
        value = args[key]
        expected = spec.get("type")
        if expected == "string" and not isinstance(value, str):
            return error("validation_error", f"{key} must be a string")
        if expected == "integer" and (isinstance(value, bool) or not isinstance(value, int)):
            return error("validation_error", f"{key} must be an integer")
        if expected == "boolean" and not isinstance(value, bool):
            return error("validation_error", f"{key} must be a boolean")
        if expected == "object" and not isinstance(value, dict):
            return error("validation_error", f"{key} must be an object")
        if expected == "array" and not isinstance(value, list):
            return error("validation_error", f"{key} must be a list")
        if "enum" in spec and value not in spec["enum"]:
            choices = ", ".join(str(item) for item in spec["enum"])
            return error("validation_error", f"{key} must be one of: {choices}")
    return None
