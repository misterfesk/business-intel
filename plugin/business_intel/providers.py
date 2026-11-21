"""User-chosen search/fetch backends.

Backends sit behind the existing SearchAdapter / Fetcher shapes. All HTTP is
stdlib urllib â€” no new dependencies. Keys live below the tool boundary:
adapters read them through an env getter at call time and never surface them
(or config URLs, or provider response bodies) in results or errors.

Charging protocol (plan R2): pre-flight unavailability is free (attempts=0);
any real HTTP attempt charges 1 (an empty result list is a successful attempt
and stops the chain); fall-through inside ``auto`` only after throttle/
transient failures; a rejected keyed credential stops the chain; at most 2
charged attempts per tool invocation, truncated by the caller's allowance.
"""

from __future__ import annotations

import json as jsonlib
import urllib.error
import urllib.parse
import urllib.request

from .discovery import (
    MAX_RESULTS,
    SearchAdapterError,
    SearchAdapterUnavailable,
    SearchCandidate,
    SearchResults,
    adapter_attempts,
    call_search_adapter,
    is_fallthrough_eligible,
    is_keyed_auth_failure,
)
from .fetch_extract import (
    MAX_FETCH_BYTES,
    MAX_PROVIDER_RESPONSE_BYTES,
    FetchError,
    FetchPolicyError,
    FetchResult,
    HttpFetcher,
    ResponseTooLargeError,
    extract_main_text,
    is_unsupported_content_type,
    read_bounded_bytes,
    require_fetch_url,
)
from .resolve import normalize_domain

FIRECRAWL_CLOUD_URL = "https://api.firecrawl.dev"
KEENABLE_PUBLIC_URL = "https://api.keenable.ai/v1/search/public"
JINA_READER_PREFIX = "https://r.jina.ai/"
SEARCH_BACKENDS = ("exa", "firecrawl", "searxng", "keenable")
FETCH_BACKENDS = ("firecrawl", "trafilatura", "jina")
MAX_CHARGED_ATTEMPTS = 2


def _env(env_getter, name: str) -> str | None:
    if env_getter is None:
        return None
    try:
        value = env_getter(name)
    except Exception:
        return None
    if value is None:
        return None
    value = str(value).strip()
    return value or None


def validate_config_url(raw) -> str | None:
    """Normalised self-host base URL, or None when unusable.

    Trusted as a destination only: http/https, a host, and no embedded
    userinfo (credentials in a URL would leak into logs and errors)."""
    if not raw or not isinstance(raw, str):
        return None
    value = raw.strip()
    if not value or any(ch.isspace() for ch in value):
        return None
    parsed = urllib.parse.urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        return None
    try:
        _port = parsed.port
    except ValueError:
        return None
    return value.rstrip("/")


def _is_official_firecrawl_cloud(base: str) -> bool:
    return (urllib.parse.urlparse(base).hostname or "").lower() == "api.firecrawl.dev"


# -- HTTP transports (injectable; messages never echo bodies or config URLs) ----


