# business-intel

A [Hermes Agent](https://github.com/NousResearch/hermes-agent) plugin for client homework and business-intelligence preparation. Given a counterpart name or website plus your conversation goal (and an optional offer if preparing for a commercial conversation), `/biz` conducts bounded public-web research, verifies every extracted claim against verbatim source quotes, and delivers a grounded brief in chat and local plugin storage.

## Key behaviors

- **Guided `/biz` workflow:** Type `/biz Acme Ltd` (or supply a domain and objective directly) in Hermes chat; the bundled skill drives intake, entity resolution, discovery, fetching, and brief assembly behind the scenes.
- **No silent identity merging:** Ambiguous counterparts without an unambiguous domain or identifier remain separate candidates until confirmed.
- **Privacy-preserving discovery:** Search queries are generated only from resolved entity fields; your conversation objective and user offer are never included in search queries.
- **Quote-verified extraction and claim linking:** Extracted facts require verbatim substring matches against retrieved text, and brief claims and angles must link to ledger-stored fact IDs.
- **Split gating (no invented offers):** Non-commercial objectives unlock grounded conversation angles immediately while keeping commercial bridges withheld unless you explicitly describe an offer.
- **Explicit partiality and typed unknowns:** Thin areas, blocked pages, unverified sources, and budget limits remain visible rather than being filled from memory.

## Compatibility

- Tested baseline: Hermes Agent `v0.23.1` (`plugin.yaml` manifest v0.4.0).
- Host surfaces used: `ctx.register_tool`, `ctx.register_command`, `ctx.register_skill`, `ctx.llm`, and `plugins.plugin_storage.plugin_db`.
- Python dependencies (declared in `plugin/plugin.yaml`): `trafilatura>=1.12,<3`, `jinja2>=3.1,<4`.

## Installation

Install from the `#plugin` subdirectory using the official Hermes CLI:

```bash
hermes plugins install https://github.com/misterfesk/hermes-business-intel.git#plugin --enable
```

During installation:

1. `BUSINESS_INTEL_SEARCH_BACKEND` â€” Press `Enter` to leave blank for **automatic** mode (recommended), or enter `exa`, `firecrawl`, `searxng`, or `keenable`.
2. `EXA_API_KEY` â€” Optional unless you selected `exa`; leave blank or skip if using automatic zero-key research or another backend.

Verify installation before starting chat:

```bash
hermes plugins list
hermes plugins doctor business-intel
```

If installing from or inspecting a local repository clone, you can also run `hermes plugins validate --json ./plugin` from the clone root.

## Quick start

In Hermes chat, start with the `/biz` command:

```text
/biz Python Software Foundation (python.org)
```

Or include your context directly in a message:

- **Non-sales / research prep:** share the organization or domain and what you want to understand. Objective-aligned questions unlock without inventing an offer.
- **Sales / discovery prep:** share the organization or domain alongside your actual offer so the brief can test conservative, fact-linked commercial angles.

If your research requires changing a saved backend or API key after install, edit your Hermes profile `.env` file and restart Hermes â€” re-running `hermes plugins install` only prompts for environment variables that are not yet saved. Never paste API keys into chat.

## Search, fetch backends, and external data handling

### Default caps (`$0` free-first budget)

Each episode enforces per-episode call limits in code:
- `10` web search calls (`exa_search_calls`)
- `25` page fetch calls (`fetch_calls`)
- `15` structured extraction LLM calls (`llm_extraction_calls`)

When a cap is reached, the brief surfaces `PARTIAL BRIEF` honestly without falling back to unrequested paid APIs.

### Automatic backend routing

- **Search (`BUSINESS_INTEL_SEARCH_BACKEND` blank / `auto`):** Uses `EXA_API_KEY` if set, otherwise Firecrawl (`FIRECRAWL_API_KEY` or `FIRECRAWL_API_URL`), otherwise self-hosted SearXNG (`SEARXNG_URL`), otherwise Keenable's zero-key public search endpoint (`https://api.keenable.ai/v1/search/public`) with Firecrawl's public search endpoint fallback. Setting an explicit backend uses only that backend and surfaces errors instead of silently switching.
- **Fetch (`BUSINESS_INTEL_FETCH_BACKEND` optional: `auto`, `firecrawl`, `trafilatura`, `jina`):** Uses Firecrawl when configured, otherwise built-in direct HTTP + `trafilatura` HTML main-text extraction, with Jina Reader (`https://r.jina.ai/`) as a fallback when direct retrieval fails.
- **Redirect & binary bounds:** Direct HTTP fetching blocks loopback, private, and link-local IP targets across redirects, refuses unsupported binary/non-text MIME types and null bytes prior to model extraction, and caps fetched/provider response reads at 2 MB. Note that the optional public Jina Reader fallback cannot report the target site's final URL or HTTP status after redirects, so redirect checks are weaker on that fallback path than on direct fetches.

### External destinations and local state

Depending on configuration, running an episode sends:
- Counterpart search queries (entity name/domain only â€” never user objectives or offers) to the active search provider (Keenable, Exa, Firecrawl cloud `https://api.firecrawl.dev`, or your self-hosted SearXNG / Firecrawl instance).
- HTTP GET requests directly to public websites discovered for the counterpart (and optionally `https://r.jina.ai/` on fallback).
- Retrieved public page text and structured extraction prompts to the LLM provider configured in Hermes (`ctx.llm`).
- Durable episodes, sources, facts, briefs, user corrections, and outcomes to your profile's local SQLite ledger via Hermes `plugins.plugin_storage.plugin_db` (`~/.hermes/plugin-data/business-intel/`).

## Current scope and honest limits

- **Current focus:** Organization-level research over the public web plus guided conversation briefs via `/biz`.
- **Intentional thin areas:** Individual person research, deep market-extension fields, supplied-file ingestion, and company-register adapters are not bundled in this release and are surfaced explicitly in each brief's coverage limits and typed unknowns.
- **Experimental / community feedback welcome:** While unit/eval checks, manifest validation, and controlled live sessions have been run, interactive TTY `/biz` behavior and multi-case usefulness across diverse client types are still being gathered.

## License

Licensed under the MIT License. See [LICENSE](LICENSE).
