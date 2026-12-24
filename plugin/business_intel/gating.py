"""Relevance-bridge and objective-angle gating (P02/P13): code, not skill text.

Objective angles unlock whenever an objective is supplied (for non-sales and
sales conversations alike) and must never imply an unprovided offer.
Commercial relevance bridges unlock only when both an objective and the user's
offer are supplied. Missing inputs are named, never defaulted.
"""

from __future__ import annotations


def compute_gating(episode: dict) -> dict:
    has_objective = bool((episode.get("objective") or "").strip())
    has_offer = bool(episode.get("user_offer_version"))
    missing_for_angles = [] if has_objective else ["objective"]
    missing_for_bridges = []
    if not has_objective:
        missing_for_bridges.append("objective")
    if not has_offer:
        missing_for_bridges.append("user_offer")
    bridges_unlocked = not missing_for_bridges
    if bridges_unlocked:
        reason = "objective and user offer are known; objective angles and relevance bridges are unlocked"
    elif has_objective:
        reason = (
            "objective is known so objective conversation angles are unlocked; "
            "commercial relevance bridges are withheld until user_offer is supplied; "
            "no defaults are invented"
        )
    else:
        reason = (
            "objective angles and relevance bridges are withheld until "
            + " and ".join(missing_for_bridges)
            + " are supplied; no defaults are invented"
        )
    return {
        "objective_angles_unlocked": has_objective,
        "missing_for_objective_angles": missing_for_angles,
        "bridges_unlocked": bridges_unlocked,
        "missing_for_bridges": missing_for_bridges,
        "reason": reason,
    }
