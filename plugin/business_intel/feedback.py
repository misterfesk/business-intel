"""Correction + outcome recording (M6 fast follow, plan §5, F-09.2/.3).

corrections rows are the only supersession record: recording a correction
never edits the original fact, it displaces it for all future briefs.
Outcomes attach to one episode only; an outcome that cannot be matched to an
episode is held `unfiled`, never guessed into a history.
"""

from __future__ import annotations

from .envelope import envelope, error, validate_args
from .security import runtime_secret_values, scrub_text


def correction_record(ledger, args: dict, **_context) -> dict:
    invalid = validate_args(args, CORRECTION_RECORD_SCHEMA)
    if invalid:
        return invalid
    episode_id = (args.get("episode_id") or "").strip()
    fact_id = (args.get("fact_id") or "").strip()
    corrected_value = (args.get("corrected_value") or "").strip()
    if not episode_id or not fact_id:
        return error("validation_error", "episode_id and fact_id are required")
    if not corrected_value:
        return error("validation_error", "corrected_value is required and must not be empty")
    if ledger.get_episode(episode_id) is None:
        return error("episode_not_found", f"no episode with id {episode_id}", absence_state="unknown")
    fact = ledger.get_fact(fact_id)
    if fact is None or fact["episode_id"] != episode_id:
        return error(
            "fact_not_found", "no such fact for this episode; corrections never cross episodes",
            absence_state="unknown",
        )
    note = (args.get("note") or "").strip() or None
    secrets = runtime_secret_values()
    correction = ledger.add_correction(
        fact_id=fact_id, corrected_value=scrub_text(corrected_value, secret_values=secrets),
        user_note=scrub_text(note, secret_values=secrets) if note else None, origin="user",
    )
    return envelope(
        "ok",
        episode_id=episode_id,
        correction=correction,
        displaced_fact_id=fact_id,
        note=(
            "The original fact is kept in history and is displaced for all future briefs; "
            "the corrected value renders as a user-correction claim linked to the original fact."
        ),
        cost={"local_write": 1},
    )


def outcome_record(ledger, args: dict, **_context) -> dict:
    invalid = validate_args(args, OUTCOME_RECORD_SCHEMA)
    if invalid:
        return invalid
    episode_id = (args.get("episode_id") or "").strip()
    outcome_id = (args.get("outcome_id") or "").strip()
    text = next(
        (v.strip() for v in (args.get("text"), args.get("outcome_text")) if isinstance(v, str) and v.strip()),
        "",
    )

    if outcome_id:
        if text:
            return error(
                "validation_error",
                "text is not accepted together with outcome_id (filing keeps the held text); "
                "record a new outcome without outcome_id if the text has changed",
            )
        # Filing path (F-09.3): a state update on the held row, not a new row.
        existing = ledger.get_outcome(outcome_id)
        if existing is None:
            return error("outcome_not_found", f"no outcome with id {outcome_id}", absence_state="unknown")
        if existing["state"] == "filed":
            if episode_id and episode_id != existing["episode_id"]:
                return error(
                    "outcome_already_filed",
                    "this outcome is already filed to a different episode; it was not moved or duplicated",
                    absence_state="conflicting",
                )
            return envelope(
                "ok", outcome=existing, state="filed",
                note="This outcome is already filed; it was not duplicated.",
                cost={"local_read": 1},
            )
        if not episode_id:
            return error(
                "validation_error",
                "episode_id is required to file an unfiled outcome; it stays unfiled until then",
            )
        filed = ledger.file_outcome(outcome_id, episode_id)
        if filed is None:
            return error(
                "episode_not_found", f"no episode with id {episode_id}; the outcome stays unfiled",
                absence_state="unknown",
            )
        return envelope("ok", outcome=filed, state="filed", cost={"local_write": 1})

    if not text:
        return error("validation_error", "text (the outcome, in the user's words) is required")
    if episode_id:
        if ledger.get_episode(episode_id) is None:
            return error(
                "episode_not_found",
                f"no episode with id {episode_id}; the outcome was NOT filed against a guessed episode",
                absence_state="unknown",
            )
        outcome = ledger.add_outcome(
            text=scrub_text(text, secret_values=runtime_secret_values()), episode_id=episode_id
        )
        return envelope("ok", outcome=outcome, state="filed", cost={"local_write": 1})
    outcome = ledger.add_outcome(
        text=scrub_text(text, secret_values=runtime_secret_values()), episode_id=None
    )
    return envelope(
        "ok",
        outcome=outcome,
        state="unfiled",
        note=(
            "No episode was identified, so this outcome is held unfiled. It is not attached to "
            "any history; file it later with episode_id + outcome_id once the episode is known."
        ),
        cost={"local_write": 1},
    )


CORRECTION_RECORD_SCHEMA = {
    "name": "correction_record",
    "description": (
        "Record a user correction to a sourced fact: the original fact is kept in history and "
        "displaced for all future briefs (corrections are the only supersession record). "
        "Give the episode_id, the fact_id from a brief claim, the corrected value in the user's "
        "terms, and an optional note. Corrections never cross episodes."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "episode_id": {"type": "string", "description": "Episode id from episode_open"},
            "fact_id": {"type": "string", "description": "Fact id from a brief claim's [fact:...] link"},
            "corrected_value": {"type": "string", "description": "The corrected value, as stated by the user"},
            "note": {"type": "string", "description": "Optional user note about the correction"},
        },
        "required": ["episode_id", "fact_id", "corrected_value"],
    },
}

OUTCOME_RECORD_SCHEMA = {
    "name": "outcome_record",
    "description": (
        "Record what actually happened after the occasion. With a known episode_id the outcome "
        "is filed to that episode only. Without one it is held `unfiled` — never guessed into a "
        "history — and can be filed later by passing episode_id plus the returned outcome_id."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "episode_id": {"type": "string", "description": "Episode id, if known"},
            "outcome_id": {"type": "string", "description": "Id of a held unfiled outcome to file now"},
            "text": {"type": "string", "description": "The outcome, in the user's words"},
            "outcome_text": {"type": "string", "description": "Alias for text"},
        },
        "required": [],
    },
}
