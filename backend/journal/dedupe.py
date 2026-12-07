"""One trade, one outcome (3 Dec 2026).

Two setups can fire on the same bar with identical entry/stop/target (RADICO 30 Nov 2026:
pullback and breakout). Both rows are journaled and shadow-tracked, so the same price path
closes twice. Learning statistics and the win-probability model must count it once.
"""
from __future__ import annotations

from typing import Iterable

# Keep the row that went furthest through the pipeline (the one actually reviewed/alerted).
DECISION_RANK = {"approved": 0, "rejected_panel": 1, "shortlisted": 2, "not_selected": 3,
                 "below_score": 4, "near_miss": 5, "soft_rejected": 6}


def trade_key(r: dict) -> tuple:
    """Same book, symbol, signal bar, direction and levels = the same trade."""
    return (r.get("segment"), r.get("symbol"), r.get("signal_ts") or r.get("signal_date"),
            r.get("direction"), r.get("entry"), r.get("stop"), r.get("target"))


def dedupe_same_trade(records: Iterable[dict]) -> list[dict]:
    """Records with one ``trade_key`` collapsed to the best-ranked decision; order kept."""
    best: dict[tuple, dict] = {}
    order: list[tuple] = []
    for r in records:
        k = trade_key(r)
        if k not in best:
            best[k] = r
            order.append(k)
        elif DECISION_RANK.get(r.get("decision"), 9) < DECISION_RANK.get(best[k].get("decision"), 9):
            best[k] = r
    return [best[k] for k in order]
