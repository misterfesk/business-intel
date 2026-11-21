"""Model-facing tool handlers (thin, bounded; technical plan §5).

Handlers are host-independent: each takes a Ledger plus the model's args dict
and returns a plain dict envelope. plugin.py adapts them to Hermes
(register_tool handler -> JSON string). Every envelope carries status and
schema_version; factual results carry provenance through the ledger, and
absences are typed (P16), never silent emptiness.
"""

from __future__ import annotations

import json
import math

from .budget import budget_remaining, budget_summary  # noqa: F401  (re-exported for handlers)
from .constants import DEFAULT_BUDGET
from .envelope import SKILL_LOAD_HINT
from .envelope import envelope as _envelope
from .envelope import error as _error
from .envelope import optional_str as _optional_str
from .envelope import validate_args as _validate_args
from .gating import compute_gating  # noqa: F401  (re-exported; gating is code, not skill text)
from .security import runtime_secret_values, scrub_text

_MAX_LENS_DEPTH = 4
_MAX_LENS_ITEMS = 20
_MAX_LENS_BYTES = 4096


def _validate_and_scrub_lens(value, secrets: tuple[str, ...], *, depth: int = 0):
    if depth > _MAX_LENS_DEPTH:
        return None, "lens nesting exceeds maximum depth"
    if value is None or isinstance(value, bool):
        return value, None
    if isinstance(value, int):
        return value, None
    if isinstance(value, float):
        if not math.isfinite(value):
            return None, "lens values must be finite numbers"
        return value, None
    if isinstance(value, str):
        if len(value) > 1000:
            return None, "lens string value exceeds 1000 characters"
        return scrub_text(value, secret_values=secrets), None
    if isinstance(value, list):
        if len(value) > _MAX_LENS_ITEMS:
            return None, f"lens list exceeds {_MAX_LENS_ITEMS} items"
        cleaned_list = []
        for item in value:
            cleaned, err = _validate_and_scrub_lens(item, secrets, depth=depth + 1)
            if err:
                return None, err
            cleaned_list.append(cleaned)
        return cleaned_list, None
    if isinstance(value, dict):
        if len(value) > _MAX_LENS_ITEMS:
            return None, f"lens object exceeds {_MAX_LENS_ITEMS} keys"
        cleaned_dict = {}
        for k, v in value.items():
            if not isinstance(k, str) or not k.strip() or len(k) > 64:
                return None, "lens keys must be non-empty strings up to 64 characters"
            cleaned, err = _validate_and_scrub_lens(v, secrets, depth=depth + 1)
            if err:
                return None, err
            cleaned_dict[scrub_text(k, secret_values=secrets)] = cleaned
        return cleaned_dict, None
    return None, f"lens contains unsupported value type {type(value).__name__}"

# -- episode_open / episode_get (M1) ------------------------------------------


