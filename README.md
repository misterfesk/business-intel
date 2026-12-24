<div align="center">

# business-intel

**Source-grounded client dossiers for [Hermes Agent](https://github.com/NousResearch/hermes-agent).**

Invoked through `/biz`, `business-intel` equips you with a structured, verifiable account of an organization before a meeting—clarifying what it offers, what has changed, what it prioritizes, and where uncertainty remains.

[![Hermes Agent](https://img.shields.io/badge/Hermes%20Agent-v0.23.1%2B-4f46e5?style=flat-square)](https://github.com/NousResearch/hermes-agent)
[![Plugin Version](https://img.shields.io/badge/version-0.4.0-0ea5e9?style=flat-square)](plugin/plugin.yaml)
[![Default Spend](https://img.shields.io/badge/default%20spend-%240%20zero--key-10b981?style=flat-square)](#configuration--governance)
[![License: MIT](https://img.shields.io/badge/license-MIT-f59e0b?style=flat-square)](LICENSE)

[What You Receive](#what-you-receive) · [Why It Matters](#why-it-matters) · [Example Dossier](#example-dossier) · [Quick Start](#quick-start) · [Configuration & Governance](#configuration--governance)

</div>

<!--
  MEDIA SLOT (Hero Demo GIF / Screenshot)
  Once captured, place your asset in `assets/` (and include `assets/` in the public export)
  and uncomment the block below:

<p align="center">
  <img src="assets/biz-demo.gif" alt="Generating a sourced Executive Dossier with /biz in Hermes chat" width="840" />
</p>
-->

---

## What You Receive

Before a client call, partnership discussion, or sales discovery, the decisive advantage rarely lies in accumulating links; rather, it lies in arriving with an accurate, discriminating command of the counterpart's situation. `business-intel` produces a concise, seven-section **Executive Dossier**—rendered directly in Hermes chat and persisted locally—that organizes public evidence into the specific categories practitioners rely on when preparation time is scarce:

| Intelligence dimension | What it captures | How knowing it helps you |
| --- | --- | --- |
| **Operational profile** | Products, services, programs, scale, and organizational footprint. | Establishes immediate domain fluency, thereby sparing the meeting from elementary background questions. |
| **Dated developments** | Recent launches, expansions, and structural shifts paired with event and publication dates. | Anchors your opening remarks in current reality rather than stale assumptions, signaling substantive preparation. |
| **Stated priorities** | Attributed organizational goals, initiatives, and public commitments. | Reveals where leadership attention is already directed, enabling questions—and, where applicable, proposals—to align with existing intent. |
| **Conversation angles & questions** | Fact-anchored hypotheses, prioritized inquiry, and—only when an offer is declared—conservative commercial bridges. | Translates raw facts into a disciplined agenda for the room, sharpening dialogue and, in commercial engagements, improving the prospect of winning work. |
| **Gaps, conflicts & coverage limits** | Contradictory disclosures, unverified areas, and explicit register boundaries. | Guards against misplaced confidence by demarcating precisely what remains uncertain and ought to be confirmed directly with the counterpart. |

Because verified observations, attributed statements, inferences, and unknowns remain formally separated throughout the dossier, you can gauge both what is known about a company and how firmly each point is substantiated within minutes. Moreover, any correction you supply in follow-up conversation displaces the superseded value in subsequent briefs while preserving the underlying record.

---

## Why It Matters

Whereas general-purpose chat models readily compose fluent company summaries, fluency is an inadequate proxy for accuracy when professional credibility is at stake; consequently, `business-intel` concentrates on three safeguards that determine whether a brief can be trusted in a live conversation:

1. **Verifiable grounding over plausible synthesis.** Every extracted claim is verified deterministically against a verbatim substring of its source—including exact numerical fidelity—before entering the dossier, ensuring that any figure or statement you cite remains traceable to an auditable quotation and retrieval timestamp.
2. **Identity discipline and commercial restraint.** Ambiguous or look-alike organizations are never merged silently, pausing instead for explicit confirmation; likewise, commercial bridges remain withheld unless an offer is declared, and background lookups never expose your private objective or pitch.
3. **Transparent accounting of incompleteness.** Insofar as public disclosures are uneven, inaccessible, or mutually inconsistent, the plugin surfaces conflicting records, budget boundaries, and missing register coverage explicitly as typed gaps—preferring an honest `PARTIAL BRIEF` to speculative filler.

---

## Example Dossier

The synthetic example below illustrates the structured, seven-section dossier delivered at the end of a `/biz` session.

<!--
  MEDIA SLOT (Dossier Screenshot)
  Optional: complement or replace the Markdown sample with a terminal capture:

<p align="center">
  <img src="assets/dossier-preview.png" alt="Tabular Executive Dossier rendered in Hermes chat" width="840" />
</p>
-->

> ### Client homework brief: Northwind Grid Ltd
>
> | Field | Value |
> | --- | --- |
> | **Identity** | `RESOLVED` — Northwind Grid Ltd (`northwind-grid.example`, `GB`) |
> | **Occasion** | Discovery call with operations leadership |
> | **Objective** | Understand grid-monitoring rollout priorities |
> | **Stakes / Offer** | Standard · Offer: Automated telemetry anomaly alerting |
>
> #### 1. Snapshot — What They Do
> | Area | Verified Fact | Kind | Ref |
> | --- | --- | --- | --- |
> | **Products** | GridPulse telemetry gateway for regional substations | `OBS` | `[S1]` |
> | **Headcount** | 185 employees across Leeds and Glasgow | `OBS` | `[S1]` |
>
> #### 2. What Changed (Dated Signals)
> | Event Date | Pub Date | Signal | Ref |
> | --- | --- | --- | --- |
> | `2026-09` | `2026-10-02` | Launched GridPulse v3 with sub-second fault logging | `[S2]` |
>
> #### 3. Stated Priorities (Attributed)
> | Area / Date | Stated Priority | Ref |
> | --- | --- | --- |
> | **Reliability** (`2026-10-02`) | Reducing false-positive substation alerts by 40% in 2027 | `[S2]` |
>
> #### 4. Conversation Angles & Bridges (Inference — Not Fact)
> | ID | Anchors | Possible Implication (Hypothesis) | Askable Question | Alternative |
> | --- | --- | --- | --- | --- |
> | `B1` | `[S2]` | Sub-second logging may elevate alert volume before filtering rules mature | How is your ops team managing alert triage on GridPulse v3 today? | Existing rules may already suppress duplicates |
>
> #### 5. Prioritised Questions
> 1. How is your ops team managing alert triage on GridPulse v3 today?
> 2. Who will be involved in the conversation, and what do they own?
> 3. Which market or regulatory shifts are shaping your 2027 rollout timeline?
>
> #### 6. Gaps, Conflicts & Coverage Limits
> | Type | Field / Area | Status / Detail |
> | --- | --- | --- |
> | `GAP` | `person_research` | `not applicable` — Organization-level public web scope only |
> | `GAP` | `market_context` | `unknown` — Not retrieved within bounded run |
> | `LIMIT` | `register_coverage` | No official company-register adapter covers `GB` yet |

<details>
<summary><strong>View Section 7 — Appendix: Sources &amp; Verbatim Evidence Ledger</strong></summary>

| Ref | Source | Access | Latest Successful Retrieval (UTC) |
| --- | --- | --- | --- |
| `[S1]` | `https://northwind-grid.example/about` | `open` | `2026-11-20T14:12:04Z` |
| `[S2]` | `https://northwind-grid.example/news/gridpulse-v3` | `open` | `2026-11-20T14:12:09Z` |

| Claim | Kind | Fact | Verbatim Quote | Source |
| --- | --- | --- | --- | --- |
| `C1` | `OBS` | `headcount: 185 employees` | "Northwind Grid employs 185 people across Leeds and Glasgow." | `[S1]` |
| `C2` | `ATTR` | `stated_priority: Reduce false-positive alerts by 40%` | "Our priority for 2027 is reducing false-positive substation alerts by 40%." | `[S2]` |

</details>

---

## Quick Start

### 1. Install and verify

Install from the `#plugin` subdirectory via the official Hermes CLI and verify that the host loads the manifest cleanly:

```bash
hermes plugins install https://github.com/misterfesk/hermes-business-intel.git#plugin --enable
hermes plugins list
hermes plugins doctor business-intel
```

> [!TIP]
> **Zero-key operation is the default.** During installation, Hermes prompts for two optional variables: leave `BUSINESS_INTEL_SEARCH_BACKEND` blank for automatic mode (recommended) and skip `EXA_API_KEY` unless you explicitly select `exa`. When inspecting a local clone, you may also run `hermes plugins validate --json ./plugin`.

### 2. Request a dossier in Hermes chat

Start with `/biz` followed by the organization's name and, if known, its official domain:

```text
/biz Python Software Foundation (python.org)
```

- **Non-commercial preparation:** Supply the organization and your learning objective (for example, understanding current grant programs); objective-aligned angles unlock without fabricating any commercial pitch.
- **Commercial preparation:** Include your actual offer alongside the objective so that conservative, fact-linked bridges can be evaluated against verified findings.
- **Post-brief corrections:** State any factual update in the same conversation; the correction is stored against the episode and supersedes the prior claim in future briefs while retaining historical provenance.

---

## Configuration & Governance

### Backends and environment variables

When left in automatic mode (`BUSINESS_INTEL_SEARCH_BACKEND` blank), web discovery resolves in priority order across **Exa** (if keyed), **Firecrawl** (cloud key or self-hosted URL), **SearXNG** (self-hosted URL), and finally **Keenable**'s zero-key public endpoint (with Firecrawl's public endpoint as backup); page retrieval uses **Firecrawl** when configured, falling back to direct HTTP with **`trafilatura`** extraction and, on retrieval failure, **Jina Reader** (`https://r.jina.ai/`). Selecting an explicit backend restricts execution solely to that backend and surfaces errors directly rather than falling through silently.

| Variable | Accepted values / format | Secret | Role |
| --- | --- | --- | --- |
| `BUSINESS_INTEL_SEARCH_BACKEND` | Blank (`auto`), `exa`, `firecrawl`, `searxng`, `keenable` | No | Selects web discovery backend |
| `EXA_API_KEY` | Exa API key (`https://exa.ai`) | Yes | Authenticates Exa search |
| `FIRECRAWL_API_KEY` | Firecrawl cloud API key | Yes | Authenticates Firecrawl cloud (`https://api.firecrawl.dev` only) |
| `FIRECRAWL_API_URL` | Self-hosted `http(s)://...` base URL | No | Targets a self-hosted Firecrawl instance |
| `SEARXNG_URL` | Self-hosted `http(s)://...` base URL (JSON enabled) | No | Targets a self-hosted SearXNG instance |
| `BUSINESS_INTEL_FETCH_BACKEND` | Blank (`auto`), `firecrawl`, `trafilatura`, `jina` | No | Optional override for page retrieval |

> [!IMPORTANT]
> Re-running `hermes plugins install` prompts only for variables not yet saved. To replace an existing key or switch backends, update your Hermes profile `.env` file and restart Hermes—never paste credentials into chat.

### Resource bounds, security, and data handling

Hard per-episode limits keep default operation within a `$0` free-first envelope without silent fallback to paid services:

| Bound | Limit | Behavior at limit |
| --- | --- | --- |
| Discovery calls (`exa_search_calls`) | `10` | Halts discovery and marks `PARTIAL BRIEF` |
| Page retrieval calls (`fetch_calls`) | `25` | Halts fetching and marks `PARTIAL BRIEF` |
| Structured extraction LLM calls (`llm_extraction_calls`) | `15` | Halts extraction and marks `PARTIAL BRIEF` |
| HTTP / provider response read | `2 MB` | Rejects oversized payloads prior to parsing |

Direct HTTP requests block loopback, private, and link-local IP targets across redirects, refuse unsupported binary MIME types and null bytes prior to model extraction, and neutralize HTML tags, unsafe link schemes, and active image embeds in rendered Markdown. Credentials remain below the tool boundary, are never transmitted to self-hosted URLs, and are scrubbed from tool envelopes, rendered briefs, and persisted records. *(Note that the optional public Jina Reader fallback cannot report final post-redirect URLs or status codes, making redirect checks weaker on that fallback path than on direct fetches.)*

Depending on configuration, an episode sends entity-only queries to the active search provider, HTTP GET requests to discovered public pages (and optionally `https://r.jina.ai/` on fallback), and extracted public text to your configured Hermes LLM (`ctx.llm`), while persisting episodes, sources, facts, briefs, corrections, and outcomes locally in SQLite via `plugins.plugin_storage.plugin_db` (`~/.hermes/plugin-data/business-intel/`).

> [!NOTE]
> **Early release:** Organization-level public-web dossiers and local correction history are ready for use today; however, several capabilities—including individual-level profiling, deeper market analysis, official company-register adapters, and local file ingestion—remain under active development. Community feedback and edge-case reports are warmly welcomed via GitHub issues.

<details>
<summary><strong>Compatibility &amp; Repository Layout</strong></summary>

- **Tested baseline:** Hermes Agent `v0.23.1` (`plugin.yaml` manifest `0.4.0`).
- **Host surfaces:** `ctx.register_tool`, `ctx.register_command`, `ctx.register_skill`, `ctx.llm`, `plugins.plugin_storage.plugin_db`.
- **Python dependencies (declared in `plugin/plugin.yaml`):** `trafilatura>=1.12,<3`, `jinja2>=3.1,<4`.

```text
.
├── LICENSE                             # MIT License
├── README.md                           # This guide
└── plugin/
    ├── plugin.yaml                     # Hermes plugin manifest (v0.4.0)
    ├── __init__.py                     # Entry point exposing register(ctx)
    ├── after-install.md                # Post-install guidance displayed by Hermes
    ├── README.md                       # Plugin internals & backend details
    ├── business_intel/                 # Host-independent implementation package
    └── skills/
        └── client-homework/
            └── SKILL.md                # Bundled /biz workflow skill
```

</details>

---

## License

Licensed under the **MIT License**. See [LICENSE](LICENSE) for full text.
