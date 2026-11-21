"""Plugin registration with the Hermes host.

Registration stays thin: schemas/handlers live in tools.py (host-independent,
unit-tested without Hermes); this module only adapts them to the host --
register_tool with JSON-string results, durable state via
plugins.plugin_storage.plugin_db, the bundled skill via register_skill.

Ledger factory indirection (_ledger_factory) lets later milestones inject
adapters (search/fetch/LLM) without touching handler code, and lets tests
substitute fakes. Nothing here reads secrets; adapters do that below the tool
boundary (P32).
"""

import json
import os
from pathlib import Path

from .adapters import build_default_registry
from .command import COMMAND_ARGS_HINT, COMMAND_DESCRIPTION, COMMAND_NAME, make_biz_handler
from .ledger import Ledger
from .providers import build_fetcher, build_search_adapter
from .security import CONFIGURED_SECRET_ENV_NAMES, scrub_text, scrub_value, set_runtime_secret_getter
from .tools import HANDLERS, TOOLSET

PLUGIN_NAME = "business-intel"
SKILLS_DIR = Path(__file__).resolve().parent.parent / "skills"

_CTX = None


def _get_env(name: str) -> str | None:
    """Any env value below the tool boundary (P32): profile-scoped secret
    scope first, process environment as the single-profile fallback. Values
    are never returned to a tool result, prompt, or log."""
    try:
        from agent.secret_scope import get_secret

        value = get_secret(name)
        if value:
            return value
    except Exception:
        pass
    return os.environ.get(name) or None


def _get_exa_key() -> str | None:
    return _get_env("EXA_API_KEY")


class _HermesLlmExtractor:
    """ctx.llm adapter resolved at call time (the registration ctx is stored
    by register()). If no model is configured the call fails closed and
    source_fetch reports extraction as a named degraded step (P39)."""

    def complete_structured(self, **kwargs):
        ctx = _CTX
        if ctx is None or not hasattr(ctx, "llm"):
            raise RuntimeError("ctx.llm is not available on the registration context")
        return ctx.llm.complete_structured(**kwargs)


def _open_ledger() -> Ledger:
    """Production ledger over the plugin's durable Hermes database (A-03)."""
    from plugins.plugin_storage import plugin_db

    return Ledger(plugin_db(PLUGIN_NAME))


# Indirection point: plugin.py wires host services here as milestones land.
_ledger_factory = _open_ledger
_handler_context: dict = {}


def _configured_secrets() -> tuple[str, ...]:
    values = []
    for name in CONFIGURED_SECRET_ENV_NAMES:
        value = _get_env(name)
        if value:
            values.append(str(value))
    return tuple(values)


def _make_handler(handler):
    def _handler(args, **kwargs):
        ledger = None
        try:
            ledger = _ledger_factory()
            result = handler(ledger, args, **_handler_context)
            return json.dumps(scrub_value(result, secret_values=_configured_secrets()))
        except Exception as exc:  # handlers must never raise into the host
            return json.dumps(
                {
                    "status": "error",
                    "schema_version": "1",
                    "error_code": "internal_error",
                    "error": scrub_text(
                        f"{type(exc).__name__}: {exc}",
                        secret_values=_configured_secrets(),
                    ),
                }
            )
        finally:
            if ledger is not None:
                try:
                    ledger.close()
                except Exception:
                    pass

    return _handler


def register(ctx) -> None:
    """Register tools and bundled skills with the host. Called by Hermes at load."""
    global _CTX
    _CTX = ctx
    set_runtime_secret_getter(_configured_secrets)
    search_adapter = build_search_adapter(_get_env)
    fetcher = build_fetcher(_get_env)
    # An invalid fetch-backend value warns through the first search envelope
    # too (the typed surface handlers can reach); search's warning leads.
    warnings = [
        w for w in (search_adapter.provider_warning, fetcher.provider_warning) if w
    ]
    if warnings:
        search_adapter.provider_warning = "; ".join(dict.fromkeys(warnings))
    _handler_context.update(
        {
            "adapter_registry": build_default_registry(),
            "search_adapter": search_adapter,
            "fetcher": fetcher,
            "llm_extractor": _HermesLlmExtractor(),
        }
    )
    for name, (schema, handler) in HANDLERS.items():
        ctx.register_tool(name=name, toolset=TOOLSET, schema=schema, handler=_make_handler(handler))
    # One obvious user entry point; tools/skill stay machinery.
    # Registration is silently skipped by Hermes on a name conflict, so
    # presence is proven by live acceptance, not assumed here.
    if hasattr(ctx, "register_command"):
        ctx.register_command(
            COMMAND_NAME,
            make_biz_handler(ctx),
            description=COMMAND_DESCRIPTION,
            args_hint=COMMAND_ARGS_HINT,
        )
    if SKILLS_DIR.is_dir():
        for child in sorted(SKILLS_DIR.iterdir()):
            skill_md = child / "SKILL.md"
            if child.is_dir() and skill_md.exists():
                ctx.register_skill(child.name, skill_md)
