"""Shared constants for the business-intel plugin.

Values here are named, revisitable defaults (technical plan Â§3.9), not gates.
Budget caps come from plan v1 Â§12/D-09 as amended by the free-first cost rule
under MVP defaults: Exa is free-tier only and no paid fallback exists.
"""

SCHEMA_VERSION = "1"
DB_SCHEMA_VERSION = 2

# P16 typed absences (technical plan Â§3.3). Never represent absence as emptiness.
ABSENCE_STATES = (
    "not found",
    "not disclosed",
    "not applicable",
    "inaccessible",
    "conflicting",
    "unknown",
)

# Six-label kind taxonomy (technical plan Â§3.2, problem register P18).
KIND_LABELS = (
    "observation",
    "attributed statement",
    "estimate",
    "calculation",
    "inference",
    "unknown",
)

# Per-episode call budgets enforced by code (P38). Exhaustion must surface as
# a visibly partial result, never a silent truncation or a paid fallback.
DEFAULT_BUDGET = {
    "exa_search_calls": 10,
    "fetch_calls": 25,
    "llm_extraction_calls": 15,
}

BUDGET_JOBS = {
    "exa_search_calls": "exa_search",
    "fetch_calls": "fetch",
    "llm_extraction_calls": "llm_extraction",
}
