"""A stored rule backtest after costs, for the weekly review (asked 28 Dec 2026: the review called the
liquidity-sweep runs "mildly positive" from their before-cost figures; after costs both lost money).

Worked out from the run's stored trades with the all-setups batch's round-trip cost, so runs made before
this change are covered too. Read-only: a run's own summary is never rewritten.

``basis`` of the result:
* ``after_costs`` — the cost was taken off here, or the runner had already taken it off;
* ``before_costs`` — no cost model for this segment, or none of its trades can be costed. Never read as proof.
"""

from __future__ import annotations

import json

AFTER, BEFORE = "after_costs", "before_costs"
CASH_TOO = ("cup_handle", "wolfe", "triangles")          # cash books not in the batch list


def bps_for(segment: str) -> float | None:
    """Cost per side in basis points, or None when the segment has no such cost model."""
    from backend.backtest.batch import COST_KIND
    from backend.research.config import cost_bps
    kind = "cash" if segment in CASH_TOO else COST_KIND.get(segment)
    return (cost_bps(kind) or None) if kind else None


def net_r(pnl_r: float, entry, stop, bps: float | None) -> float:
    from backend.backtest.batch import cost_r
    return pnl_r - ((cost_r(entry, stop, bps) or 0.0) if bps else 0.0)


def _net(trades: list[dict], bps: float | None) -> list[dict] | None:
    """The trades with ``pnl_r`` after costs, or None when any of them can't be costed."""
    out = []
    for t in trades:
        if t.get("pnl_r_gross") is not None:             # the runner already took its cost off
            out.append(t)
        elif bps and t.get("entry") and t.get("stop") is not None and t["entry"] != t["stop"]:
            out.append({**t, "pnl_r": net_r(t["pnl_r"], t["entry"], t["stop"], bps),
                        "trail_pnl_r": None, "fixed_pnl_r": None, "no_early_pnl_r": None})
        else:
            return None
    return out


def result(segment: str, trades: list[dict], summary: dict) -> dict:
    """{basis, bps_per_side, shortlisted, all_trackable, by_setup, before_costs}: the same groups as
    ``engine.summarize``; ``before_costs`` = the shortlisted average R without costs."""
    from backend.backtest.engine import block
    closed = [t for t in trades or [] if t.get("status") == "closed" and not t.get("stacked_all") and t.get("pnl_r") is not None]
    groups = summary.get("groups") or {}
    bps = bps_for(segment)
    net = _net(closed, bps) if closed else None
    if net is None:
        return {"basis": BEFORE, "shortlisted": groups.get("shortlisted"), "all_trackable": groups.get("all_trackable"),
                "by_setup": summary.get("by_setup")}
    live = [t for t in net if not t.get("shadow_setup")]
    picked = [t for t in live if t.get("shortlisted")]
    setups: dict[str, list[dict]] = {}
    for t in net:
        setups.setdefault(f"{t.get('setup')} {t.get('direction')}", []).append(t)
    gross = [t["pnl_r_gross"] if t.get("pnl_r_gross") is not None else t["pnl_r"]
             for t in closed if t.get("shortlisted") and not t.get("shadow_setup")]
    return {"basis": AFTER, "bps_per_side": bps, "shortlisted": block(picked), "all_trackable": block(live),
            "by_setup": {k: block(v) for k, v in sorted(setups.items())},
            "before_costs": {"avg_r": round(sum(gross) / len(gross), 3), "total_r": round(sum(gross), 2)} if gross else None}


def stored(run_id: int) -> dict | None:
    """``result`` of a finished run by its id; None when the run is missing or unfinished."""
    from backend.db import get_db
    with get_db() as conn:
        r = conn.execute("SELECT segment, summary, trades FROM rule_backtests WHERE id = ? AND status = 'done'",
                         (run_id,)).fetchone()
    if r is None:
        return None
    return result(r["segment"], json.loads(r["trades"] or "[]"), json.loads(r["summary"] or "{}"))