def episode_open(ledger, args: dict, **_context) -> dict:
    invalid = _validate_args(args, EPISODE_OPEN_SCHEMA)
    if invalid:
        return invalid
    secrets = runtime_secret_values()
    raw_name = args.get("counterpart_name")
    name = scrub_text((raw_name or "").strip(), secret_values=secrets)
    if not name:
        return _error("validation_error", "counterpart_name is required and must not be empty")
    budget_request = args.get("budget") or {}
    extra_budget = sorted(str(k) for k in budget_request if k not in DEFAULT_BUDGET)
    if extra_budget:
        return _error("validation_error", f"unexpected budget key(s): {', '.join(extra_budget)}")
    budget = {}
    clamped = []
    for key, default in DEFAULT_BUDGET.items():
        requested = budget_request.get(key)
        if requested is None:
            budget[key] = default
        elif isinstance(requested, bool) or not isinstance(requested, int) or requested < 0:
            return _error("validation_error", f"budget.{key} must be a non-negative integer")
        else:
            budget[key] = min(requested, default)
            if requested > default:
                clamped.append(key)

    def _scrub_opt(key: str) -> str | None:
        val = _optional_str(args, key)
        return scrub_text(val, secret_values=secrets) if val else None

    lens = args.get("lens")
    if lens is not None:
        lens, lens_err = _validate_and_scrub_lens(lens, secrets)
        if lens_err:
            return _error("validation_error", lens_err)
        try:
            encoded = json.dumps(lens, allow_nan=False)
        except (TypeError, ValueError):
            return _error("validation_error", "lens must be JSON-serializable")
        if len(encoded.encode("utf-8")) > _MAX_LENS_BYTES:
            return _error("validation_error", f"lens exceeds {_MAX_LENS_BYTES} bytes")

    offer_text = _scrub_opt("user_offer")
    counterpart = {
        "name": name,
        "domain": _scrub_opt("domain"),
        "supplied_link": _scrub_opt("supplied_link"),
        "jurisdiction_hint": _scrub_opt("jurisdiction_hint"),
        "register_number": _scrub_opt("register_number"),
        "lei": _scrub_opt("lei"),
    }
    episode = ledger.create_episode(
        counterpart_as_given=counterpart,
        occasion=_scrub_opt("occasion"),
        objective=_scrub_opt("objective"),
        stakes=_scrub_opt("stakes"),
        lens=lens,
        user_offer_text=offer_text,
        budget=budget,
    )
    return _envelope(
        "ok",
        episode_id=episode["id"],
        episode=episode,
        gating=compute_gating(episode),
        budget=budget_summary(ledger, episode),
        budget_clamped=clamped,
        cost={"local_write": 1},
        next_step=SKILL_LOAD_HINT,
    )


def episode_get(ledger, args: dict, **_context) -> dict:
    invalid = _validate_args(args, EPISODE_GET_SCHEMA)
    if invalid:
        return invalid
    episode_id = (args.get("episode_id") or "").strip()
    if not episode_id:
        return _error("validation_error", "episode_id is required")
    episode = ledger.get_episode(episode_id)
    if episode is None:
        return _error(
            "episode_not_found",
            f"no episode with id {episode_id}",
            absence_state="unknown",
        )
    entities = ledger.episode_entities(episode_id)
    # Consumer rule for brief assembly (M4): a resolved entity supersedes any
    # candidate rows / identity absences recorded by earlier resolve calls;
    # they are history, not current ambiguity.
    if any(e["resolution_state"] == "resolved" for e in entities):
        resolution_state = "resolved"
    elif ledger.episode_candidates(episode_id):
        resolution_state = "ambiguous"
    else:
        resolution_state = "unresolved"
    absences = ledger.episode_absences(episode_id)
    facts = ledger.episode_facts(episode_id)
    unknowns = list(absences)
    if not any(e["resolution_state"] == "resolved" for e in entities):
        unknowns.append(
            {
                "field_key": "identity",
                "absence_state": "unknown",
                "reason": "counterpart identity has not been resolved yet",
            }
        )
    return _envelope(
        "ok",
        episode_id=episode_id,
        episode=episode,
        gating=compute_gating(episode),
        budget=budget_summary(ledger, episode),
        entities=entities,
        resolution_state=resolution_state,
        candidates=ledger.episode_candidates(episode_id),
        routing_log=ledger.routing_log(episode_id),
        corrections=ledger.episode_corrections(episode_id),
        outcomes=ledger.episode_outcomes(episode_id),
        unfiled_outcomes=ledger.unfiled_outcomes(),
        sources=ledger.episode_sources(episode_id),
        absences=absences,
        unknowns=unknowns,
        counts={"facts": len(facts), "sources": len(ledger.episode_sources(episode_id))},
        cost={"local_read": 1},
    )


