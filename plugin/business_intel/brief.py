"""Brief assembly (M4, plan §5/§6 step 6, output contract in common ground).

Deterministic code owns the brief's structure and claim->fact linking: every
rendered factual claim is generated from, or validated against, a non-displaced
ledger fact and carries its fact id, kind, verbatim quote and source. Model
judgement enters only through explicitly supplied bridges/claims, which are
validated here — unlinked or gated-off items are refused and visibly marked,
never rendered as sourced fact. Thin areas (person, market, register coverage)
are shown as typed unknowns/coverage limits, not filled by invention.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from html import escape

from jinja2 import Template

from .adapters import build_default_registry
from .budget import budget_summary
from .envelope import envelope, error, validate_args
from .fetch_extract import _numbers as _value_numbers
from .fetch_extract import _significant_tokens
from .gating import compute_gating
from .security import runtime_secret_values, scrub_text

_TEMPLATE = Template(
    """# Client homework brief: {{ counterpart }}

| Field | Value |
| --- | --- |
{% if partial %}| **Status** | `PARTIAL BRIEF` — {{ partial_reason }} |
{% endif %}| **Identity** | {{ identity_cell }} |
| **Occasion** | {{ occasion }} |
| **Objective** | {{ objective }} |
| **Stakes / Offer** | {{ stakes }} · Offer: {{ offer_text }} |
| **Episode / Generated** | `{{ episode_id }}` · `{{ generated_at }}` |

## 1. Snapshot — What They Do

{% if glance_rows %}| Area | Verified Fact | Kind | Ref |
| --- | --- | --- | --- |
{% for row in glance_rows %}{{ row }}
{% endfor %}{% else %}{{ glance_empty_text }}
{% endif %}{% if unattributed_rows %}
### Facts NOT attributed to the counterpart above

These facts are in the episode ledger but are not assigned to the resolved
counterpart (or identity is not resolved); do not present them as its facts.

| Area | Unattributed Fact | Kind | Ref |
| --- | --- | --- | --- |
{% for row in unattributed_rows %}{{ row }}
{% endfor %}{% endif %}
## 2. What Changed (Dated Signals)

{% if changed_rows %}| Event Date | Pub Date | Signal | Ref |
| --- | --- | --- | --- |
{% for row in changed_rows %}{{ row }}
{% endfor %}{% else %}No dated facts recorded (`unknown`).
{% endif %}
## 3. Stated Priorities (Attributed)

{% if priority_rows %}| Area / Date | Stated Priority | Ref |
| --- | --- | --- |
{% for row in priority_rows %}{{ row }}
{% endfor %}{% else %}No attributed statements recorded (`unknown`).
{% endif %}
## 4. Conversation Angles & Bridges (Inference — Not Fact)

> {{ bridges_text }}

{% if angle_bridge_rows %}| ID | Anchors | Possible Implication (Hypothesis) | Askable Question | Alternative |
| --- | --- | --- | --- | --- |
{% for row in angle_bridge_rows %}{{ row }}
{% endfor %}{% endif %}
## 5. Prioritised Questions

{% for question in questions %}{{ loop.index }}. {{ question }}
{% endfor %}
## 6. Gaps, Conflicts & Coverage Limits

| Type | Field / Area | Status / Detail |
| --- | --- | --- |
{% for row in gap_rows %}{{ row }}
{% endfor %}
## 7. Appendix — Sources & Evidence Ledger

{% if source_rows %}| Ref | Source | Access | Latest Successful Retrieval (UTC) |
| --- | --- | --- | --- |
{% for row in source_rows %}{{ row }}
{% endfor %}{% else %}No sources recorded.
{% endif %}{% if evidence_rows %}
### Evidence & Verbatim Quotes

| Claim | Kind | Fact | Verbatim Quote | Source / Retrieval |
| --- | --- | --- | --- | --- |
{% for row in evidence_rows %}{{ row }}
{% endfor %}{% endif %}{% if supporting_rows %}
### Supporting Facts

| Area | Verified Fact | Kind | Ref |
| --- | --- | --- | --- |
{% for row in supporting_rows %}{{ row }}
{% endfor %}{% endif %}{% if extra_rows %}
### Additional Linked Claims (Model-Supplied, Fact-Linked)

| Claim | Fact | Statement | Source / Provenance |
| --- | --- | --- | --- |
{% for row in extra_rows %}{{ row }}
{% endfor %}{% endif %}{% if refused_lines %}
### Refused Items — NOT Sourced, Do Not Use as Fact

