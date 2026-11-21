"""Identity candidate discovery + deterministic user confirmation.

Pre-resolution candidate discovery is tightly scoped: the
search query is built by code only from the counterpart name exactly as given
at episode_open, plus the supplied link's company/profile slug when present.
No objective, offer, occasion, stakes or other framing ever enters the query.
Candidates are stored unmerged; platform domains never yield a resolvable
domain. Confirmation is a deterministic code event (counterpart_confirm) and
is the only path from a candidate to a resolved entity.
"""

from __future__ import annotations

from urllib.parse import urlparse

from .budget import budget_remaining
from .command import KEY_REJECTED_GUIDANCE, SETUP_GUIDANCE, SETUP_NEXT_STEP_IDENTITY
from .discovery import (
    SearchAdapterUnavailable,
    adapter_attempts,
    call_search_adapter,
    is_keyed_auth_failure,
    take_provider_warning,
)
from .envelope import envelope, error, validate_args
from .resolve import normalize_domain
from .security import runtime_secret_values, scrub_text

PLATFORM_DOMAINS = frozenset({
    "linkedin.com", "facebook.com", "instagram.com", "x.com",
    "twitter.com", "youtube.com", "crunchbase.com",
})

MAX_CANDIDATES = 5
_FORBIDDEN_ARGS = ("query", "name", "domain", "supplied_link")
_FORBIDDEN_MESSAGES = {
    key: f"{key} is not accepted; identity is built from the episode record only"
    for key in _FORBIDDEN_ARGS
}
_NO_SEARCH_MESSAGE = (
    "Web search is not set up for this plugin yet, so identity candidates "
    "cannot be looked up. The counterpart can still be identified from its "
    "website domain."
)


def extract_link_slug(supplied_link: str | None) -> str | None:
    """Slug from a supplied link's /company/<slug> or /in/<slug> path segment
    only; query/fragment are stripped by urlparse and never contribute."""
    if not supplied_link or not isinstance(supplied_link, str):
        return None
    parsed = urlparse(supplied_link.strip())
    segments = [s for s in parsed.path.split("/") if s]
    for index, segment in enumerate(segments[:-1]):
        if segment in ("company", "in"):
            slug = segments[index + 1].strip()
            return slug or None
    return None


def build_identity_query(name: str | None, supplied_link: str | None) -> str:
    """Leakage-safe identity query: the name as given (+ link slug) only."""
    parts = [(name or "").strip()]
    slug = extract_link_slug(supplied_link)
    if slug:
        parts.append(slug)
    return " ".join(p for p in parts if p).strip()


def is_platform_domain(domain: str | None) -> bool:
    host = normalize_domain(domain)
    if not host:
        return False
    return any(host == p or host.endswith("." + p) for p in PLATFORM_DOMAINS)


def _episode_id_arg(args: dict):
    if args.get("episode_id") is not None and not isinstance(args.get("episode_id"), str):
        return None, error("validation_error", "episode_id must be a string")
    episode_id = (args.get("episode_id") or "").strip()
    if not episode_id:
        return None, error("validation_error", "episode_id is required")
    return episode_id, None


def _candidate_key(candidate: dict) -> str:
    if candidate.get("domain"):
        return f"domain:{normalize_domain(candidate['domain'])}"
    evidence = candidate.get("evidence") or {}
    return f"url:{evidence.get('url') or candidate.get('label') or ''}"


