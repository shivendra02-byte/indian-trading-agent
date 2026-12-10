"""How far instruments got in a rule-engine scan, in check order (10 Dec 2026).

A scan row keeps only the first check that failed, and the hourly futures / MCX scan folds an
instrument whose every setup failed into one row with labelled reasons — so "why no trade?" has
to be read from a long reason list. ``level()`` gives each candidate of ``setups.evaluate()``
the furthest step it passed; an instrument's level is the best of its live candidates;
``count()`` turns the levels into "instruments left after each step" (``detail.funnel``,
the same shape as ``daily_cash_scan.ordered_funnel`` so ``ScanView`` shows both).
"""

from __future__ import annotations

from typing import Iterable

STEPS = [
    "data and eligibility",            # 1: ban, data quality, spread, events, liquidity, turnover …
    "regime allows the setup",         # 2
    "higher timeframes agree",         # 3
    "setup pattern found",             # 4
    "stop and target fit",             # 5
    "passed every check",              # 6 (soft checks, blocked setups, sizing, duplicates)
    "score at or above the minimum",   # 7
    "shortlisted",                     # 8
]

TREND_AGAINST = ("trend does not agree", "trend against the trade")


def level(c: dict) -> int:
    """Furthest step (1–6) a candidate row from ``evaluate()`` passed; 7/8 are set by the caller."""
    stages = {s.get("stage"): s for s in c.get("stages") or [] if isinstance(s, dict)}
    if c.get("valid"):
        return 6
    if not stages:          # rejected before any setup check (too few bars, indicators not ready)
        return 0
    reg = stages.get("regime")
    if reg is not None and reg.get("decision") == "fail":
        return 1
    st = stages.get("setup")
    if st is None:
        return 2 if reg is not None else 1
    if st.get("decision") == "fail":
        return 2 if any(k in (st.get("reason") or "") for k in TREND_AGAINST) else 3
    con = stages.get("construction")
    if con is None or con.get("decision") == "fail":
        return 4
    return 5


def best(cands: Iterable[dict], is_shadow) -> int:
    """An instrument's level: the best of its live (non-shadow, non-near-miss) candidates; 1 = it got
    past the data/eligibility checks but no candidate passed the regime; 0 = none got that far."""
    levels = [level(c) for c in cands
              if c.get("setup") and not c.get("near_miss") and not is_shadow(c.get("setup"))]
    return max(levels, default=0)


def count(levels: dict, total: int | None = None) -> list[dict]:
    """``levels``: {instrument: level 0–8} (0 = dropped at data/eligibility). Instruments left after
    each step, with how many dropped there."""
    total = len(levels) if total is None else total
    out = [{"step": "checked", "dropped": 0, "left": total}]
    left = total
    for i, label in enumerate(STEPS, start=1):
        now = sum(1 for v in levels.values() if v >= i)
        out.append({"step": label, "dropped": left - now, "left": now})
        left = now
    return out