def _post_json(url, payload, headers, timeout):
    request = urllib.request.Request(
        url, data=jsonlib.dumps(payload).encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = read_bounded_bytes(response, MAX_PROVIDER_RESPONSE_BYTES)
            return response.status, jsonlib.loads(raw.decode("utf-8", errors="replace"))
    except ResponseTooLargeError as exc:
        raise SearchAdapterError(
            "web search response exceeded size limit", keyed_auth_failure=False) from exc
    except urllib.error.HTTPError as exc:
        raise SearchAdapterError(
            f"web search failed with HTTP {exc.code}", status_code=exc.code) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise SearchAdapterError(f"web search request failed: {type(exc).__name__}") from exc
    except ValueError as exc:
        raise SearchAdapterError("web search returned an unreadable response") from exc


def _get_json(url, headers, timeout):
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = read_bounded_bytes(response, MAX_PROVIDER_RESPONSE_BYTES)
            return response.status, jsonlib.loads(raw.decode("utf-8", errors="replace"))
    except ResponseTooLargeError as exc:
        raise SearchAdapterError(
            "web search response exceeded size limit", keyed_auth_failure=False) from exc
    except urllib.error.HTTPError as exc:
        raise SearchAdapterError(
            f"web search failed with HTTP {exc.code}", status_code=exc.code) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise SearchAdapterError(f"web search request failed: {type(exc).__name__}") from exc
    except ValueError as exc:
        raise SearchAdapterError("web search returned an unreadable response") from exc


def _post_json_fetch(url, payload, headers, timeout):
    request = urllib.request.Request(
        url, data=jsonlib.dumps(payload).encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = read_bounded_bytes(response, MAX_PROVIDER_RESPONSE_BYTES)
            return response.status, jsonlib.loads(raw.decode("utf-8", errors="replace"))
    except ResponseTooLargeError as exc:
        raise FetchError("fetch failed: response exceeded size limit") from exc
    except urllib.error.HTTPError as exc:
        raise FetchError(f"fetch failed with HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise FetchError(f"fetch failed: {type(exc).__name__}") from exc
    except ValueError as exc:
        raise FetchError("fetch failed: unreadable response") from exc


def _get_text_fetch(url, headers, timeout):
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            ct = response.headers.get_content_type() if getattr(response, "headers", None) else ""
            if is_unsupported_content_type(ct):
                raise FetchError(f"fetch failed: unsupported binary content type ({ct})")
            raw = read_bounded_bytes(response, MAX_FETCH_BYTES)
            return response.status, raw.decode("utf-8", errors="replace")
    except ResponseTooLargeError as exc:
        raise FetchError("fetch failed: response exceeded size limit") from exc
    except urllib.error.HTTPError as exc:
        body = exc.read(65536).decode("utf-8", errors="replace") if exc.fp else ""
        return exc.code, body
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise FetchError(f"fetch failed: {type(exc).__name__}") from exc


def _raise_for_search_status(status, *, keyed: bool):
    if status in (401, 403) and keyed:
        raise SearchAdapterError(
            "the saved search key was not accepted", status_code=status, keyed_auth_failure=True)
    raise SearchAdapterError(
        f"web search failed with HTTP {status}", status_code=status, keyed_auth_failure=False)


def _candidate(url, title, *, origin, publisher=None, published_date=None):
    clean_url = url.strip() if isinstance(url, str) else ""
    if not clean_url:
        return None
    default_pub = normalize_domain(clean_url)
    if not default_pub:
        return None
    clean_title = title if isinstance(title, str) else None
    clean_pub = publisher if isinstance(publisher, str) else None
    clean_date = published_date if isinstance(published_date, str) else None
    return SearchCandidate(
        url=clean_url, title=clean_title, publisher=clean_pub or default_pub,
        published_date=clean_date, origin=origin)


# -- search adapters --------------------------------------------------------------


class FirecrawlSearchAdapter:
    """Firecrawl search: keyed cloud, self-hosted, or (only when explicitly
    selected) keyless cloud. The API key is sent only to the official cloud
    host, never to a custom API URL."""

    id = "firecrawl"

    def __init__(self, env_getter=None, *, http_post=None, timeout: float = 15.0,
                 explicit_keyless: bool = False):
        self._env_getter = env_getter
        self._http_post = http_post or _post_json
        self._timeout = timeout
        self._explicit_keyless = explicit_keyless
        self.provider_warning: str | None = None

    def _config(self):
        """(base_url, api_key_or_None, keyed) or raise pre-flight unavailable."""
        api_url = _env(self._env_getter, "FIRECRAWL_API_URL")
        if api_url:
            base = validate_config_url(api_url)
            if base is None:
                raise SearchAdapterUnavailable(
                    "web search is not set up yet: the configured search service "
                    "address is not usable")
            return base, None, False  # key never follows a custom URL
        api_key = _env(self._env_getter, "FIRECRAWL_API_KEY")
        if api_key:
            return FIRECRAWL_CLOUD_URL, api_key, True
        if self._explicit_keyless:
            return FIRECRAWL_CLOUD_URL, None, False
        raise SearchAdapterUnavailable("web search is not set up yet: no search key")

    def search(self, query: str, *, num_results: int = 5, max_attempts: int | None = None):
        if max_attempts is not None and max_attempts <= 0:
            raise SearchAdapterUnavailable("web search is not set up yet")
        base, api_key, keyed = self._config()
        headers = {"content-type": "application/json"}
        if api_key and _is_official_firecrawl_cloud(base):
            headers["Authorization"] = f"Bearer {api_key}"
        limit = max(1, min(num_results, MAX_RESULTS))
        try:
            status, payload = self._http_post(
                f"{base}/v2/search", {"query": query, "limit": limit}, headers, self._timeout)
        except SearchAdapterError as exc:
            exc.attempts = 1
            if exc.keyed_auth_failure is None:
                exc.keyed_auth_failure = bool(keyed and exc.status_code in (401, 403))
            raise
        if status >= 400:
            _raise_for_search_status(status, keyed=keyed)
        if not isinstance(payload, (dict, list)):
            raise SearchAdapterError(
                "web search returned an unreadable response", keyed_auth_failure=False)
        if isinstance(payload, dict) and payload.get("success") is False:
            # Never echo the provider's error text (it can carry detail).
            raise SearchAdapterError(
                "web search failed", keyed_auth_failure=False, fallthrough_eligible=True)
        return SearchResults(_firecrawl_candidates(payload)[:limit], attempts=1)


def _firecrawl_rows(payload) -> list:
    if isinstance(payload, list):
        return payload
    if not isinstance(payload, dict):
        raise SearchAdapterError("web search returned an unreadable response", keyed_auth_failure=False)
    if "data" in payload and payload["data"] is not None:
        data = payload["data"]
        if isinstance(data, list):
            return data
        if not isinstance(data, dict):
            raise SearchAdapterError("web search returned an unreadable response", keyed_auth_failure=False)
        for key in ("web", "results"):
            if key in data and data[key] is not None:
                if not isinstance(data[key], list):
                    raise SearchAdapterError(
                        "web search returned an unreadable response", keyed_auth_failure=False)
                return data[key]
    for key in ("web", "results"):
        if key in payload and payload[key] is not None:
            if not isinstance(payload[key], list):
                raise SearchAdapterError("web search returned an unreadable response", keyed_auth_failure=False)
            return payload[key]
    return []


def _firecrawl_candidates(payload) -> list[SearchCandidate]:
    rows = _firecrawl_rows(payload)
    candidates = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        candidate = _candidate(
            item.get("url") or item.get("link"), item.get("title"), origin="firecrawl")
        if candidate is not None:
            candidates.append(candidate)
    return candidates


class SearXNGSearchAdapter:
    """SearXNG search via a user-hosted instance (``/search?format=json``)."""

    id = "searxng"

    def __init__(self, env_getter=None, *, http_get=None, timeout: float = 15.0):
        self._env_getter = env_getter
        self._http_get = http_get or _get_json
        self._timeout = timeout
        self.provider_warning: str | None = None

    def search(self, query: str, *, num_results: int = 5, max_attempts: int | None = None):
        if max_attempts is not None and max_attempts <= 0:
            raise SearchAdapterUnavailable("web search is not set up yet")
        base = validate_config_url(_env(self._env_getter, "SEARXNG_URL"))
        if base is None:
            raise SearchAdapterUnavailable(
                "web search is not set up yet: no search service address is configured")
        url = f"{base}/search?{urllib.parse.urlencode({'q': query, 'format': 'json', 'pageno': 1})}"
        try:
            status, payload = self._http_get(url, {"Accept": "application/json"}, self._timeout)
        except SearchAdapterError as exc:
            exc.attempts = 1
            if exc.keyed_auth_failure is None:
                exc.keyed_auth_failure = False
            raise
        if status == 403:
            # SearXNG's default disables JSON; diagnosable without echoing the URL.
            raise SearchAdapterError(
                "web search failed: the configured search service refused the request "
                "(HTTP 403); JSON search results may not be enabled on it",
                status_code=403, keyed_auth_failure=False)
        if status >= 400:
            _raise_for_search_status(status, keyed=False)
        if not isinstance(payload, dict):
            raise SearchAdapterError(
                "web search returned an unreadable response",
                keyed_auth_failure=False)
        rows = payload.get("results", [])
        if not isinstance(rows, list):
            raise SearchAdapterError(
                "web search returned an unreadable response",
                keyed_auth_failure=False)

        def _score(row):
            try:
                return float(row.get("score") or 0)
            except (TypeError, ValueError, AttributeError):
                return 0.0

        candidates = []
        for item in sorted(rows, key=_score, reverse=True):
            if not isinstance(item, dict):
                continue
            candidate = _candidate(item.get("url"), item.get("title"), origin="searxng")
            if candidate is not None:
                candidates.append(candidate)
        return SearchResults(candidates[: max(1, min(num_results, MAX_RESULTS))], attempts=1)


class KeenableSearchAdapter:
    """Keenable public keyless search (zero-setup floor of the auto chain)."""

    id = "keenable"

    def __init__(self, *, http_post=None, timeout: float = 15.0):
        self._http_post = http_post or _post_json
        self._timeout = timeout
        self.provider_warning: str | None = None

    def search(self, query: str, *, num_results: int = 5, max_attempts: int | None = None):
        if max_attempts is not None and max_attempts <= 0:
            raise SearchAdapterUnavailable("web search is not set up yet")
        headers = {"X-Keenable-Title": "business-intel", "content-type": "application/json"}
        try:
            status, payload = self._http_post(
                KEENABLE_PUBLIC_URL,
                {"query": query, "max_results": max(1, min(num_results, MAX_RESULTS))},
                headers, self._timeout)
        except SearchAdapterError as exc:
            exc.attempts = 1
            if exc.keyed_auth_failure is None:
                exc.keyed_auth_failure = False
            raise
        if status >= 400:
            _raise_for_search_status(status, keyed=False)
        if not isinstance(payload, dict):
            raise SearchAdapterError(
                "web search returned an unreadable response",
                keyed_auth_failure=False)
        rows = payload.get("results", [])
        if not isinstance(rows, list):
            raise SearchAdapterError(
                "web search returned an unreadable response",
                keyed_auth_failure=False)
        candidates = []
        for item in rows:
            if not isinstance(item, dict):
                continue
            candidate = _candidate(item.get("url"), item.get("title"), origin="keenable")
            if candidate is not None:
                candidates.append(candidate)
        limit = max(1, min(num_results, MAX_RESULTS))
        return SearchResults(candidates[:limit], attempts=1)


class AutoSearchAdapter:
    """The ``auto`` chain: configured backends first, keyless floor last.

    Fall-through exists only here; an explicit choice is a single adapter."""

    id = "auto"

    def __init__(self, adapters, *, provider_warning: str | None = None):
        self.adapters = list(adapters)
        self.provider_warning = provider_warning

    def search(self, query: str, *, num_results: int = 5, max_attempts: int | None = None):
        allowance = MAX_CHARGED_ATTEMPTS if max_attempts is None else max_attempts
        if allowance <= 0:
            raise SearchAdapterUnavailable("web search is not set up yet")
        charged = 0
        last_error: Exception | None = None
        for adapter in self.adapters:
            try:
                found = call_search_adapter(
                    adapter, query, num_results=num_results,
                    max_attempts=allowance - charged)
            except SearchAdapterUnavailable as exc:
                charged += adapter_attempts(exc, 0)
                continue
            except Exception as exc:
                charged += max(1, adapter_attempts(exc, 1))
                last_error = exc
                try:
                    exc.attempts = charged
                except Exception:
                    pass
                if is_keyed_auth_failure(exc):
                    raise  # never mask a bad saved key by falling through
                if charged >= allowance or not is_fallthrough_eligible(exc):
                    raise
                continue
            charged += adapter_attempts(found, 1)
            return SearchResults(found, attempts=charged)
        if last_error is not None:
            raise last_error
        raise SearchAdapterUnavailable("web search is not set up yet")


# -- fetchers ---------------------------------------------------------------------


class FirecrawlFetcher:
    """Firecrawl scrape with locally checked targets and reported metadata.

    Final URL/status are provider reports; remote DNS/redirects are unverified.
    """

    id = "firecrawl"

    def __init__(self, env_getter=None, *, http_post=None, timeout: float = 30.0,
                 explicit_keyless: bool = False):
        self._env_getter = env_getter
        self._http_post = http_post or _post_json_fetch
        self._timeout = timeout
        self._explicit_keyless = explicit_keyless
        self.provider_warning: str | None = None

    def _config(self):
        api_url = _env(self._env_getter, "FIRECRAWL_API_URL")
        if api_url:
            base = validate_config_url(api_url)
            if base is None:
                raise FetchError("fetch failed: the configured fetch service address is not usable")
            return base, None
        api_key = _env(self._env_getter, "FIRECRAWL_API_KEY")
        if api_key:
            return FIRECRAWL_CLOUD_URL, api_key
        if self._explicit_keyless:
            return FIRECRAWL_CLOUD_URL, None
        raise FetchError("fetch failed: web fetch is not set up")

    def fetch(self, url: str) -> FetchResult:
        require_fetch_url(url, resolve_dns=True)
        base, api_key = self._config()
        headers = {"content-type": "application/json"}
        if api_key and _is_official_firecrawl_cloud(base):
            headers["Authorization"] = f"Bearer {api_key}"
        try:
            status, payload = self._http_post(
                f"{base}/v2/scrape", {"url": url, "formats": ["markdown"]}, headers, self._timeout)
        except SearchAdapterError as exc:  # an injected search transport
            raise FetchError(f"fetch failed with HTTP {exc.status_code}") from exc
        if status >= 400:
            raise FetchError(f"fetch failed with HTTP {status}")
        if not isinstance(payload, dict):
            raise FetchError("fetch failed: unreadable response")
        if payload.get("success") is False:
            raise FetchError("fetch failed: the fetch service reported a failure")
        data = payload.get("data")
        if not isinstance(data, dict):
            data = payload
        metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
        final_url = metadata.get("url") or metadata.get("sourceURL") or metadata.get("source_url")
        if not final_url:
            raise FetchError("fetch failed: the fetch service returned no final URL")
        require_fetch_url(str(final_url))
        raw_status = metadata.get("statusCode", metadata.get("status_code"))
        try:
            status_code = int(raw_status) if raw_status is not None else int(status or 200)
        except (TypeError, ValueError):
            status_code = int(status or 200)
        markdown = data.get("markdown") if isinstance(data.get("markdown"), str) else ""
        return FetchResult(
            status_code=status_code, final_url=str(final_url),
            content_type="text/markdown", body=markdown,
            extractor="firecrawl")


class JinaReaderFetcher:
    """Jina Reader extract; remote DNS and final redirect URL are unverified."""

    id = "jina"

    def __init__(self, *, http_get_text=None, timeout: float = 30.0):
        self._http_get_text = http_get_text or _get_text_fetch
        self._timeout = timeout
        self.provider_warning: str | None = None

    def fetch(self, url: str) -> FetchResult:
        require_fetch_url(url, resolve_dns=True)
        status, text = self._http_get_text(
            f"{JINA_READER_PREFIX}{url}", {"Accept": "text/plain"}, self._timeout)
        return FetchResult(
            status_code=int(status or 200), final_url=url,
            content_type="text/markdown", body=text or "", extractor="jina_reader")


class CompositeFetcher:
    """Auto fetch chain: at most 2 fetcher attempts per ``source_fetch``.

    Ordinary failures (exception or HTTP >= 400) and empty extraction fall
    through while attempts remain. Policy refusal is terminal, including
    refusal of a reported final URL before status/content fallback."""

    id = "composite"

    def __init__(self, fetchers, *, provider_warning: str | None = None):
        self.fetchers = list(fetchers)
        self.provider_warning = provider_warning

    @staticmethod
    def _has_text(result: FetchResult) -> bool:
        if "\x00" in (result.body or "") or is_unsupported_content_type(result.content_type):
            return False
        if getattr(result, "extractor", None):
            return bool((result.body or "").strip())
        text, _label = extract_main_text(
            result.body or "", content_type=result.content_type or "text/html",
            url=result.final_url or "")
        return bool(text.strip())

    def fetch(self, url: str) -> FetchResult:
        require_fetch_url(url)
        attempts = 0
        last_result: FetchResult | None = None
        last_error: Exception | None = None
        for fetcher in self.fetchers:
            if attempts >= 2:
                break
            attempts += 1
            try:
                result = fetcher.fetch(url)
            except FetchPolicyError:
                raise
            except Exception as exc:
                last_error = exc
                continue
            require_fetch_url(result.final_url)
            last_result = result
            if result.status_code < 400 and (
                is_unsupported_content_type(result.content_type) or "\x00" in (result.body or "")
            ):
                # Terminal unsupported binary/non-text response from the origin:
                # do not fall through and mask it with a remote-reader error.
                return result
            if result.status_code < 400 and self._has_text(result):
                return result
            # Failure or empty: fall through while attempts/fetchers remain.
        if last_result is not None:
            return last_result
        if last_error is not None:
            raise last_error
        raise FetchError("fetch failed: no fetcher is configured")


# -- factories ----------------------------------------------------------------------


def build_search_adapter(env_getter, *, http_post=None, http_get=None):
    """Search adapter for the user's choice (default ``auto``).

    An invalid ``BUSINESS_INTEL_SEARCH_BACKEND`` degrades to ``auto`` with a
    one-time ``provider_warning`` for the first search envelope."""
    raw = _env(env_getter, "BUSINESS_INTEL_SEARCH_BACKEND")
    backend = (raw or "auto").lower()
    warning = None
    if backend not in ("auto", *SEARCH_BACKENDS):
        warning = (
            "The saved web search method setting was not recognised; "
            "using automatic search instead.")
        backend = "auto"

    if backend == "exa":
        from .discovery import ExaSearchAdapter

        adapter = ExaSearchAdapter(
            secret_getter=lambda: _env(env_getter, "EXA_API_KEY"), http_post=http_post)
    elif backend == "firecrawl":
        adapter = FirecrawlSearchAdapter(env_getter, http_post=http_post, explicit_keyless=True)
    elif backend == "searxng":
        adapter = SearXNGSearchAdapter(env_getter, http_get=http_get)
    elif backend == "keenable":
        adapter = KeenableSearchAdapter(http_post=http_post)
    else:
        from .discovery import ExaSearchAdapter

        chain = []
        if _env(env_getter, "EXA_API_KEY"):
            chain.append(ExaSearchAdapter(
                secret_getter=lambda: _env(env_getter, "EXA_API_KEY"), http_post=http_post))
        if _env(env_getter, "FIRECRAWL_API_KEY") or _env(env_getter, "FIRECRAWL_API_URL"):
            chain.append(FirecrawlSearchAdapter(env_getter, http_post=http_post))
        if _env(env_getter, "SEARXNG_URL"):
            chain.append(SearXNGSearchAdapter(env_getter, http_get=http_get))
        chain.append(KeenableSearchAdapter(http_post=http_post))
        # Second keyless attempt only, reached only if Keenable fails with a
        # throttle/refusal shape (it works on clean IPs).
        chain.append(FirecrawlSearchAdapter(
            env_getter, http_post=http_post, explicit_keyless=True))
        adapter = AutoSearchAdapter(chain)
    adapter.provider_warning = warning
    return adapter


def build_fetcher(env_getter, *, http_post=None, http_get_text=None):
    """Fetcher for the user's choice (default ``auto`` composite)."""
    raw = _env(env_getter, "BUSINESS_INTEL_FETCH_BACKEND")
    backend = (raw or "auto").lower()
    warning = None
    if backend not in ("auto", *FETCH_BACKENDS):
        warning = (
            "The saved web fetch method setting was not recognised; "
            "using automatic fetch instead.")
        backend = "auto"

    if backend == "firecrawl":
        fetcher = FirecrawlFetcher(env_getter, http_post=http_post, explicit_keyless=True)
    elif backend == "trafilatura":
        fetcher = HttpFetcher()
    elif backend == "jina":
        fetcher = JinaReaderFetcher(http_get_text=http_get_text)
    else:
        chain = []
        if _env(env_getter, "FIRECRAWL_API_KEY") or _env(env_getter, "FIRECRAWL_API_URL"):
            chain.append(FirecrawlFetcher(env_getter, http_post=http_post))
        chain.append(HttpFetcher())
        chain.append(JinaReaderFetcher(http_get_text=http_get_text))
        fetcher = CompositeFetcher(chain)
    fetcher.provider_warning = warning
    return fetcher