def counterpart_candidates(ledger, args: dict, *, search_adapter=None, **_context) -> dict:
    invalid = validate_args(args, COUNTERPART_CANDIDATES_SCHEMA, forbidden_messages=_FORBIDDEN_MESSAGES)
    if invalid:
        return invalid
    episode_id, err = _episode_id_arg(args)
    if err:
        return err
    limit = args.get("limit", MAX_CANDIDATES)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 10:
        return error("validation_error", "limit must be an integer between 1 and 10")
    episode = ledger.get_episode(episode_id)
    if episode is None:
        return error("episode_not_found", f"no episode with id {episode_id}", absence_state="unknown")

    warning = take_provider_warning(search_adapter) if search_adapter is not None else None
    warn = {"provider_warning": warning} if warning else {}
    resolved = ledger.resolved_entity(episode_id)
    if resolved is not None:
        return envelope(
            "ok", episode_id=episode_id, entity=resolved, candidates=[],
            register_grade_proof=False,
            note="The counterpart is already resolved for this episode; "
            "no identity search was run and nothing was charged.",
            cost={"exa_search_calls": 0}, **warn,
        )
    remaining = budget_remaining(ledger, episode, "exa_search_calls")
    if remaining <= 0:
        return envelope(
            "budget_exhausted", episode_id=episode_id, candidates=[], partial=True,
            note="Search budget for this episode is exhausted; identity candidates "
            "were not looked up. This is a visibly partial state, and no paid fallback was used.",
            cost={"exa_search_calls": 0}, **warn,
        )
    if search_adapter is None:
        return error(
            "adapter_unavailable", _NO_SEARCH_MESSAGE, absence_state="inaccessible",
            setup_needed=True, user_guidance=SETUP_GUIDANCE,
            next_step=SETUP_NEXT_STEP_IDENTITY, **warn,
        )

    given = episode.get("counterpart_as_given") or {}
    query = build_identity_query(given.get("name"), given.get("supplied_link"))
    if not query:
        return error("validation_error", "episode has no counterpart name to search for")
    allowance = min(2, remaining)
    try:
        found = call_search_adapter(
            search_adapter, query, num_results=min(limit, MAX_CANDIDATES), max_attempts=allowance)
    except SearchAdapterUnavailable as exc:
        # No external call was made (e.g. no key): nothing to charge, and the
        # raw adapter message is never echoed to the user.
        attempts = adapter_attempts(exc, 0)
        fields = {}
        if attempts:
            ledger.charge_budget(episode_id, "exa_search", amount=attempts)
            fields["cost"] = {"exa_search_calls": attempts}
        return error(
            "adapter_unavailable", _NO_SEARCH_MESSAGE, absence_state="inaccessible",
            setup_needed=True, user_guidance=SETUP_GUIDANCE,
            next_step=SETUP_NEXT_STEP_IDENTITY, **fields, **warn,
        )
    except Exception as exc:
        attempts = max(1, adapter_attempts(exc, 1))
        ledger.charge_budget(episode_id, "exa_search", amount=attempts)
        if is_keyed_auth_failure(exc):
            return error(
                "adapter_error", "the saved search key was not accepted",
                absence_state="inaccessible", cost={"exa_search_calls": attempts},
                setup_needed=True, user_guidance=KEY_REJECTED_GUIDANCE,
                next_step=SETUP_NEXT_STEP_IDENTITY, **warn,
            )
        status_code = getattr(exc, "status_code", None)
        state = "inaccessible" if status_code in (401, 403, 429) else "unknown"
        return error(
            "adapter_error", scrub_text(f"{type(exc).__name__}: {exc}", secret_values=runtime_secret_values()),
            absence_state=state, cost={"exa_search_calls": attempts}, **warn,
        )
    attempts = adapter_attempts(found, 1)
    if attempts:
        ledger.charge_budget(episode_id, "exa_search", amount=attempts)

    existing = ledger.episode_candidates(episode_id)
    by_key = {_candidate_key(c): c for c in existing}
    group = existing[0]["ambiguity_group_id"] if existing else f"amb-{episode_id[:8]}"
    stored = []
    for item in found[:MAX_CANDIDATES]:
        data = item.as_dict() if hasattr(item, "as_dict") else dict(item)
        url = (data.get("url") or "").strip()
        if not url:
            continue
        host = normalize_domain(url)
        platform = is_platform_domain(host)
        domain = None if platform else host
        evidence = {"title": data.get("title"), "url": url, "publisher": data.get("publisher")}
        if platform:
            evidence["note"] = (
                "Platform result (e.g. a social/profile page); it never yields "
                "a resolvable counterpart domain."
            )
        candidate = {
            "label": (data.get("title") or "").strip() or domain or url,
            "domain": domain,
            "evidence": evidence,
        }
        key = _candidate_key(candidate)
        if key in by_key:
            stored.append(by_key[key])
            continue
        row = ledger.add_candidate(
            episode_id=episode_id, label=candidate["label"], ambiguity_group_id=group,
            domain=domain, jurisdiction=None, source="identity_search", evidence=evidence,
        )
        by_key[key] = row
        stored.append(row)

    if not stored:
        existing_absences = ledger.episode_absences(episode_id)
        if not any(
            a["field_key"] == "identity" and a["absence_state"] == "unknown" for a in existing_absences
        ):
            ledger.add_absence(
                episode_id=episode_id, field_key="identity", absence_state="unknown",
                ring="organisation", queries_used=[query],
            )
        return envelope(
            "ok", episode_id=episode_id, query_used=query, candidates=[],
            absence_state="unknown",
            note="Identity search returned no candidates (unknown â€” not evidence "
            "the counterpart does not exist).",
            cost={"exa_search_calls": attempts}, **warn,
        )
    return envelope(
        "ok", episode_id=episode_id, query_used=query, candidates=stored,
        absence_state=None,
        note="Candidates only, kept separate and unmerged â€” none resolves the "
        "counterpart until the user picks one and counterpart_confirm is called.",
        cost={"exa_search_calls": attempts}, **warn,
    )