{% for line in refused_lines %}{{ line }}
{% endfor %}{% endif %}
""",
    trim_blocks=False,
    keep_trailing_newline=True,
)

_KIND_TAGS = {
    "observation": "OBS",
    "attributed statement": "ATTR",
    "estimate": "EST",
    "calculation": "CALC",
    "inference": "INF",
    "unknown": "UNK",
    "user correction": "CORR",
}


_DEGRADED_UNKNOWN_FIELDS = frozenset({"source_discovery", "source_access", "source_content", "identity"})
_MULTI_VALUED_EXACT = frozenset({
    "product", "products", "service", "services", "offering", "offerings",
    "solution", "solutions", "program", "programs", "programme", "programmes",
    "grant", "grants", "priority", "priorities", "stated_priority", "stated_priorities",
    "feature", "features", "customer", "customers", "target_customer", "target_customers",
    "partner", "partners", "offices", "office_locations", "initiative", "initiatives",
})
_MULTI_VALUED_SUFFIXES = (
    "product", "products", "service", "services", "offering", "offerings",
    "solution", "solutions", "program", "programs", "programme", "programmes",
    "grant", "grants", "priority", "priorities", "feature", "features",
    "customer", "customers", "partner", "partners", "offices",
    "initiative", "initiatives",
)
_INVENTED_OFFER_RE = re.compile(
    r"(?i)\b(?:"
    r"(?:our|my)\s+(?:offer|offering|service|services|product|products|solution|solutions|"
    r"software|platform|tool|tools|help|team|consulting|engagement|saas|advisory|agency|"
    r"retainer|package|subscription|audit|workshop|proposal|capabilities)"
    r"|(?:we|i)\s+(?:(?:can|could|would|might|may|will|should)\s+)?"
    r"(?:offer|sell|provide|deliver|build|propose|pitch|supply)"
    r"|(?:can|could|should|might|would)\s+(?:we|i)\s+"
    r"(?:offer|sell|provide|deliver|propose|pitch|supply)"
    r"|(?:offer|pitch|sell)\s+them"
    r"|(?:pitch|sell|propose)\s+(?:our|my)"
    r"|propose\s+(?:a|an)\s+(?:paid\s+)?"
    r"(?:engagement|pilot|contract|proposal|retainer|project|workshop|audit|vendor)"
    r"|paid\s+(?:engagement|pilot|contract|service|workshop|consulting)"
    r")\b"
)


def _is_multi_valued_field(field_key: str) -> bool:
    key = (field_key or "").strip().lower()
    if not key:
        return False
    if key in _MULTI_VALUED_EXACT:
        return True
    return any(key.endswith("_" + tok) for tok in _MULTI_VALUED_SUFFIXES)


def _finding_priority(claim: dict) -> tuple[int, str]:
    key = (claim.get("field_key") or "").lower()
    if any(tok in key for tok in ("product", "service", "offering", "solution", "program", "grant")):
        return (0, key)
    if "priority" in key or claim.get("kind") == "attributed statement":
        return (1, key)
    return (2, key)


_MD_IMAGE_RE = re.compile(r"!\[([^\]\n]*)\]\([^)\n]*\)")
_MD_UNSAFE_LINK_RE = re.compile(
    r"\[([^\]\n]*)\]\(\s*(?:javascript|data|vbscript)\s*:[^)\n]*\)", flags=re.IGNORECASE
)
_MD_LINK_RE = re.compile(r"\[([^\]\n]*)\]\(([^)\n]*)\)")
_SAFE_URL_RE = re.compile(r"https?://[^<>\s()\"']+")


def _clean(value) -> str:
    """One-line, secret-scrubbed rendering of ledger/model text."""
    return " ".join(scrub_text(str(value or ""), secret_values=runtime_secret_values()).split())


def _strip_active_md(text: str) -> str:
    out = _MD_IMAGE_RE.sub(
        lambda m: f"[image omitted: {m.group(1).strip()}]" if m.group(1).strip() else "[image omitted]",
        text,
    )
    out = _MD_UNSAFE_LINK_RE.sub(r"\1", out)
    out = _MD_LINK_RE.sub(r"\1 (\2)", out)
    return out


def _safe_md_text(value) -> str:
    """Neutralize HTML tags and active Markdown images/links in untrusted text."""
    cleaned = _strip_active_md(_clean(value))
    cleaned = cleaned.replace("<", "&lt;").replace(">", "&gt;")
    return re.sub(r"([\\\[\]])", r"\\\1", cleaned)


def _table_cell(value) -> str:
    """Safe single-line Markdown table cell (escapes pipes after HTML/MD neutralization)."""
    return _safe_md_text(value).replace("|", r"\|")


def _safe_source_url(value: str | None) -> str | None:
    cleaned = _clean(value)
    if not cleaned:
        return None
    parts = [part.strip() for part in cleaned.split(", ") if part.strip()]
    safe_parts = [part if _SAFE_URL_RE.fullmatch(part) else "invalid source URL withheld" for part in parts]
    return ", ".join(safe_parts) or None


def _reader_text(value) -> str:
    stripped = _strip_active_md(_clean(value))
    return re.sub(r"([\\`*_\[\]])", r"\\\1", escape(stripped, quote=False))


def _reader_cell(value) -> str:
    return _reader_text(value).replace("|", r"\|")


def _field_label(field_key: str) -> str:
    return _reader_text(field_key.replace("_", " "))


def _preparation_question(field_key: str, resolution_state: str) -> str:
    prompts = {
        "identity": (
            "Which of the candidates is the organisation you mean?"
            if resolution_state == "ambiguous" else "What is the organisation's official website?"
        ),
        "person_research": "Who will be involved in the conversation, and what do they own?",
        "market_context": "Which market changes are affecting your priorities?",
        "source_content": "Is there a public page or document we should use for this preparation?",
    }
    return prompts.get(field_key) or f"Confirm {_field_label(field_key)} during the conversation."


def _chat_summary(
    counterpart,
    resolution_state,
    claims,
    conflicts,
    unknowns,
    coverage_limited,
    partial,
    *,
    objective_angles=(),
    bridges=(),
) -> str:
    title = "Partial brief" if partial else "Brief"
    sections = [f"**{title} for {_reader_text(counterpart)}**"]
    differing_fields = {item["field_key"] for item in conflicts}
    finding_rows: list[str] = []
    seen_keys: set[tuple[str, str | None]] = set()
    ordered_claims = sorted(claims, key=lambda c: _finding_priority(c)[0])
    for claim in ordered_claims:
        key = claim["field_key"]
        url = claim["source_url"]
        field, _, raw_val = claim["text"].partition(": ")
        dedupe_key = (key, raw_val.lower()) if _is_multi_valued_field(key) else (key, None)
        if dedupe_key in seen_keys or key in differing_fields or claim["kind"] == "user correction":
            continue
        if not claim["quote"] or not _SAFE_URL_RE.fullmatch(url or ""):
            continue
        seen_keys.add(dedupe_key)
        kind_label = _reader_cell(claim["kind"]).capitalize()
        notes = []
        if claim["event_date"]:
            notes.append(f"event {_reader_cell(claim['event_date'])}")
        if claim["publication_date"]:
            notes.append(f"published {_reader_cell(claim['publication_date'])}")
        if claim["source_version"] == "earlier":
            notes.append("earlier version of the source")
        elif not claim["source_retrieved_at"]:
            notes.append("retrieval date unknown")
        qualifier = f" ({', '.join(notes)})" if notes else ""
        finding_rows.append(
            f"| **{_field_label(field).replace('|', r'\|').capitalize()}** "
            f"| {_reader_cell(raw_val)}{qualifier} | {kind_label} | <{url}> |"
        )
        if len(finding_rows) == 5:
            break
    if finding_rows:
        table = (
            "| Area | Verified Fact | Kind | Source |\n"
            "| --- | --- | --- | --- |\n"
            + "\n".join(finding_rows)
        )
        sections.append(table)
    elif resolution_state != "resolved":
        sections.append("No sourced findings can be attributed until the counterpart is confirmed.")
    else:
        sections.append("No sourced findings to highlight for the confirmed counterpart.")

    limits = []
    if resolution_state != "resolved":
        limits.append(f"The counterpart's identity is {resolution_state}.")
    if conflicts:
        labels = ", ".join(_field_label(item["field_key"]) for item in conflicts[:3])
        limits.append(f"The recorded observations for {labels} differ. Check which apply before relying on them.")
    if coverage_limited:
        limits.append("Research reached its search or reading limit.")
    if limits:
        sections.append(" ".join(limits))

    if resolution_state == "resolved":
        grounded_qs = list(
            dict.fromkeys(
                _reader_text(item["question"])
                for item in (*bridges, *objective_angles)
                if item.get("question")
            )
        )[:3]
        if grounded_qs:
            sections.append("**What to ask**\n" + "\n".join(f"{i}. {q}" for i, q in enumerate(grounded_qs, 1)))
            return "\n\n".join(sections)

    question_fields = dict.fromkeys(u["field_key"] for u in unknowns)
    selected = list(question_fields)[:3] if resolution_state == "resolved" else ["identity"]
    if selected:
        questions = [_preparation_question(field, resolution_state) for field in selected]
        heading = "What to confirm" if resolution_state == "resolved" else "Next step"
        sections.append(f"**{heading}**\n" + "\n".join(f"{i}. {q}" for i, q in enumerate(questions, 1)))
    return "\n\n".join(sections)


def _observation_metadata(fact: dict, source: dict | None) -> dict:
    content_hash = fact.get("source_content_hash")
    latest_hash = (source or {}).get("content_hash")
    version = "unknown"
    if content_hash and latest_hash:
        version = "latest_successful" if content_hash == latest_hash else "earlier"
    return {
        "source_content_hash": content_hash,
        "source_retrieved_at": fact.get("source_retrieved_at"),
        "source_version": version,
    }


def _fact_claim(fact: dict, source: dict | None, claim_id: str) -> dict:
    secrets = runtime_secret_values()
    return {
        "claim_id": claim_id,
        "fact_ids": [fact["id"]],
        "field_key": fact["field_key"],
        "text": scrub_text(f"{fact['field_key']}: {fact.get('display_value') or fact['value']}", secret_values=secrets),
        "kind": fact["kind"],
        "quote": scrub_text(fact["quote"], secret_values=secrets) if fact.get("quote") else None,
        "entity_id": fact.get("entity_id"),
        "attributed": None,  # set by the assembler once resolution is known
        "source_id": fact["source_id"],
        "source_url": scrub_text(source["url"], secret_values=secrets) if source and source.get("url") else None,
        "event_date": scrub_text(fact["event_date"], secret_values=secrets) if fact.get("event_date") else None,
        "publication_date": (
            scrub_text(fact["publication_date"], secret_values=secrets) if fact.get("publication_date") else None
        ),
        **_observation_metadata(fact, source),
    }


def _split_claim_text(claim: dict) -> tuple[str, str]:
    area, sep, value = (claim.get("text") or "").partition(": ")
    if sep:
        return area, value
    return claim.get("field_key") or "fact", claim.get("text") or ""


def _kind_tag(kind: str) -> str:
    return _KIND_TAGS.get(kind, _table_cell(kind).upper())


def _claim_ref(claim: dict, source_ref_by_id: dict[str, str]) -> str:
    cid = claim["claim_id"]
    sid = source_ref_by_id.get(claim.get("source_id") or "")
    if claim.get("correction_id"):
        return f"`[{cid}][CORR]`"
    return f"`[{cid}][{sid}]`" if sid else f"`[{cid}]`"


def _render_fact_row(claim: dict, source_ref_by_id: dict[str, str]) -> str:
    area, value = _split_claim_text(claim)
    notes = []
    if claim.get("correction_id"):
        notes.append("user correction")
    if claim.get("source_version") == "earlier":
        notes.append("earlier fetched version")
    note_suffix = f" *({'; '.join(notes)})*" if notes else ""
    return (
        f"| **{_table_cell(area)}** | {_table_cell(value)}{note_suffix} "
        f"| `{_kind_tag(claim['kind'])}` | {_claim_ref(claim, source_ref_by_id)} |"
    )


def _render_changed_row(claim: dict, source_ref_by_id: dict[str, str]) -> str:
    area, value = _split_claim_text(claim)
    ev = f"`{_table_cell(claim['event_date'])}`" if claim.get("event_date") else "—"
    pub = f"`{_table_cell(claim['publication_date'])}`" if claim.get("publication_date") else "—"
    return (
        f"| {ev} | {pub} | **{_table_cell(area)}**: {_table_cell(value)} "
        f"| {_claim_ref(claim, source_ref_by_id)} |"
    )


def _render_priority_row(claim: dict, source_ref_by_id: dict[str, str]) -> str:
    area, value = _split_claim_text(claim)
    dates = []
    if claim.get("event_date"):
        dates.append(f"event {_table_cell(claim['event_date'])}")
    if claim.get("publication_date"):
        dates.append(f"published {_table_cell(claim['publication_date'])}")
    area_cell = f"**{_table_cell(area)}**" + (f" ({'; '.join(dates)})" if dates else "")
    return f"| {area_cell} | {_table_cell(value)} | {_claim_ref(claim, source_ref_by_id)} |"


def _render_evidence_row(claim: dict, source_ref_by_id: dict[str, str]) -> str:
    if claim.get("correction_id"):
        quote_cell = (
            "*withheld — stored quote supports superseded value; "
            f"user correction [correction:{_table_cell(claim['correction_id'])}]*"
        )
    elif claim.get("quote"):
        quote_cell = f'"{_table_cell(claim["quote"])}"'
    else:
        quote_cell = "*none recorded*"
    sid = source_ref_by_id.get(claim.get("source_id") or "")
    safe_url = _safe_source_url(claim.get("source_url"))
    src_label = f"`[{sid}]`" if sid else (_table_cell(safe_url) if safe_url else "unknown")
    if claim.get("source_retrieved_at"):
        ret = f"retrieved `{_table_cell(claim['source_retrieved_at'])}`"
        if claim.get("source_version") == "earlier":
            ret += " (earlier fetched version)"
        elif claim.get("source_version") == "latest_successful":
            ret += " (latest)"
    else:
        ret = "Evidence retrieval: unknown (historical snapshot not recorded)"
    fact_cell = f"`[fact:{','.join(claim['fact_ids'])}]`"
    return (
        f"| `{claim['claim_id']}` | `{_kind_tag(claim['kind'])}` | {fact_cell} "
        f"| {quote_cell} | {src_label} · {ret} |"
    )


def _render_extra_row(claim: dict) -> str:
    safe_url = _safe_source_url(claim.get("source_url"))
    src_cell = _table_cell(safe_url) if safe_url else "see linked facts"
    return (
        f"| `{claim['claim_id']}` | `[fact:{','.join(claim['fact_ids'])}]` "
        f"| {_table_cell(claim['text'])} | {src_cell} · Evidence provenance: see linked facts |"
    )


def _validate_linked_items(items, *, kind: str, active_facts_by_id: dict, gating: dict):
    """Validate model-supplied objective_angles/bridges/claims. Returns (accepted, refused).

    Objective angles unlock when ``objective`` is known and must never imply an
    unprovided offer. Commercial bridges remain locked unless both ``objective``
    and ``user_offer`` are known. Claims are factual restatements supported by
    linked facts' values/quotes.
    """
    accepted, refused = [], []
    if items is None:
        return accepted, refused
    if not isinstance(items, list):
        return [], [{"kind": kind, "reason": "not_a_list"}]
    if kind == "objective_angle":
        unlocked = gating.get("objective_angles_unlocked", False)
        locked_reason = "objective_angles_locked_missing_" + "_and_".join(
            gating.get("missing_for_objective_angles") or ["objective"]
        )
    elif kind == "bridge":
        unlocked = gating.get("bridges_unlocked", False)
        locked_reason = "bridges_locked_missing_" + "_and_".join(gating["missing_for_bridges"])
    else:
        unlocked = gating.get("objective_angles_unlocked", False) or gating.get("bridges_unlocked", False)
        locked_reason = f"{kind}s_locked_missing_" + "_and_".join(gating["missing_for_bridges"])

    for item in items:
        if not isinstance(item, dict):
            refused.append({"kind": kind, "reason": "item_not_an_object"})
            continue
        fact_ids = item.get("fact_ids")
        if not unlocked:
            refused.append({"kind": kind, "reason": locked_reason})
            continue
        if not isinstance(fact_ids, list) or not fact_ids or not all(isinstance(f, str) for f in fact_ids):
            refused.append({"kind": kind, "reason": "missing_fact_ids"})
            continue
        missing = [f for f in fact_ids if f not in active_facts_by_id]
        if missing:
            refused.append({"kind": kind, "reason": "fact_ids_not_active_facts_of_episode",
                            "missing_fact_ids": missing})
            continue
        if kind in ("bridge", "objective_angle"):
            implication = item.get("implication")
            question = item.get("question")
            if not (isinstance(implication, str) and implication.strip()) or not (
                isinstance(question, str) and question.strip()
            ):
                refused.append({"kind": kind, "reason": f"{kind}_needs_implication_and_question"})
                continue
            secrets = runtime_secret_values()
            alternative = (
                scrub_text(item["alternative"].strip(), secret_values=secrets)
                if isinstance(item.get("alternative"), str) and item["alternative"].strip()
                else None
            )
            if kind == "objective_angle" and not gating.get("bridges_unlocked", False):
                if (
                    _INVENTED_OFFER_RE.search(implication)
                    or _INVENTED_OFFER_RE.search(question)
                    or (alternative and _INVENTED_OFFER_RE.search(alternative))
                ):
                    refused.append({"kind": kind, "reason": "objective_angle_implies_unprovided_offer"})
                    continue
            accepted.append(
                {
                    "fact_ids": list(fact_ids),
                    "implication": scrub_text(implication.strip(), secret_values=secrets),
                    "question": scrub_text(question.strip(), secret_values=secrets),
                    "alternative": alternative,
                }
            )
        else:
            text = item.get("text")
            if not (isinstance(text, str) and text.strip()):
                refused.append({"kind": kind, "reason": "claim_needs_text"})
                continue
            support = " ".join(
                f"{active_facts_by_id[f].get('display_value') or active_facts_by_id[f]['value']} "
                f"{active_facts_by_id[f].get('quote') or ''}"
                for f in fact_ids
            )
            claim_tokens = _significant_tokens(text) - {"has", "have", "had", "are", "was", "were", "been"}
            value_tokens = set()
            for f in fact_ids:
                fact = active_facts_by_id[f]
                value_tokens |= _significant_tokens(fact.get("display_value") or fact["value"])
            if (
                len(claim_tokens) < 2
                or not (claim_tokens & value_tokens)
                or any(n not in _value_numbers(support) for n in _value_numbers(text))
                or not claim_tokens <= _significant_tokens(support)
            ):
                refused.append({"kind": kind, "reason": "claim_text_not_supported_by_linked_facts"})
                continue
            accepted.append(
                {"fact_ids": list(fact_ids), "text": scrub_text(text.strip(), secret_values=runtime_secret_values())}
            )
    return accepted, refused


def brief_assemble(ledger, args: dict, *, adapter_registry=None, **_context) -> dict:
    invalid = validate_args(args, BRIEF_ASSEMBLE_SCHEMA)
    if invalid:
        return invalid
    episode_id = (args.get("episode_id") or "").strip()
    if not episode_id:
        return error("validation_error", "episode_id is required")
    episode = ledger.get_episode(episode_id)
    if episode is None:
        return error("episode_not_found", f"no episode with id {episode_id}", absence_state="unknown")
    registry = adapter_registry if adapter_registry is not None else build_default_registry()

    gating = compute_gating(episode)
    budget = budget_summary(ledger, episode)
    entities = ledger.episode_entities(episode_id)
    resolved_list = [e for e in entities if e["resolution_state"] == "resolved"]
    # Two "resolved" links is ambiguity, not first-wins (no silent merge).
    resolved = resolved_list[0] if len(resolved_list) == 1 else None
    candidates = ledger.episode_candidates(episode_id) if resolved is None else []
    candidate_display = list(candidates)
    if len(resolved_list) > 1:
        seen_ids = {c.get("entity_id") for c in candidate_display}
        candidate_display += [e for e in resolved_list if e["id"] not in seen_ids]
    elif not candidate_display and resolved is None:
        candidate_display = []
    if resolved is not None:
        resolution_state = "resolved"
    elif candidates or len(resolved_list) > 1:
        resolution_state = "ambiguous"
    else:
        resolution_state = "unresolved"
    given_name = (episode.get("counterpart_as_given") or {}).get("name") or "Unknown counterpart"
    counterpart = (resolved or {}).get("canonical_label") or given_name

    sources_by_id = {s["id"]: s for s in ledger.episode_sources(episode_id)}
    facts = ledger.episode_facts(episode_id, include_displaced=False)

    # Corrected facts: a user correction's value is the current claim, linked
    # to the displaced fact + correction. Pipeline re-extraction corrections
    # are skipped — the replacement fact already carries the new value.
    corrected_claims = []
    corrections = ledger.episode_corrections(episode_id)
    latest_by_fact: dict[str, dict] = {}
    for correction in corrections:
        latest_by_fact[correction["fact_id"]] = correction
    for fact_id, correction in latest_by_fact.items():
        if correction.get("origin") == "pipeline":
            continue
        original = ledger.get_fact(fact_id)
        if original is None or original["episode_id"] != episode_id:
            continue
        corrected_claims.append((original, correction))

    claims: list[dict] = []
    counter = 0

    def next_claim(fact, source):
        nonlocal counter
        counter += 1
        return _fact_claim(fact, source, f"C{counter}")

    def _attributed(fact) -> bool:
        return resolved is not None and fact.get("entity_id") == resolved["id"]

    entries: list[tuple[dict, dict]] = []
    for fact in facts:
        entries.append((next_claim(fact, sources_by_id.get(fact["source_id"])), fact))
    secrets = runtime_secret_values()
    for original, correction in corrected_claims:
        counter += 1
        src_url = (sources_by_id.get(original["source_id"]) or {}).get("url")
        claim = {
            "claim_id": f"C{counter}",
            "fact_ids": [original["id"]],
            "field_key": original["field_key"],
            "text": scrub_text(f"{original['field_key']}: {correction['corrected_value']}", secret_values=secrets),
            "kind": "user correction",
            "quote": None,
            "source_id": original["source_id"],
            "source_url": scrub_text(src_url, secret_values=secrets) if src_url else None,
            "event_date": (
                scrub_text(original["event_date"], secret_values=secrets) if original.get("event_date") else None
            ),
            "publication_date": (
                scrub_text(original["publication_date"], secret_values=secrets)
                if original.get("publication_date")
                else None
            ),
            "correction_id": correction["id"],
            "entity_id": original.get("entity_id"),
            "attributed": None,
            **_observation_metadata(original, sources_by_id.get(original["source_id"])),
        }
        entries.append((claim, original))
    glance, changed, priorities, supporting, unattributed = [], [], [], [], []
    for claim, fact in entries:
        claim["attributed"] = _attributed(fact)
        claims.append(claim)
        if not _attributed(fact):
            unattributed.append(claim)
        elif fact["kind"] == "attributed statement":
            priorities.append(claim)
        elif fact.get("event_date") or fact.get("publication_date"):
            changed.append(claim)
        elif len(glance) < 5:
            glance.append(claim)
        else:
            supporting.append(claim)

    # Only active (non-displaced) facts attributed to the resolved counterpart
    # may anchor model items; a displaced fact's corrected claim is provenance,
    # not a link target, and another entity's facts anchor nothing here.
    attributed_facts = [f for f in facts if _attributed(f)]
    attributed_corrected = [(o, c) for o, c in corrected_claims if _attributed(o)]
    active_facts_by_id = {f["id"]: f for f in attributed_facts}
    objective_angles, refused_angles = _validate_linked_items(
        args.get("objective_angles"), kind="objective_angle", active_facts_by_id=active_facts_by_id, gating=gating
    )
    bridges, refused_bridges = _validate_linked_items(
        args.get("bridges"), kind="bridge", active_facts_by_id=active_facts_by_id, gating=gating
    )
    extra_raw, refused_claims = _validate_linked_items(
        args.get("claims"), kind="claim", active_facts_by_id=active_facts_by_id, gating=gating
    )
    extra_claims = []
    for item in extra_raw:
        counter += 1
        linked_urls = list(
            dict.fromkeys(
                (sources_by_id.get(active_facts_by_id[fid]["source_id"]) or {}).get("url")
                for fid in item["fact_ids"]
            )
        )
        source_url = scrub_text(", ".join(u for u in linked_urls if u), secret_values=secrets) or None
        extra_claims.append(
            {"claim_id": f"C{counter}", "fact_ids": item["fact_ids"], "text": item["text"], "kind": "inference",
             "quote": None, "source_url": source_url, "entity_id": resolved["id"] if resolved else None,
             "attributed": True, "provenance_basis": "linked_facts"}
        )
    claims.extend(extra_claims)
    refused = refused_angles + refused_bridges + refused_claims

    # Unknowns: typed absences; a resolved entity supersedes identity history
    # (episode_get consumer rule). Person/market thinness is typed, not hidden.
    absences = ledger.episode_absences(episode_id)
    if resolved is not None:
        absences = [a for a in absences if a["field_key"] != "identity"]
    # An absence for a field that now has an active/corrected fact is stale;
    # showing both would contradict the brief's own claims.
    fact_fields = {f["field_key"] for f in attributed_facts} | {o["field_key"] for o, _ in attributed_corrected}
    absences = [a for a in absences if a["field_key"] not in fact_fields]
    unknowns = []
    seen = set()
    for absence in absences:
        key = (absence["field_key"], absence["absence_state"])
        if key in seen:
            continue
        seen.add(key)
        unknowns.append(
            {"field_key": absence["field_key"], "absence_state": absence["absence_state"],
             "ring": absence.get("ring")}
        )
    if resolved is None:
        unknowns = [u for u in unknowns if u["field_key"] != "identity"]
        unknowns.insert(0, {"field_key": "identity", "absence_state": "unknown",
                            "ring": "organisation",
                            "reason": f"counterpart identity is {resolution_state}; candidates are kept separate"})
    if not any(f.get("person_id") for f in attributed_facts):
        unknowns.append({"field_key": "person_research", "absence_state": "unknown", "ring": "person",
                         "reason": "person research is thin in this slice; no person facts sourced"})
    if not any("market" in f["field_key"] for f in attributed_facts):
        unknowns.append({"field_key": "market_context", "absence_state": "unknown", "ring": "market",
                         "reason": "market-extension fields are thin in this slice unless sourced facts exist"})

    # Conflicts: single-valued fields with distinct active values kept side-by-side (P17).
    # Multi-valued offering/product/program/priority lists coexist without conflict noise.
    values_by_field: dict[str, set] = {}
    for fact in attributed_facts:
        if not _is_multi_valued_field(fact["field_key"]):
            values_by_field.setdefault(fact["field_key"], set()).add(fact["value"])
    for original, correction in attributed_corrected:
        if not _is_multi_valued_field(original["field_key"]):
            values_by_field.setdefault(original["field_key"], set()).add(correction["corrected_value"])
    conflicts = [
        {"field_key": key, "values": sorted(values), "absence_state": "conflicting"}
        for key, values in sorted(values_by_field.items()) if len(values) > 1
    ]

    # Coverage limits, stated in the brief itself (phase exit criterion 4).
    routed = None
    routing = ledger.routing_log(episode_id)
    if routing:
        routed = routing[-1].get("routed_jurisdiction")
    jurisdiction = (resolved or {}).get("jurisdiction") or routed
    adapters = registry.adapters_for(jurisdiction)
    coverage = []
    if adapters:
        coverage.append(
            f"Register coverage: jurisdiction {_safe_md_text(jurisdiction)} is covered by adapter(s) "
            + ", ".join(_safe_md_text(a.id) for a in adapters) + "."
        )
    else:
        coverage.append(
            f"Register coverage: NO register adapter covers jurisdiction {_safe_md_text(jurisdiction) or 'unknown'}; "
            "register-grade identity proof was not obtained. Absence of register coverage is not "
            "evidence the counterpart does not exist."
        )
    coverage.append(
        "Person and market research are thin in this MVP slice; they appear only where sourced "
        "facts exist and otherwise as typed unknowns."
    )
    coverage.append(
        f"Identity state: {resolution_state} "
        f"(provenance: {_safe_md_text((resolved or {}).get('provenance')) or 'none'})."
    )

    partial_reasons = []
    if resolution_state != "resolved":
        partial_reasons.append(f"counterpart identity is {resolution_state}")
    if not facts and not corrected_claims:
        partial_reasons.append("no sourced facts were gathered")
    research_limit_reached = any(v["remaining"] <= 0 for v in budget.values())
    if research_limit_reached:
        partial_reasons.append("an episode budget is exhausted; gathering stopped visibly, no paid fallback was used")
    if unattributed:
        partial_reasons.append("facts exist that are not attributed to the resolved counterpart")
    degraded_unknowns = [
        u for u in unknowns
        if u["field_key"] in _DEGRADED_UNKNOWN_FIELDS or u.get("absence_state") == "inaccessible"
    ]
    if degraded_unknowns:
        names = ", ".join(_clean(u["field_key"]) for u in degraded_unknowns[:3])
        partial_reasons.append(f"research coverage was blocked or incomplete ({names}; see section 7)")
    inaccessible_sources = [s for s in sources_by_id.values() if s.get("access_condition") == "inaccessible"]
    if inaccessible_sources:
        partial_reasons.append(f"{len(inaccessible_sources)} candidate source(s) were inaccessible")
    partial = bool(partial_reasons)
    partial_reason = "; ".join(partial_reasons) if partial else None

    if resolved is not None:
        bits = [f"Resolved entity: **{_table_cell(resolved['canonical_label'])}**"]
        for key in ("jurisdiction", "register_number", "lei", "domain", "provenance"):
            if resolved.get(key):
                bits.append(f"{key}: `{_table_cell(resolved[key])}`")
        identity_cell = " · ".join(bits)
    elif candidate_display:
        labels = "; ".join(
            f"{_table_cell(c.get('label') or c.get('canonical_label'))} "
            f"(jurisdiction: {_table_cell(c.get('jurisdiction')) or 'unknown'})"
            for c in candidate_display
        )
        identity_cell = (
            f"Identity AMBIGUOUS — candidates kept separate, never merged: {labels}. "
            "Ask the user which entity is meant."
        )
    else:
        identity_cell = (
            f"Identity UNRESOLVED for {_table_cell(given_name)} (unknown — not evidence the counterpart "
            "does not exist). Ask for the counterpart's website domain, or look up identity "
            "candidates for the user to confirm."
        )

    offer_row = (
        ledger.get_user_offer(episode["user_offer_version"])
        if episode.get("user_offer_version")
        else None
    )
    offer_text = (
        _table_cell(offer_row["text"])
        if offer_row and offer_row.get("text")
        else "`none supplied` *(commercial bridges withheld)*"
    )

    if not gating["bridges_unlocked"] and not gating.get("objective_angles_unlocked"):
        bridges_text = (
            f"Bridges withheld: {gating['reason']}. No relevance bridges were generated and none "
            "were supplied that may be shown."
        )
    elif not gating["bridges_unlocked"]:
        prefix = (
            "Objective-linked conversation angles (no user offer supplied; commercial bridges withheld): "
            "angles are inferences linked to sourced facts. "
            if objective_angles
            else "Objective-linked conversation angles are unlocked, though none were supplied. "
        )
        bridges_text = (
            prefix
            + "Bridges withheld: commercial relevance bridges are withheld until user_offer is supplied; "
            "no defaults are invented."
        )
    elif bridges or objective_angles:
        bridges_text = "Bridges and conversation angles are inferences, not counterpart needs; each links to its facts."
    else:
        bridges_text = "No source-backed conversation angles were prepared."

    angle_bridge_rows = []
    for index, angle in enumerate(objective_angles, start=1):
        alt = _table_cell(angle["alternative"]) if angle.get("alternative") else "—"
        angle_bridge_rows.append(
            f"| `[A{index}]` | `[fact:{','.join(angle['fact_ids'])}]` "
            f"| {_table_cell(angle['implication'])} | {_table_cell(angle['question'])} | {alt} |"
        )
    for index, bridge in enumerate(bridges, start=1):
        alt = _table_cell(bridge["alternative"]) if bridge.get("alternative") else "—"
        angle_bridge_rows.append(
            f"| `[B{index}]` | `[fact:{','.join(bridge['fact_ids'])}]` "
            f"| {_table_cell(bridge['implication'])} | {_table_cell(bridge['question'])} | {alt} |"
        )

    grounded_questions = (
        [
            _safe_md_text(item["question"])
            for item in (*bridges, *objective_angles)
            if item.get("question")
        ]
        if resolution_state == "resolved"
        else []
    )
    unknown_questions = [
        _preparation_question(key, resolution_state)
        for key in dict.fromkeys(u["field_key"] for u in unknowns)
    ]
    questions = list(dict.fromkeys([*grounded_questions, *unknown_questions]))
    if not questions:
        questions = ["No open unknowns recorded."]

    gap_rows = []
    for u in unknowns:
        detail = f"`{_table_cell(u['absence_state'])}`"
        if u.get("reason"):
            detail += f" — {_table_cell(u['reason'])}"
        gap_rows.append(f"| `GAP` | `{_table_cell(u['field_key'])}` | {detail} |")
    for c in conflicts:
        vals = "; ".join(_table_cell(v) for v in c["values"])
        gap_rows.append(
            f"| `CONFLICT` | `{_table_cell(c['field_key'])}` "
            f"| Differing observations kept side-by-side, not merged: {vals} "
            "*(not proof of a contradiction — verify which applies)* |"
        )

    disqualifier_claims = [
        c for c in claims if c.get("attributed") and "disqualif" in (c.get("field_key") or "")
    ]
    if disqualifier_claims:
        disq_detail = "Disqualifiers recorded: " + "; ".join(
            f"{_table_cell(c['text'])} `[fact:{','.join(c['fact_ids'])}]`" for c in disqualifier_claims
        )
    else:
        disq_detail = "Disqualifiers: none recorded in the ledger (`unknown` — this is not a clearance)."
    gap_rows.append(f"| `DISQUALIFIER` | `disqualifiers` | {disq_detail} |")

    for cov_field, cov_text in (
        ("register_adapter", coverage[0]),
        ("mvp_scope", coverage[1]),
        ("identity_state", coverage[2]),
    ):
        gap_rows.append(f"| `COVERAGE` | `{cov_field}` | {_table_cell(cov_text)} |")

    visible_sources = [
        s for s in sources_by_id.values()
        if not (s.get("origin") == "first_party_link" and s.get("access_condition") == "unknown")
    ]
    source_ref_by_id: dict[str, str] = {}
    source_rows: list[str] = []
    for idx, s in enumerate(visible_sources, start=1):
        ref = f"S{idx}"
        source_ref_by_id[s["id"]] = ref
        safe_url = _safe_source_url(s["url"]) or "invalid source URL withheld"
        ret_at = _table_cell(s.get("retrieved_at")) or "not yet"
        source_rows.append(
            f"| `[{ref}]` | {_table_cell(safe_url)} | `{_table_cell(s['access_condition'])}` | `{ret_at}` |"
        )

    # Refused items are marked by kind + reason only: their text is not
    # evidence and must not reach the reader through the refusal list.
    refused_lines = [f"- [REFUSED — not sourced, do not use] ({r['kind']}: {r['reason']})" for r in refused]

    evidence_claims = [*glance, *changed, *priorities, *supporting, *unattributed]
    evidence_rows = [_render_evidence_row(c, source_ref_by_id) for c in evidence_claims]

    any_attributed_claim = bool(glance or changed or priorities or supporting)
    glance_empty_text = (
        "Organisation facts are in the dated/attributed/supporting sections below."
        if any_attributed_claim
        else "No sourced organisation facts yet (`unknown` — not evidence about the counterpart)."
    )

    markdown = _TEMPLATE.render(
        counterpart=_safe_md_text(counterpart),
        episode_id=episode_id,
        generated_at=datetime.now(UTC).isoformat(),
        partial=partial,
        partial_reason=_table_cell(partial_reason or ""),
        occasion=_table_cell(episode.get("occasion")) or "unknown (not supplied)",
        objective=_table_cell(episode.get("objective")) or "unknown (not supplied)",
        stakes=_table_cell(episode.get("stakes")) or "unknown (not supplied)",
        offer_text=offer_text,
        identity_cell=identity_cell,
        glance_rows=[_render_fact_row(c, source_ref_by_id) for c in glance],
        unattributed_rows=[_render_fact_row(c, source_ref_by_id) for c in unattributed],
        changed_rows=[_render_changed_row(c, source_ref_by_id) for c in changed],
        priority_rows=[_render_priority_row(c, source_ref_by_id) for c in priorities],
        bridges_text=bridges_text,
        angle_bridge_rows=angle_bridge_rows,
        questions=questions,
        gap_rows=gap_rows,
        glance_empty_text=glance_empty_text,
        source_rows=source_rows,
        evidence_rows=evidence_rows,
        supporting_rows=[_render_fact_row(c, source_ref_by_id) for c in supporting],
        extra_rows=[_render_extra_row(c) for c in extra_claims],
        refused_lines=refused_lines,
    )
    claim_map = {"claims": claims, "objective_angles": objective_angles, "bridges": bridges}
    brief_id = ledger.add_brief(
        episode_id=episode_id, rendered_text=markdown, claim_map=claim_map,
        partial=partial, partial_reason=partial_reason,
    )["id"]

    chat_summary = _chat_summary(
        counterpart, resolution_state, priorities + changed + glance + supporting, conflicts,
        unknowns, research_limit_reached, partial,
        objective_angles=objective_angles, bridges=bridges,
    )
    return envelope(
        "partial" if partial else "ok",
        episode_id=episode_id,
        brief_id=brief_id,
        markdown=markdown,
        chat_summary=chat_summary,
        claim_map=claim_map,
        claims=claims,
        objective_angles=objective_angles,
        bridges=bridges,
        refused_items=refused,
        conflicts=conflicts,
        unknowns=unknowns,
        coverage=coverage,
        gating=gating,
        budget=budget,
        partial=partial,
        partial_reason=partial_reason,
        resolution_state=resolution_state,
        counts={
            "facts": len(facts),
            "claims": len(claims),
            "sources": len(sources_by_id),
            "objective_angles": len(objective_angles),
            "bridges": len(bridges),
            "refused": len(refused),
        },
        cost={"local_read": 1},
    )


BRIEF_ASSEMBLE_SCHEMA = {
    "name": "brief_assemble",
    "description": (
        "Assemble the episode's Markdown brief in output-contract order. Every rendered claim is "
        "linked to ledger fact ids with its verbatim quote and source; facts displaced by "
        "corrections are excluded (user-corrected values appear as corrected claims). Optional "
        "model-supplied objective_angles (unlocked once objective is known, never implying an "
        "unprovided offer), commercial bridges (locked unless both objective and user_offer are "
        "known), and claims (fact_ids + text) are validated in code: unlinked or offer-inventing "
        "items are refused and visibly marked. Typed unknowns, conflicts, coverage limits (including "
        "jurisdictions with no register adapter) and a partial flag for real gaps/degradations are "
        "always shown. Returns the Markdown, a chat summary, and the claim map; the brief is also "
        "stored in the ledger."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "episode_id": {"type": "string", "description": "Episode id from episode_open"},
            "objective_angles": {
                "type": "array",
                "description": "Optional non-commercial fact->implication->question conversation angles "
                "anchored to the stated objective and active fact_ids (never imply an unprovided offer)",
                "items": {
                    "type": "object",
                    "properties": {
                        "fact_ids": {"type": "array", "items": {"type": "string"}},
                        "implication": {"type": "string"},
                        "question": {"type": "string"},
                        "alternative": {"type": "string"},
                    },
                    "required": ["fact_ids", "implication", "question"],
                },
            },
            "bridges": {
                "type": "array",
                "description": "Optional commercial offer fact->implication->question bridges; requires "
                "both objective and user_offer, and every fact_id must be an active fact of this episode",
                "items": {
                    "type": "object",
                    "properties": {
                        "fact_ids": {"type": "array", "items": {"type": "string"}},
                        "implication": {"type": "string"},
                        "question": {"type": "string"},
                        "alternative": {"type": "string"},
                    },
                    "required": ["fact_ids", "implication", "question"],
                },
            },
            "claims": {
                "type": "array",
                "description": "Optional additional claims; each must link to active fact ids or it is refused",
                "items": {
                    "type": "object",
                    "properties": {
                        "fact_ids": {"type": "array", "items": {"type": "string"}},
                        "text": {"type": "string"},
                    },
                    "required": ["fact_ids", "text"],
                },
            },
        },
        "required": ["episode_id"],
    },
}
