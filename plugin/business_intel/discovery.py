"""Source discovery: web search behind a search-adapter interface (M3).

Discovery returns candidate source refs only â€” never facts. Query terms come
only from the resolved-entity record via the query builder; free model text
(and objective/offer/supplied text in particular) never enters an external
query. Provider keys are read by plugin code below the tool boundary and are
absent from tool schemas, prompts, results, and errors.
"""

from __future__ import annotations

import inspect
import json as jsonlib
import urllib.error
import urllib.request
from dataclasses import dataclass

from .budget import budget_remaining
from .command import KEY_REJECTED_GUIDANCE, SETUP_GUIDANCE, SETUP_NEXT_STEP
from .envelope import envelope, error, validate_args
from .fetch_extract import MAX_PROVIDER_RESPONSE_BYTES, ResponseTooLargeError, read_bounded_bytes
from .resolve import normalize_domain
from .security import runtime_secret_values, scrub_text

EXA_SEARCH_URL = "https://api.exa.ai/search"
MAX_RESULTS = 10


class SearchAdapterUnavailable(Exception):
    """Adapter cannot run (e.g. missing key). Typed inaccessible, not a crash.

    Pre-flight only: no external attempt was made, so ``attempts`` is 0 and
    nothing is charged; an automatic chain may fall through without limit."""

    def __init__(self, message: str = "", *, attempts: int = 0):
        super().__init__(message)
        self.attempts = attempts


class SearchAdapterError(Exception):
    """Adapter ran and failed. Message must already be secret-free.

    ``attempts`` carries the charged external attempts out of the call.
    ``keyed_auth_failure`` is True when a saved key was rejected (the chain
    must stop into setup guidance), False when the failure is anonymous, and
    None when the adapter did not say (legacy doubles: status decides)."""

    def __init__(
        self, message: str, *, status_code: int | None = None, attempts: int = 1,
        keyed_auth_failure: bool | None = None, fallthrough_eligible: bool | None = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.attempts = attempts
        self.keyed_auth_failure = keyed_auth_failure
        self.fallthrough_eligible = fallthrough_eligible


class SearchResults(list):
    """Candidate list carrying the charged attempt count out of a search call."""

    def __init__(self, candidates=(), *, attempts: int = 1):
        super().__init__(candidates)
        self.attempts = attempts


def adapter_attempts(value, default: int) -> int:
    attempts = getattr(value, "attempts", None)
    if isinstance(attempts, bool) or not isinstance(attempts, int) or attempts < 0:
        return default
    return attempts


def is_keyed_auth_failure(exc) -> bool:
    flag = getattr(exc, "keyed_auth_failure", None)
    if flag is not None:
        return bool(flag)
    return getattr(exc, "status_code", None) in (401, 403)


def is_fallthrough_eligible(exc) -> bool:
    flag = getattr(exc, "fallthrough_eligible", None)
    if flag is not None:
        return bool(flag)
    status = getattr(exc, "status_code", None)
    return status is None or status in (401, 402, 403, 429) or status >= 500


def call_search_adapter(adapter, query: str, *, num_results: int, max_attempts: int):
    """Call an adapter, passing the attempt allowance only if it accepts one
    (older test doubles keep the original two-argument shape)."""
    try:
        params = inspect.signature(adapter.search).parameters
    except (TypeError, ValueError):
        params = {}
    if "max_attempts" in params or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
    ):
        return adapter.search(query, num_results=num_results, max_attempts=max_attempts)
    return adapter.search(query, num_results=num_results)


def take_provider_warning(adapter) -> str | None:
    """Consume an adapter's one-time provider warning (factory-set), if any."""
    warning = getattr(adapter, "provider_warning", None)
    if warning:
        try:
            adapter.provider_warning = None
        except Exception:
            pass
        return str(warning)
    return None


@dataclass
class SearchCandidate:
    url: str
    title: str | None = None
    publisher: str | None = None
    published_date: str | None = None
    origin: str = "exa"

    def as_dict(self) -> dict:
        return {
            "url": self.url,
            "title": self.title,
            "publisher": self.publisher,
            "published_date": self.published_date,
            "origin": self.origin,
        }


def build_discovery_query(entity: dict, discovery_class: str = "web") -> str:
    """Leakage-safe query (P36): terms only from the resolved-entity record."""
    terms = [(entity.get("canonical_label") or "").strip()]
    if entity.get("domain"):
        terms.append(entity["domain"])
    if entity.get("jurisdiction"):
        terms.append(entity["jurisdiction"])
    if discovery_class == "news":
        terms.append("news")
    query = " ".join(t for t in terms if t).strip()
    if not query:
        raise ValueError("resolved entity has no usable query terms")
    return query


