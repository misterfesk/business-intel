"""Counterpart resolution + jurisdiction routing (M2).

Hard rule: no silent identity merges. Resolution happens only on an exact
identifier/domain match that no other supplied identifier contradicts;
anything else is an ambiguity set kept separate, or an unresolved typed
absence. A supplied link is a routing signal only â€” its host is never treated
as the counterpart's own domain. Register-grade proof follows the entity's
persisted provenance, never the mere fact of a later identifier match.
Jurisdiction is routed from evidence, cheapest signal first, and initial
resolution attempts write routing-log rows so real failures are visible.
Re-entry with an established resolution is read-only: retain it or refuse
unreconciled identifiers without changing its evidence or routing history.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

from .adapters import AdapterRegistry, RegisterCandidate, build_default_registry
from .envelope import envelope, error, optional_str, validate_args
from .security import runtime_secret_values, scrub_text

# Weak signal only: a ccTLD hints, it never proves.
CCTLD_JURISDICTION = {
    "uk": "GB", "co.uk": "GB", "de": "DE", "fr": "FR", "ca": "CA", "au": "AU",
    "nz": "NZ", "ie": "IE", "nl": "NL", "ch": "CH", "jp": "JP", "in": "IN",
    "us": "US", "es": "ES", "it": "IT", "se": "SE", "no": "NO", "dk": "DK",
    "fi": "FI", "be": "BE", "at": "AT", "pl": "PL", "br": "BR", "mx": "MX",
    "za": "ZA", "sg": "SG", "hk": "HK",
}

_JURISDICTION_ALIASES = {
    "UK": "GB", "UNITED KINGDOM": "GB", "GREAT BRITAIN": "GB", "ENGLAND": "GB",
    "USA": "US", "UNITED STATES": "US", "UNITED STATES OF AMERICA": "US",
}

# Only recognized jurisdiction codes route adapters. Free text that is not a
# known code/alias (e.g. a city name) is recorded as a signal but routes
# nothing and is reported as jurisdiction unknown.
KNOWN_JURISDICTIONS = frozenset(CCTLD_JURISDICTION.values()) | frozenset(_JURISDICTION_ALIASES.values())


def normalize_domain(value: str | None) -> str | None:
    if not value or not isinstance(value, str):
        return None
    text = value.strip().lower()
    if not text:
        return None
    try:
        parsed = urlparse(text if "://" in text else f"//{text}")
        host = (parsed.hostname or text.split("/")[0]).strip().lower()
    except ValueError:
        return None
    if host.startswith("www."):
        host = host[4:]
    return host or None


def normalize_identifier(value: str | None) -> str | None:
    if not value:
        return None
    text = re.sub(r"\s+", "", value.strip()).upper()
    return text or None


def normalize_jurisdiction(value: str | None) -> str | None:
    if not value:
        return None
    text = value.strip()
    if not text:
        return None
    return _JURISDICTION_ALIASES.get(text.upper(), text.upper())


def _cctld_signal(domain: str | None) -> tuple[str | None, str | None]:
    """(jurisdiction, matched suffix) from a domain's ccTLD, weak signal only.

    Any two-letter TLD is a ccTLD routing hint (GB special-cased from .uk);
    generic TLDs (.com/.org/.io) carry no jurisdiction signal.
    """
    if not domain:
        return None, None
    if domain.endswith(".co.uk"):
        return "GB", "co.uk"
    tld = domain.rsplit(".", 1)[-1] if "." in domain else ""
    if len(tld) == 2 and tld.isalpha():
        return ("GB" if tld == "uk" else tld.upper()), tld
    return None, None


def _assess(candidate: dict, *, domain, register_number, lei) -> str:
    """exact / contradicted / none against the supplied identifiers.

    Exact requires matching at least one supplied identifier and contradicting
    none the candidate carries. A contradiction is evidence, not noise: it
    must surface as ambiguity, never be silently outvoted by one match.
    """
    matched = False
    contradicted = False
    pairs = (
        (register_number, normalize_identifier(candidate.get("register_number"))),
        (lei, normalize_identifier(candidate.get("lei"))),
        (domain, normalize_domain(candidate.get("domain"))),
    )
    for supplied, carried in pairs:
        if supplied and carried:
            if supplied == carried:
                matched = True
            else:
                contradicted = True
    if contradicted:
        return "contradicted"
    return "exact" if matched else "none"


def _candidate_key(candidate: dict) -> tuple:
    return (
        candidate.get("entity_id"),
        normalize_identifier(candidate.get("register_number")),
        normalize_identifier(candidate.get("lei")),
        normalize_domain(candidate.get("domain")),
        (candidate.get("label") or "").strip().lower(),
    )


def counterpart_resolve(
    ledger, args: dict, *, adapter_registry: AdapterRegistry | None = None, **_context
) -> dict:
    invalid = validate_args(args, COUNTERPART_RESOLVE_SCHEMA)
    if invalid:
        return invalid
    episode_id = (args.get("episode_id") or "").strip()
    if not episode_id:
        return error("validation_error", "episode_id is required")
    episode = ledger.get_episode(episode_id)
    if episode is None:
        return error("episode_not_found", f"no episode with id {episode_id}", absence_state="unknown")

    given = episode.get("counterpart_as_given") or {}
    name = optional_str(args, "name") or optional_str(given, "name") or ""
    # The identifier domain comes only from an explicit domain. A supplied
    # link contributes a routing signal; its host (e.g. a profile/platform
    # host) is not the counterpart's domain and must never identify it.
    domain = normalize_domain(optional_str(args, "domain") or optional_str(given, "domain"))
    supplied_link = optional_str(args, "supplied_link") or optional_str(given, "supplied_link")
    register_number = normalize_identifier(
        optional_str(args, "register_number") or optional_str(given, "register_number")
    )
    lei = normalize_identifier(optional_str(args, "lei") or optional_str(given, "lei"))

    # Established episode identity is stable. Inspect all links rather than
    # choosing the first resolved row, and never use re-entry to enrich,
    # replace, or downgrade a prior confirmation. Identifier comparison is
    # conservative: an identifier missing on the entity cannot be verified
    # here, even when another supplied identifier matches.
    resolved = [e for e in ledger.episode_entities(episode_id) if e["resolution_state"] == "resolved"]
    if len(resolved) > 1:
        return error(
            "conflicting_resolution",
            "This episode has more than one resolved counterpart. Identity cannot be "
            "selected or reconciled here; use a separate episode. Nothing was changed.",
            episode_id=episode_id, absence_state="conflicting", cost={"local_read": 1},
        )
    if resolved:
        entity = resolved[0]
        identifiers = (
            (domain, normalize_domain(entity.get("domain"))),
            (register_number, normalize_identifier(entity.get("register_number"))),
            (lei, normalize_identifier(entity.get("lei"))),
        )
        if any(supplied and supplied != carried for supplied, carried in identifiers):
            return error(
                "already_resolved",
                "This episode already has a resolved counterpart. The supplied identifiers "
                "cannot be reconciled with its stored identity here; this call cannot enrich "
                "or replace it. Use a separate episode. Nothing was changed.",
                episode_id=episode_id, absence_state="conflicting", cost={"local_read": 1},
            )
        return envelope(
            "ok", episode_id=episode_id, resolution_state="resolved", entity=entity,
            register_grade_proof=entity.get("provenance") == "register_adapter", candidates=[],
            note="The established counterpart and its evidence were retained; "
            "no identity search or jurisdiction routing was run.",
            cost={"local_read": 1},
        )

    registry = adapter_registry if adapter_registry is not None else build_default_registry()
    hint = normalize_jurisdiction(
        optional_str(args, "jurisdiction_hint") or optional_str(given, "jurisdiction_hint")
    )

    # Signals, cheapest first ( routing order).
    signals: list[dict] = []
    routed_hint = None
    if hint:
        # Recognized: a known code/alias result, or any ISO-style 2-letter
        # code. Longer free text (city, unrecognized country name) is a
        # recorded signal that routes nothing.
        recognized = hint in KNOWN_JURISDICTIONS or (len(hint) == 2 and hint.isalpha())
        signals.append(
            {"type": "user_hint", "value": hint, "strength": "strong", "recognized_jurisdiction": recognized}
        )
        if recognized:
            routed_hint = hint
    link_jurisdiction, link_suffix = _cctld_signal(normalize_domain(supplied_link) if supplied_link else None)
    if link_jurisdiction:
        signals.append(
            {"type": "supplied_link_cctld", "value": link_jurisdiction, "via": link_suffix, "strength": "weak"}
        )
    domain_jurisdiction, domain_suffix = _cctld_signal(domain)
    if domain_jurisdiction and domain_jurisdiction != link_jurisdiction:
        signals.append(
            {"type": "domain_cctld", "value": domain_jurisdiction, "via": domain_suffix, "strength": "weak"}
        )
    routed = routed_hint or link_jurisdiction or domain_jurisdiction
    routing_basis = "user_hint" if routed_hint else ("weak_cctld" if routed else "none")

    adapter_errors: list[dict] = []

    def _finish(result: str, adapter_id: str | None, *, adapter_calls: int = 0, **fields) -> dict:
        log = ledger.add_routing_log(
            episode_id=episode_id, signals=signals, routed_jurisdiction=routed,
            adapter_id=adapter_id, result=result,
        )
        cost = {"adapter_calls": adapter_calls} if adapter_calls else {"local_read": 1}
        extra = {"adapter_errors": adapter_errors} if adapter_errors else {}
        return envelope(
            "ok", episode_id=episode_id, routed_jurisdiction=routed, routing_basis=routing_basis,
            signals=signals, adapter_used=adapter_id, routing_log=log, cost=cost, **extra, **fields,
        )

    def _dedupe_candidates(new_candidates: list[dict]) -> list[dict]:
        existing = ledger.episode_candidates(episode_id)
        by_key = {_candidate_key(c): c for c in existing}
        group = existing[0]["ambiguity_group_id"] if existing else f"amb-{episode_id[:8]}"
        stored = []
        for candidate in new_candidates:
            key = _candidate_key(candidate)
            if key in by_key:
                stored.append(by_key[key])
                continue
            row = ledger.add_candidate(
                episode_id=episode_id, label=candidate.get("label") or name,
                ambiguity_group_id=group, entity_id=candidate.get("entity_id"),
                domain=normalize_domain(candidate.get("domain")),
                jurisdiction=candidate.get("jurisdiction") or routed,
                register_number=normalize_identifier(candidate.get("register_number")),
                lei=normalize_identifier(candidate.get("lei")),
                source=candidate.get("source"), evidence=candidate.get("evidence"),
            )
            by_key[key] = row
            stored.append(row)
        return stored

    def _ambiguous(
        pool: list[dict], result: str, adapter_id: str | None, *,
        adapter_calls: int = 0, absence_state: str = "conflicting",
    ) -> dict:
        candidates = _dedupe_candidates(pool)
        for candidate in candidates:
            if candidate.get("entity_id"):
                ledger.link_episode_entity(
                    episode_id, candidate["entity_id"], "ambiguous",
                    evidence={"group": candidates[0]["ambiguity_group_id"]},
                )
        existing = ledger.episode_absences(episode_id)
        if not any(a["field_key"] == "identity" and a["absence_state"] == absence_state for a in existing):
            ledger.add_absence(
                episode_id=episode_id, field_key="identity", absence_state=absence_state,
                ring="organisation",
                queries_used=["supplied identifiers point at multiple distinct entities"]
                if absence_state == "conflicting"
                else ["candidates exist but no exact identifier distinguishes them"],
            )
        return _finish(
            result, adapter_id, adapter_calls=adapter_calls, resolution_state="ambiguous",
            entity=None, register_grade_proof=False, candidates=candidates,
            next_step="Ask the user which entity is meant; the candidates are kept separate and were not merged.",
        )

    # 1. Exact identifier/domain match against known entities. Never a name.
    matched: dict[str, dict] = {}
    if register_number:
        for entity in ledger.find_entities_by_register_number(register_number):
            matched[entity["id"]] = entity
    if lei:
        for entity in ledger.find_entities_by_lei(lei):
            matched[entity["id"]] = entity
    if domain:
        for entity in ledger.find_entities_by_domain(domain):
            matched[entity["id"]] = entity

    clean = [
        e for e in matched.values()
        if _assess(e, domain=domain, register_number=register_number, lei=lei) != "contradicted"
    ]
    if len(matched) == 1 and len(clean) == 1:
        entity = clean[0]
        # Proof grade follows persisted provenance; a user-supplied creation
        # stays non-register-grade across every later episode.
        register_grade = entity.get("provenance") == "register_adapter"
        ledger.link_episode_entity(
            episode_id, entity["id"], "resolved",
            evidence={"basis": "exact_identifier_or_domain", "register_grade": register_grade},
        )
        ledger.remove_episode_entity_links_except(episode_id, entity["id"])
        return _finish(
            "resolved_exact_identifier", None, resolution_state="resolved", entity=entity,
            register_grade_proof=register_grade, candidates=[],
        )
    if matched:
        pool = [
            {
                "label": e["canonical_label"], "domain": e.get("domain"),
                "jurisdiction": e.get("jurisdiction"), "register_number": e.get("register_number"),
                "lei": e.get("lei"), "source": "ledger", "entity_id": e["id"],
                "evidence": {"basis": "conflicting_exact_identifiers"},
            }
            for e in matched.values()
        ]
        return _ambiguous(pool, "ambiguous_conflicting_identifiers", None)

    # 2. Candidate pool: same-name known entities + routed register adapter.
    pool: list[dict] = []
    if name:
        for entity in ledger.find_entities_by_label(name):
            pool.append(
                {
                    "label": entity["canonical_label"], "domain": entity.get("domain"),
                    "jurisdiction": entity.get("jurisdiction"),
                    "register_number": entity.get("register_number"), "lei": entity.get("lei"),
                    "source": "ledger", "entity_id": entity["id"], "_adapter_id": None,
                    "evidence": {"basis": "name_match_only"},
                }
            )
    adapters = registry.adapters_for(routed)
    adapter_id = None
    adapter_calls = 0
    if adapters:
        query = {
            "name": name, "domain": domain, "register_number": register_number,
            "lei": lei, "jurisdiction": routed,
        }
        for adapter in adapters:
            adapter_calls += 1
            try:
                for candidate in adapter.lookup(query):
                    item = candidate.as_dict() if isinstance(candidate, RegisterCandidate) else dict(candidate)
                    item["_adapter_id"] = adapter.id
                    pool.append(item)
            except Exception as exc:  # an adapter failure degrades a named step, never crashes it (P39)
                adapter_errors.append(
                    {"adapter": adapter.id,
                     "error": scrub_text(f"{type(exc).__name__}: {exc}", secret_values=runtime_secret_values())}
                )
    if pool and not adapter_errors:
        adapter_id = pool[-1].get("_adapter_id") if pool else None

    exact_pool = [c for c in pool if _assess(c, domain=domain, register_number=register_number, lei=lei) == "exact"]
    contradicted_pool = [
        c for c in pool if _assess(c, domain=domain, register_number=register_number, lei=lei) == "contradicted"
    ]
    exact_distinct = {_candidate_key(c) for c in exact_pool}
    # A partial adapter failure downgrades exact resolution to ambiguity: the
    # failed adapter might have returned the contradicting candidate.
    if len(exact_distinct) == 1 and not contradicted_pool and not adapter_errors:
        candidate = exact_pool[0]
        entity = None
        if candidate.get("entity_id"):
            entity = ledger.get_entity(candidate["entity_id"])
        if entity is None:
            entity = ledger.add_entity(
                canonical_label=candidate.get("label") or name,
                jurisdiction=candidate.get("jurisdiction") or routed,
                register_number=normalize_identifier(candidate.get("register_number")),
                lei=normalize_identifier(candidate.get("lei")),
                domain=normalize_domain(candidate.get("domain")),
                provenance="register_adapter" if candidate.get("_adapter_id") else "unknown",
            )
        register_grade = entity.get("provenance") == "register_adapter"
        ledger.link_episode_entity(
            episode_id, entity["id"], "resolved",
            evidence={"basis": "adapter_exact_identifier_or_domain",
                      "adapter": candidate.get("_adapter_id"), "register_grade": register_grade},
        )
        ledger.remove_episode_entity_links_except(episode_id, entity["id"])
        return _finish(
            "resolved_adapter_exact", candidate.get("_adapter_id"), adapter_calls=adapter_calls,
            resolution_state="resolved", entity=entity, register_grade_proof=register_grade, candidates=[],
        )

    if pool:
        used_adapter = next((c.get("_adapter_id") for c in pool if c.get("_adapter_id")), adapter_id)
        result = "ambiguous_adapter_candidates" if used_adapter else "ambiguous_name_candidates"
        if adapter_errors:
            result += "_partial_adapter_failure"
        clean_pool = [{k: v for k, v in c.items() if not k.startswith("_")} for c in pool]
        return _ambiguous(
            clean_pool, result, used_adapter, adapter_calls=adapter_calls,
            absence_state="conflicting" if contradicted_pool else "unknown",
        )

    # Adapter infrastructure failed and produced nothing: typed inaccessible,
    # with the failure in the routing log â€” not "not found" (P39/P16).
    if adapter_errors and adapters:
        existing = ledger.episode_absences(episode_id)
        if not any(a["field_key"] == "identity" and a["absence_state"] == "inaccessible" for a in existing):
            ledger.add_absence(
                episode_id=episode_id, field_key="identity", absence_state="inaccessible",
                ring="organisation", queries_used=[e["adapter"] for e in adapter_errors],
            )
        return _finish(
            "adapter_error", adapters[0].id, adapter_calls=adapter_calls,
            resolution_state="unresolved", entity=None, register_grade_proof=False, candidates=[],
            absence_state="inaccessible",
            note="The routed register adapter failed; identity proof was not obtained. "
            "This is an access failure, not evidence the entity does not exist.",
        )

    # 3. No candidates. A user-supplied exact identifier/domain still identifies
    # the counterpart as given when no register adapter covers the jurisdiction;
    # that is creation from the user's own evidence, not a merge, and it is
    # labelled as not register-grade.
    if not adapters and (domain or register_number or lei):
        entity = ledger.add_entity(
            canonical_label=name or domain or register_number or lei,
            jurisdiction=routed,
            register_number=register_number, lei=lei, domain=domain,
            provenance="user_supplied",
        )
        ledger.link_episode_entity(
            episode_id, entity["id"], "resolved",
            evidence={"basis": "user_supplied_identifier_or_domain", "register_grade": False},
        )
        ledger.remove_episode_entity_links_except(episode_id, entity["id"])
        return _finish(
            "resolved_user_supplied_no_adapter", None, resolution_state="resolved", entity=entity,
            register_grade_proof=False, candidates=[],
            note="Resolved from the user-supplied identifier/domain; no register adapter "
            "covers the routed jurisdiction, so register-grade proof was not obtained.",
        )

    # 4. Unresolved: typed absence distinguishes searched-not-found from
    # no-coverage-unknown. Absence of coverage is never absence of the entity.
    if adapters:
        state, result = "not found", "unresolved_adapter_no_candidates"
        queries = [f"{adapters[0].id} lookup in {routed} (routing basis: {routing_basis})"]
        note = "The routed register adapter was searched and returned no candidates."
    else:
        state, result = "unknown", "unresolved_no_adapter_coverage"
        queries = []
        note = (
            f"No register adapter covers routed jurisdiction {routed or 'unknown'}; "
            "register-grade proof was not obtained. This is not evidence the entity does not exist."
        )
    existing = ledger.episode_absences(episode_id)
    if not any(a["field_key"] == "identity" and a["absence_state"] == state for a in existing):
        ledger.add_absence(
            episode_id=episode_id, field_key="identity", absence_state=state,
            ring="organisation", queries_used=queries,
        )
    return _finish(
        result, adapters[0].id if adapters else None, adapter_calls=adapter_calls,
        resolution_state="unresolved", entity=None,
        register_grade_proof=False, candidates=[], absence_state=state, note=note,
        next_step="Ask the user for the counterpart's website domain, or run "
        "counterpart_candidates to look up candidates for the user to confirm.",
    )


COUNTERPART_RESOLVE_SCHEMA = {
    "name": "counterpart_resolve",
    "description": (
        "Resolve the episode's counterpart to a single entity â€” only on an exact register "
        "number, LEI, or domain match. Name matches and look-alikes are returned as an "
        "ambiguity set kept strictly separate; never merge them and never pick one yourself. "
        "Jurisdiction is routed from the user's hint, supplied link, and domain signals, and "
        "initial resolution attempts write a routing log. Established resolutions are retained "
        "read-only; differing or unverifiable identifiers are refused without replacing or "
        "enriching identity. If unresolved, run counterpart_candidates or ask "
        "the user for the counterpart's website domain."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "episode_id": {"type": "string", "description": "Episode id from episode_open"},
            "name": {"type": "string", "description": "Counterpart name (defaults to name as given at episode_open)"},
            "domain": {"type": "string", "description": "Counterpart domain if known"},
            "supplied_link": {"type": "string", "description": "User-supplied link about the counterpart"},
            "jurisdiction_hint": {"type": "string", "description": "Country/jurisdiction hint"},
            "register_number": {"type": "string", "description": "Company/register number if known"},
            "lei": {"type": "string", "description": "Legal Entity Identifier if known"},
        },
        "required": ["episode_id"],
    },
}