def counterpart_confirm(ledger, args: dict, **_context) -> dict:
    invalid = validate_args(args, COUNTERPART_CONFIRM_SCHEMA, forbidden_messages=_FORBIDDEN_MESSAGES)
    if invalid:
        return invalid
    episode_id, err = _episode_id_arg(args)
    if err:
        return err
    candidate_id = (args.get("candidate_id") or "").strip()
    if not candidate_id:
        return error("validation_error", "candidate_id is required")
    episode = ledger.get_episode(episode_id)
    if episode is None:
        return error("episode_not_found", f"no episode with id {episode_id}", absence_state="unknown")
    candidate = ledger.get_candidate(candidate_id)
    if candidate is None or candidate.get("episode_id") != episode_id:
        return error(
            "candidate_not_found",
            "That identity candidate was not found for this episode, so nothing was confirmed.",
            absence_state="unknown",
        )
    domain = normalize_domain(candidate.get("domain"))
    if not domain:
        return error(
            "candidate_has_no_domain",
            "That candidate has no website domain of its own (for example it is a "
            "profile or social page), so it cannot identify the counterpart. "
            "Pick a candidate with the counterpart's own website domain.",
            absence_state="unknown",
        )
    matches = ledger.find_entities_by_domain(domain)
    if len(matches) > 1:
        return error(
            "ambiguous_domain",
            "More than one known entity carries that website domain, so confirming "
            "this candidate would not identify a single counterpart. Nothing was resolved.",
            absence_state="conflicting",
        )
    target = matches[0] if matches else None
    resolved = ledger.resolved_entity(episode_id)
    if resolved is not None:
        if target is not None and resolved["id"] == target["id"]:
            return envelope(
                "ok", episode_id=episode_id, entity=resolved, candidate=candidate,
                register_grade_proof=False,
                note="This candidate is already the resolved counterpart for the "
                "episode; nothing changed. Register-grade proof was not obtained.",
                cost={"local_read": 1},
            )
        return error(
            "already_resolved",
            "This episode is already resolved to a different counterpart, so a "
            "different candidate cannot be confirmed. Nothing was changed.",
            absence_state="conflicting",
        )
    entity = target
    if entity is None:
        # The entity label is the user's own name for the counterpart, never
        # the raw search-result title (a slogan title breaks discovery and
        # the fetch subject gates); the title stays on the candidate row.
        given_name = ((episode.get("counterpart_as_given") or {}).get("name") or "").strip()
        entity = ledger.add_entity(
            canonical_label=given_name or domain,
            jurisdiction=candidate.get("jurisdiction"),
            domain=domain,
            provenance="user_confirmed_candidate",
        )
    ledger.link_episode_entity(
        episode_id, entity["id"], "resolved",
        evidence={
            "basis": "user_confirmed_candidate",
            "candidate_id": candidate["id"],
            "candidate_url": (candidate.get("evidence") or {}).get("url"),
        },
    )
    ledger.remove_episode_entity_links_except(episode_id, entity["id"])
    return envelope(
        "ok", episode_id=episode_id, entity=entity, candidate=candidate,
        register_grade_proof=False,
        note="Resolved from the candidate the user confirmed; register-grade "
        "proof was not obtained.",
        cost={"local_write": 1},
    )


COUNTERPART_CANDIDATES_SCHEMA = {
    "name": "counterpart_candidates",
    "description": (
        "Look up identity candidates for the episode's unresolved counterpart. The search "
        "query is built by code only from the counterpart name as given (plus the supplied "
        "link's company/profile slug); do not supply query, name, domain, or link text. "
        "Results are unmerged candidates kept separate â€” present them plainly (name, website "
        "domain, source) and only call counterpart_confirm after the user picks one. Platform "
        "results (e.g. LinkedIn) carry no resolvable domain. Each call charges the episode's "
        "search budget; when it is exhausted this returns budget_exhausted instead of searching."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "episode_id": {"type": "string", "description": "Episode id from episode_open"},
            "limit": {"type": "integer", "description": "Maximum candidates (1-10, default 5; at most 5 are stored)"},
        },
        "required": ["episode_id"],
    },
}

COUNTERPART_CONFIRM_SCHEMA = {
    "name": "counterpart_confirm",
    "description": (
        "Confirm one identity candidate the user has picked as the episode's counterpart. "
        "This is the only path from a candidate to a resolved entity; call it only after the "
        "user picks a candidate. The candidate must belong to the episode and carry the "
        "counterpart's own website domain. Creates or reuses the entity with provenance "
        "user_confirmed_candidate; register-grade proof is not obtained."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "episode_id": {"type": "string", "description": "Episode id from episode_open"},
            "candidate_id": {"type": "string", "description": "Candidate id from counterpart_candidates"},
        },
        "required": ["episode_id", "candidate_id"],
    },
}
