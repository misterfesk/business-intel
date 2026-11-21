# Business-intel Hermes plugin

Hermes Agent plugin for client homework and business-intelligence reporting
(within active phase **Build MVP slice**). Layout:

- `plugin.yaml` â€” Hermes manifest (name, version, description, environment
  variables, tools, Python dependencies).
- `__init__.py` â€” Hermes entry point; exposes `register(ctx)`.
- `business_intel/` â€” host-independent implementation package (unit-tested
  without Hermes). `plugin.py` holds registration; feature modules own ledger,
  identity resolution, discovery, fetch/extraction, brief assembly, and
  feedback tools: `episode_open`, `episode_get`, `counterpart_resolve`,
  `counterpart_candidates`, `counterpart_confirm`, `sources_discover`,
  `source_fetch`, `brief_assemble`, `correction_record`, `outcome_record`.
  Rendered briefs are stored in the ledger's `briefs` table (and returned as
  Markdown + chat summary by `brief_assemble`).
- `skills/client-homework/` â€” bundled skill, registered via
  `ctx.register_skill` and loaded explicitly with
  `skill_view("business-intel:client-homework")`.
- User entry point: `/biz` in chat (registered via `ctx.register_command`),
  which starts the workflow conversationally; the tools and skill above are
  internal machinery and are never presented to the user.

## Search and fetch backends

With no search method set up, searches run through a free public endpoint
(Keenable, with Firecrawl's free public endpoint as backup) so research
works with zero setup.

At install time the manifest prompts first for the optional
`BUSINESS_INTEL_SEARCH_BACKEND` (blank = automatic, recommended; or `exa`,
`firecrawl`, `searxng`, `keenable`), then for an Exa key (skip it if you
chose another method). Automatic search order: an existing Exa key, then
Firecrawl (key or self-hosted URL), then SearXNG, then the free public
endpoint. Fetch uses Firecrawl when configured, otherwise the built-in
page fetch, with a free public reader as fallback. An explicit choice
selects exactly one backend â€” its honest error is surfaced, never masked
by a silent fall-through.

Backend settings and credentials use Hermes' own environment names, read
from the home `.env` at every Hermes start: `EXA_API_KEY`,
`FIRECRAWL_API_KEY`, `FIRECRAWL_API_URL` (self-hosted Firecrawl),
`SEARXNG_URL` (self-hosted SearXNG). For technical users,
`BUSINESS_INTEL_FETCH_BACKEND` (`auto`, `firecrawl`, `trafilatura`,
`jina`) can be set in the home `.env` too. A self-hosted Firecrawl is one
service you run yourself (e.g. its Docker image) pointed to by
`FIRECRAWL_API_URL`; a self-hosted SearXNG is your own SearXNG instance
pointed to by `SEARXNG_URL` with JSON format enabled. To change any of
this later, edit those values in the home `.env` and restart Hermes â€”
re-running the install command never re-prompts a value that is already
set. API keys are only ever sent to their official cloud service, never
to a self-hosted URL.
Known limit: pages read through the free public reader (Jina) cannot
report the page's final address or status after redirects, so redirect
checks are weaker on that fallback path than on a direct fetch.

Install into a Hermes home only via `hermes plugins install`;
never hand-copy files into a home.
