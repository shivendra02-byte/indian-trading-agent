"""Relative-strength filter for the 1H stock-futures book (18 Dec 2026).

Each day the F&O stocks are ranked by how much they beat NIFTY over the last ``lookback_days``
completed daily bars (stock return minus NIFTY's, in %). Pullback and breakout longs are allowed
only in the ``top_n`` strongest stocks that beat NIFTY by at least ``min_excess_pct``; shorts only
in the ``bottom_n`` weakest that trail it by at least as much. A candidate outside its group
stays trackable (journaled as soft-rejected and shadow-tracked, like a blocked setup), so the
filter can be judged on the trades it removed.

Config: ``instruments.stock_futures.relative_strength_filter``. Pure functions; the live scan
(``fno.run_hourly_scan``) and the backtest (``engine.run_hourly_proxy``) give it daily bars that
end before the signal day.
"""

from __future__ import annotations

import bisect
from datetime import date

DEFAULTS = {"enabled": False, "lookback_days": 63, "top_n": 20, "bottom_n": 20, "min_excess_pct": 0.0,
            "max_stale_days": 5, "setups": ["pullback", "breakout"]}


def settings(extra: dict | None) -> dict:
    """The filter's settings from an instrument block's extras; ``enabled`` False when absent."""
    raw = (extra or {}).get("relative_strength_filter") or {}
    out = {**DEFAULTS, **raw}
    out["setups"] = list(out.get("setups") or [])
    return out


def excess_return(daily: list[dict], bench: list[dict], days: int, max_stale_days: int = 5) -> float | None:
    """Stock return minus NIFTY return over the last ``days`` bars, in %. Both lists end before the
    signal day. None when either is too short, or the stock's last bar is more than
    ``max_stale_days`` calendar days older than NIFTY's (a suspended or delisted stock)."""
    if len(daily) <= days or len(bench) <= days:
        return None
    last, b_last = daily[-1]["ts"][:10], bench[-1]["ts"][:10]
    if (date.fromisoformat(b_last) - date.fromisoformat(last)).days > max_stale_days:
        return None
    start = daily[-1 - days]["close"]
    # NIFTY over the same dates: its bar on or before the stock's start date
    b_dates = [b["ts"][:10] for b in bench]
    k = bisect.bisect_right(b_dates, daily[-1 - days]["ts"][:10]) - 1
    if k < 0 or not start or not bench[k]["close"]:
        return None
    b_end = bench[bisect.bisect_right(b_dates, last) - 1]["close"]
    return round(100.0 * ((daily[-1]["close"] / start - 1.0) - (b_end / bench[k]["close"] - 1.0)), 4)


def rank(excess: dict[str, float | None]) -> dict[str, dict]:
    """{symbol: excess %} → {symbol: {excess_pct, strong (1 = strongest), weak (1 = weakest), of}}.
    Symbols without a value are left out."""
    known = sorted(((s, v) for s, v in excess.items() if v is not None), key=lambda x: (-x[1], x[0]))
    n = len(known)
    return {s: {"excess_pct": round(v, 2), "strong": i + 1, "weak": n - i, "of": n}
            for i, (s, v) in enumerate(known)}


def check(direction: str, info: dict | None, cfg: dict) -> str | None:
    """None when a ``direction`` trade in a stock with rank ``info`` passes; otherwise the reason."""
    if not info:
        return "relative strength: no rank (short or stale daily history)"
    edge = float(cfg.get("min_excess_pct") or 0.0)
    if direction == "long":
        if info["strong"] > int(cfg["top_n"]):
            return f"relative strength: not among the {cfg['top_n']} strongest vs NIFTY " \
                   f"(rank {info['strong']} of {info['of']})"
        if info["excess_pct"] < edge:
            return f"relative strength: not beating NIFTY ({info['excess_pct']:+.1f}%)"
        return None
    if info["weak"] > int(cfg["bottom_n"]):
        return f"relative strength: not among the {cfg['bottom_n']} weakest vs NIFTY " \
               f"(rank {info['weak']} of {info['of']})"
    if info["excess_pct"] > -edge:
        return f"relative strength: not trailing NIFTY ({info['excess_pct']:+.1f}%)"
    return None


def apply(candidates: list[dict], info: dict | None, cfg: dict) -> int:
    """Mark the candidates of ``cfg['setups']`` that fail the filter as not valid (still trackable,
    like ``setups.apply_blocked_setups``). Every candidate of those setups carries ``rs_rank``.
    Returns how many were made not valid. Does nothing when the filter is off."""
    if not cfg.get("enabled"):
        return 0
    wanted = set(cfg["setups"])
    hit = 0
    for c in candidates:
        if c.get("setup") not in wanted and c.get("base_setup") not in wanted:
            continue
        c["rs_rank"] = dict(info) if info else None
        if not c.get("trackable"):
            continue
        why = check(c["direction"], info, cfg)
        if why is None:
            continue
        hit += int(bool(c.get("valid")))
        c["valid"] = False
        c["reject_reason"] = f"{c['reject_reason']}; {why}" if c.get("reject_reason") else why
        c.setdefault("stages", []).append({"stage": "relative_strength", "decision": "fail", "reason": why})
    return hit


def ranks_for_day(daily_by_symbol: dict[str, list[dict]], bench: list[dict], cfg: dict) -> dict[str, dict]:
    """Rank every symbol on bars that end before the day (the caller slices them)."""
    return rank({s: excess_return(bars, bench, int(cfg["lookback_days"]), int(cfg["max_stale_days"]))
                 for s, bars in daily_by_symbol.items()})