EPISODE_OPEN_SCHEMA = {
    "name": "episode_open",
    "description": (
        "Open a client-homework episode: persist the framing (occasion, objective, stakes, "
        "the user's own offer, and the counterpart exactly as given) and return the episode_id "
        "plus gating state. Call this first. Objective-linked conversation angles unlock once "
        "objective is known; commercial relevance bridges stay locked until both an objective "
        "and the user's offer are supplied; never invent defaults for them. "
        + SKILL_LOAD_HINT
        + "."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "counterpart_name": {"type": "string", "description": "Counterpart name exactly as given by the user"},
            "occasion": {"type": "string", "description": "The occasion being prepared for"},
            "objective": {"type": "string", "description": "What the user wants from the interaction"},
            "stakes": {"type": "string", "description": "What is at stake, as stated by the user"},
            "user_offer": {
                "type": "string",
                "description": "An actual offer the user describes in their own words. Omit the field if "
                "missing or declined, including a statement such as 'I am not proposing any work'.",
            },
            "domain": {
                "type": "string",
                "description": "Website hostname the user provided for the counterpart (e.g. example.com). "
                "Capture it separately from the name, including when given in parentheses.",
            },
            "supplied_link": {"type": "string", "description": "A user-supplied link about the counterpart"},
            "jurisdiction_hint": {"type": "string", "description": "Country/jurisdiction hint if the user gave one"},
            "register_number": {"type": "string", "description": "Company/register number if known"},
            "lei": {"type": "string", "description": "Legal Entity Identifier if known"},
            "lens": {"type": "object", "description": "Lens dials as data (objective/stage/counterpart/evidence_time)"},
            "budget": {
                "type": "object",
                "description": "Optional per-episode call budgets; values above the code caps are clamped",
                "properties": {
                    "exa_search_calls": {"type": "integer"},
                    "fetch_calls": {"type": "integer"},
                    "llm_extraction_calls": {"type": "integer"},
                },
            },
        },
        "required": ["counterpart_name"],
    },
}

EPISODE_GET_SCHEMA = {
    "name": "episode_get",
    "description": (
        "Read an episode's state: framing, gating, budget remaining, resolved/candidate "
        "entities, routing log, sources, facts count, and typed unknowns/absences. "
        "Use this to check what is still unknown before gathering or briefing."
    ),
    "parameters": {
        "type": "object",
        "properties": {"episode_id": {"type": "string", "description": "Episode id from episode_open"}},
        "required": ["episode_id"],
    },
}

from .brief import BRIEF_ASSEMBLE_SCHEMA, brief_assemble  # noqa: E402
from .discovery import SOURCES_DISCOVER_SCHEMA, sources_discover  # noqa: E402
from .feedback import CORRECTION_RECORD_SCHEMA, OUTCOME_RECORD_SCHEMA, correction_record, outcome_record  # noqa: E402
from .fetch_extract import SOURCE_FETCH_SCHEMA, source_fetch  # noqa: E402
from .identity import (  # noqa: E402
    COUNTERPART_CANDIDATES_SCHEMA,
    COUNTERPART_CONFIRM_SCHEMA,
    counterpart_candidates,
    counterpart_confirm,
)
from .resolve import COUNTERPART_RESOLVE_SCHEMA, counterpart_resolve  # noqa: E402

# name -> (schema, handler). plugin.py registers exactly these.
HANDLERS = {
    "episode_open": (EPISODE_OPEN_SCHEMA, episode_open),
    "episode_get": (EPISODE_GET_SCHEMA, episode_get),
    "counterpart_resolve": (COUNTERPART_RESOLVE_SCHEMA, counterpart_resolve),
    "counterpart_candidates": (COUNTERPART_CANDIDATES_SCHEMA, counterpart_candidates),
    "counterpart_confirm": (COUNTERPART_CONFIRM_SCHEMA, counterpart_confirm),
    "sources_discover": (SOURCES_DISCOVER_SCHEMA, sources_discover),
    "source_fetch": (SOURCE_FETCH_SCHEMA, source_fetch),
    "brief_assemble": (BRIEF_ASSEMBLE_SCHEMA, brief_assemble),
    "correction_record": (CORRECTION_RECORD_SCHEMA, correction_record),
    "outcome_record": (OUTCOME_RECORD_SCHEMA, outcome_record),
}
TOOLSET = "business-intel"
