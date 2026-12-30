"""Numbers for one group of trades, and the owner's bar for proposing a live change (agreed 30 Dec 2026)."""

from __future__ import annotations

from collections import defaultdict
from typing import Callable, Iterable

import numpy as np

MIN_WATCH, MIN_TRADES, MIN_DAYS = 30, 100, 30
MATCH_TARGET = 0.98
MAX_WORSE_DRAWDOWN = 1.10
BEST_TRADES = 5
MIN_CONDITION_TRADES = 10          # a market condition counts once it has this many trades
BOOTSTRAPS = 2000


def drawdown(rs: Iterable[float]) -> float:
    peak = total = worst = 0.0
    for r in rs:
        total += r
        peak = max(peak, total)
        worst = max(worst, peak - total)
    return worst


def day_range(rows: list[dict]) -> tuple[float, float] | None:
    """95% range of the average R, resampling whole days: trades of one day share the same market."""
    days = defaultdict(list)
    for r in rows:
        days[r["signal_ts"][:10]].append(r["r"])
    if len(days) < 10:
        return None
    sums = np.array([sum(v) for v in days.values()])
    counts = np.array([len(v) for v in days.values()])
    pick = np.random.default_rng(7).integers(0, len(sums), (BOOTSTRAPS, len(sums)))
    means = sums[pick].sum(1) / counts[pick].sum(1)
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def stats(rows: list[dict]) -> dict:
    """``rows``: {signal_ts, r}. ``halves`` splits the group's own calendar period in the middle."""
    rows = sorted(rows, key=lambda x: x["signal_ts"])
    rs = [x["r"] for x in rows]
    n = len(rs)
    if not n:
        return {"n": 0, "days": 0, "status": "no trades"}
    days = sorted({x["signal_ts"][:10] for x in rows})
    gain, loss = sum(r for r in rs if r > 0), -sum(r for r in rs if r < 0)
    first, last = np.datetime64(days[0]), np.datetime64(days[-1])
    cut = str(first + (last - first) // 2)
    early, late = [x["r"] for x in rows if x["signal_ts"][:10] <= cut], [x["r"] for x in rows if x["signal_ts"][:10] > cut]
    rest = sorted(rs)[:-BEST_TRADES] if n > BEST_TRADES else []
    status = "insufficient" if n < MIN_WATCH else "watch" if n < MIN_TRADES or len(days) < MIN_DAYS else "evaluate"
    return {"n": n, "days": len(days), "win_pct": 100 * sum(r > 0 for r in rs) / n, "avg": sum(rs) / n, "total": sum(rs),
            "pf": gain / loss if loss else None, "drawdown": drawdown(rs), "range": day_range(rows),
            "halves": (sum(early) / len(early) if early else None, sum(late) / len(late) if late else None),
            "without_best": sum(rest) / len(rest) if rest else None, "status": status}


def grouped(rows: list[dict], key: Callable[[dict], object]) -> dict:
    out = defaultdict(list)
    for r in rows:
        out[key(r)].append(r)
    return {k: stats(v) for k, v in sorted(out.items(), key=lambda x: str(x[0]))}


def checklist(alt: list[dict], base: list[dict], condition: Callable[[dict], object]) -> dict[str, bool]:
    """The owner's bar for an alternative against today's rules, on the same signals."""
    a, b = stats(alt), stats(base)
    if not a["n"]:
        return {"100+ trades": False}
    by = [s for s in grouped(alt, condition).values() if s["n"] >= MIN_CONDITION_TRADES and s["avg"] > 0]
    return {"100+ trades": a["n"] >= MIN_TRADES, "30+ days": a["days"] >= MIN_DAYS,
            "positive in both halves": all(h is not None and h > 0 for h in a["halves"]),
            "drawdown at most 10% worse": a["drawdown"] <= MAX_WORSE_DRAWDOWN * b.get("drawdown", 0.0) + 1e-9,
            "positive without the best five": (a["without_best"] or 0) > 0,
            "positive in two market conditions": len(by) >= 2,
            "better than today's rules": a["avg"] > b.get("avg", float("-inf")) and a["total"] > b.get("total", float("-inf"))}
