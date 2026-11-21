"""Per-episode budget accounting helpers (P38: code-enforced, visible)."""

from __future__ import annotations

from .constants import BUDGET_JOBS


def budget_summary(ledger, episode: dict) -> dict:
    used_by_job = ledger.budget_used(episode["id"])
    summary = {}
    for key, limit in episode["budget"].items():
        job = BUDGET_JOBS.get(key)
        used = used_by_job.get(job, 0) if job else 0
        summary[key] = {"limit": limit, "used": used, "remaining": max(limit - used, 0)}
    return summary


def budget_remaining(ledger, episode: dict, budget_key: str) -> int:
    return budget_summary(ledger, episode)[budget_key]["remaining"]