def _default_http_post(url: str, payload: dict, headers: dict, timeout: float):
    request = urllib.request.Request(
        url,
        data=jsonlib.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = read_bounded_bytes(response, MAX_PROVIDER_RESPONSE_BYTES)
            return response.status, jsonlib.loads(raw.decode("utf-8", errors="replace"))
    except ResponseTooLargeError as exc:
        raise SearchAdapterError("web search response exceeded size limit", keyed_auth_failure=False) from exc
    except urllib.error.HTTPError as exc:
        # Never surface the provider response body: it is jargon at best.
        raise SearchAdapterError(
            f"web search failed with HTTP {exc.code}", status_code=exc.code
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise SearchAdapterError(f"web search request failed: {type(exc).__name__}") from exc
    except ValueError as exc:
        raise SearchAdapterError(
            "web search returned an unreadable response", keyed_auth_failure=False
        ) from exc


class ExaSearchAdapter:
    """Free-tier Exa search. The per-episode cap is enforced by the caller
    against the budget ledger before every call; there is no paid fallback."""

    id = "exa"

    def __init__(self, *, secret_getter, http_post=None, timeout: float = 15.0):
        self._secret_getter = secret_getter
        self._http_post = http_post or _default_http_post
        self._timeout = timeout

    def search(self, query: str, *, num_results: int = 5, max_attempts: int | None = None):
        if max_attempts is not None and max_attempts <= 0:
            raise SearchAdapterUnavailable("web search is not set up yet: no search key")
        key = self._secret_getter()
        if not key:
            raise SearchAdapterUnavailable("web search is not set up yet: no search key")
        try:
            status, payload = self._http_post(
                EXA_SEARCH_URL,
                {"query": query, "type": "auto", "numResults": max(1, min(num_results, MAX_RESULTS))},
                {"x-api-key": key, "content-type": "application/json"},
                self._timeout,
            )
        except SearchAdapterError as exc:
            exc.attempts = 1
            if exc.status_code in (401, 403):
                exc.keyed_auth_failure = True
            raise
        if status in (401, 403):
            raise SearchAdapterError(
                "the saved search key was not accepted", status_code=status, keyed_auth_failure=True)
        if status >= 400:
            raise SearchAdapterError(f"web search failed with HTTP {status}", status_code=status)
        if not isinstance(payload, dict):
            raise SearchAdapterError(
                "web search returned an unreadable response", keyed_auth_failure=False
            )
        rows = payload.get("results", [])
        if not isinstance(rows, list):
            raise SearchAdapterError(
                "web search returned an unreadable response", keyed_auth_failure=False
            )
        candidates = []
        for item in rows:
            if not isinstance(item, dict):
                continue
            raw_url = item.get("url")
            url = raw_url.strip() if isinstance(raw_url, str) else ""
            if not url:
                continue
            default_pub = normalize_domain(url)
            if not default_pub:
                continue
            title = item.get("title") if isinstance(item.get("title"), str) else None
            author = item.get("author") if isinstance(item.get("author"), str) else None
            pub_date = item.get("publishedDate") if isinstance(item.get("publishedDate"), str) else None
            candidates.append(
                SearchCandidate(
                    url=url,
                    title=title,
                    publisher=author or default_pub,
                    published_date=pub_date,
                    origin="exa",
                )
            )
        return SearchResults(candidates, attempts=1)


class FakeSearchAdapter:
    """Test double behind the search interface; records queries it receives."""

    id = "fake-search"

    def __init__(self, candidates=(), *, error: Exception | None = None):
        self._candidates = list(candidates)
        self._error = error
        self.queries: list[str] = []
        self.provider_warning: str | None = None

    def search(self, query: str, *, num_results: int = 5, max_attempts: int | None = None):
        self.queries.append(query)
        if self._error is not None:
            raise self._error
        return SearchResults(list(self._candidates)[:num_results], attempts=1)


def sources_discover(ledger, args: dict, *, search_adapter=None, **_context) -> dict:
    # Any free-text query from the model is rejected by design (P36): the
    # schema declares no query parameter, and one supplied anyway is refused.
    invalid = validate_args(
        args,
        SOURCES_DISCOVER_SCHEMA,
        forbidden_messages={
            "query": "free-text queries are not accepted; queries are built from the resolved entity record only"
        },
    )
    if invalid:
        return invalid
    episode_id = (args.get("episode_id") or "").strip()
    if not episode_id:
        return error("validation_error", "episode_id is required")
    episode = ledger.get_episode(episode_id)
    if episode is None:
        return error("episode_not_found", f"no episode with id {episode_id}", absence_state="unknown")
    discovery_class = args.get("discovery_class") or "web"
    limit = args.get("limit", 5)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_RESULTS:
        return error("validation_error", f"limit must be an integer between 1 and {MAX_RESULTS}")
    entity = ledger.resolved_entity(episode_id)
    if entity is None:
        return error(
            "counterpart_unresolved",
            "resolve the counterpart before discovery; discovery needs the resolved entity record",
            absence_state="unknown",
        )
    warning = take_provider_warning(search_adapter) if search_adapter is not None else None
    warn = {"provider_warning": warning} if warning else {}
    remaining = budget_remaining(ledger, episode, "exa_search_calls")
    if remaining <= 0:
        return envelope(
            "budget_exhausted", episode_id=episode_id, entity_id=entity["id"],
            candidates=[], facts_created=0, partial=True,
            note="Search budget for this episode is exhausted; discovery was not run. "
            "This is a visibly partial state, and no paid fallback was used.",
            cost={"exa_search_calls": 0}, **warn,
        )
    if search_adapter is None:
        return error(
            "adapter_unavailable", "web search is not set up yet", absence_state="inaccessible",
            setup_needed=True, user_guidance=SETUP_GUIDANCE, next_step=SETUP_NEXT_STEP, **warn,
        )
    query = build_discovery_query(entity, discovery_class)
    # Per-attempt charging: at most 2 charged attempts per
    # invocation, truncated to the remaining episode budget.
    allowance = min(2, remaining)
    try:
        found = call_search_adapter(search_adapter, query, num_results=limit, max_attempts=allowance)
    except SearchAdapterUnavailable as exc:
        # Pre-flight (e.g. no key): no external call, nothing to charge.
        attempts = adapter_attempts(exc, 0)
        if attempts:
            ledger.charge_budget(episode_id, "exa_search", amount=attempts)
        ledger.add_absence(
            episode_id=episode_id, entity_id=entity["id"], field_key="source_discovery",
            absence_state="inaccessible", ring="organisation", queries_used=[query],
        )
        fields = {}
        if attempts:
            fields["cost"] = {"exa_search_calls": attempts}
        return error(
            "adapter_unavailable", "web search is not set up yet", absence_state="inaccessible",
            setup_needed=True, user_guidance=SETUP_GUIDANCE, next_step=SETUP_NEXT_STEP,
            **fields, **warn,
        )
    except Exception as exc:
        # Every attempted external call is charged (P38), including failures;
        # otherwise a rate-limited adapter could be retried without limit.
        attempts = max(1, adapter_attempts(exc, 1))
        ledger.charge_budget(episode_id, "exa_search", amount=attempts)
        status_code = getattr(exc, "status_code", None)
        state = "inaccessible" if status_code in (401, 403, 429) or "429" in str(exc) else "unknown"
        existing = ledger.episode_absences(episode_id)
        if not any(
            a["field_key"] == "source_discovery" and a["absence_state"] == state for a in existing
        ):
            ledger.add_absence(
                episode_id=episode_id, entity_id=entity["id"], field_key="source_discovery",
                absence_state=state, ring="organisation", queries_used=[query],
            )
        extra = {}
        message = scrub_text(f"{type(exc).__name__}: {exc}", secret_values=runtime_secret_values())
        if is_keyed_auth_failure(exc):
            message = "the saved search key was not accepted"
            extra = {
                "setup_needed": True,
                "user_guidance": KEY_REJECTED_GUIDANCE,
                "next_step": SETUP_NEXT_STEP,
            }
        return error(
            "adapter_error", message, absence_state=state,
            cost={"exa_search_calls": attempts}, **extra, **warn,
        )
    attempts = adapter_attempts(found, 1)
    if attempts:
        ledger.charge_budget(episode_id, "exa_search", amount=attempts)
    candidates = []
    for candidate in found:
        item = candidate.as_dict() if hasattr(candidate, "as_dict") else dict(candidate)
        source = ledger.add_source(
            episode_id=episode_id, url=item["url"], publisher=item.get("publisher"),
            origin=item.get("origin") or "exa",
        )
        candidates.append({**item, "source_id": source["id"]})
    if not candidates:
        existing = ledger.episode_absences(episode_id)
        if not any(
            a["field_key"] == "source_discovery" and a["absence_state"] == "not found" for a in existing
        ):
            ledger.add_absence(
                episode_id=episode_id, entity_id=entity["id"], field_key="source_discovery",
                absence_state="not found", ring="organisation", queries_used=[query],
            )
    return envelope(
        "ok", episode_id=episode_id, entity_id=entity["id"], discovery_class=discovery_class,
        query_used=query, candidates=candidates, facts_created=0,
        absence_state=None if candidates else "not found",
        note="Candidates only â€” no facts exist until source_fetch verifies quotes.",
        cost={"exa_search_calls": attempts}, **warn,
    )


SOURCES_DISCOVER_SCHEMA = {
    "name": "sources_discover",
    "description": (
        "Discover candidate sources for the episode's resolved counterpart (web or news). "
        "Returns candidate URLs only, never facts. The search query is built by code from the "
        "resolved entity record; do not supply query text. Each call charges the episode's "
        "search budget; when it is exhausted this returns budget_exhausted instead of searching."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "episode_id": {"type": "string", "description": "Episode id from episode_open"},
            "discovery_class": {
                "type": "string", "enum": ["web", "news"],
                "description": "Discovery class (default web)",
            },
            "limit": {"type": "integer", "description": "Maximum candidates (1-10, default 5)"},
        },
        "required": ["episode_id"],
    },
}
