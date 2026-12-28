"""Liquidity sweeps against a trend, and with tighter stops (asked 28 Dec 2026; backtest only, no live rule reads this).

Several losing sweeps bought a stock that had been falling for days while its daily regime still read SIDEWAYS (ADX
measures strength, slowly, not direction). But live winners looked the same, so three filters are tested, one at a time:

  daily   no trade against the daily trend (close beyond EMA20 beyond a moving EMA50, completed days)
  hourly  no trade against the 1H trend, read on the bar before the sweep
  move    no buying after a sharp fall, no selling after a sharp rise (``move_days`` days, ``move_atr`` daily ATR)

Each filter's trades, and the ones it removes, keep their own book (one open trade per stock). **Tighter stops**: the
same trades with the stop at a fraction of its distance and the target at the same price, each followed bar by bar, in
its own R (the same rupee risk, so a bigger position). Results are after stock-futures costs.

Settings and the pass bar: ``sweep_filters`` in config/research.yaml, fixed before the first run.
"""

from __future__ import annotations

from typing import Callable, Sequence

FILTERS = {"daily": "Not against the daily trend", "hourly": "Not against the 1H trend",
           "move": "Not after a sharp 5-day move"}
REMOVED = {"daily": "Removed: against the daily trend", "hourly": "Removed: against the 1H trend",
           "move": "Removed: after a sharp 5-day move"}
BASE = "All sweeps (as now)"


def settings() -> dict:
    from backend.research.config import load
    return load()["sweep_filters"]


def _trend(bars: Sequence[dict], cfg: dict) -> list[int]:
    """+1 / -1 per bar while the close is beyond EMA(fast) beyond EMA(slow) and EMA(slow) moves that way, else 0."""
    from backend.signals.indicators import ema
    closes = [b["close"] for b in bars]
    fast, slow, back = ema(closes, cfg["ema_fast"]), ema(closes, cfg["ema_slow"]), int(cfg["slope_bars"])
    out = []
    for i, (c, f, s) in enumerate(zip(closes, fast, slow)):
        then = slow[i - back] if i >= back else None
        if f is None or s is None or then is None:
            out.append(0)
        else:
            out.append(1 if c > f > s > then else -1 if c < f < s < then else 0)
    return out


class Readings:
    """One stock's trend on 1H and daily bars, computed once (each value uses earlier bars only)."""

    def __init__(self, hourly: Sequence[dict], daily: Sequence[dict], cfg: dict | None = None):
        from backend.signals.indicators import atr
        self.cfg = cfg or settings()
        self.hourly, self.daily = hourly, daily
        self.hour_trend, self.day_trend, self.atr = _trend(hourly, self.cfg), _trend(daily, self.cfg), atr(daily, 14)

    def tags(self, signal: int, days: int, pattern: dict, direction: str) -> dict:
        """``signal``: the entry bar; ``days``: how many daily bars were complete before its session."""
        s = 1 if direction == "long" else -1
        i = signal
        while i > 0 and self.hourly[i]["ts"][:16] != pattern["sweep_ts"]:
            i -= 1
        d, n = days - 1, int(self.cfg["move_days"])
        move = None
        if d >= n and self.atr[d]:
            move = (self.daily[d]["close"] - self.daily[d - n]["close"]) / self.atr[d]
        return {"against_daily": self.day_trend[d] == -s, "against_hourly": i > 0 and self.hour_trend[i - 1] == -s,
                "against_move": move is not None and s * move <= -self.cfg["move_atr"],
                "move_5d_atr": round(move, 2) if move is not None else None}


def tighter_stops(c: dict, simulate: Callable[[dict], dict], cfg: dict | None = None) -> dict:
    """``{fraction: R}`` of one signal with its stop at each fraction of the distance (None = not filled / open)."""
    out = {}
    for f in (cfg or settings())["stop_fractions"]:
        got = simulate({**c, "stop": c["entry"] + f * (c["stop"] - c["entry"]), "rr": c["rr"] / f})
        out[f"{f:g}"] = got.get("pnl_r") if got.get("status") == "closed" else None
    return out


def summary(trades: list[dict], split_date: str | None = None, cfg: dict | None = None) -> dict | None:
    """``{groups, checks, verdicts, notes}`` like the RSI / ADX comparison; None for a run without the readings."""
    from backend.backtest.batch import COST_KIND, cost_r
    from backend.backtest.sweep_momentum import _own_book
    from backend.backtest.turning_points import _block
    from backend.research.config import cost_bps
    if not any("against_daily" in t for t in trades):
        return None
    cfg = cfg or settings()
    bar, bps = cfg["pass_bar"], cost_bps(COST_KIND["sweep_proxy"])
    rows = []
    for t in trades:
        if t.get("decision", "passed") != "passed":       # tracked only
            continue
        c = cost_r(t.get("entry"), t.get("stop"), bps) or 0.0
        rows.append({**t, "cost_r": c, "pnl_r": t["pnl_r"] - c if t.get("pnl_r") is not None else None})
    groups: dict[str, dict] = {}

    def show(name: str, mine: list[dict]) -> dict:
        def one(part: list[dict]) -> dict:
            return {**_block(part, 10), "still_open": sum(1 for t in part if t["status"] == "open")}
        got = {"all": one(mine)}
        if split_date:
            got["before"] = one([t for t in mine if t["signal_ts"][:10] < split_date])
            got["after"] = one([t for t in mine if t["signal_ts"][:10] >= split_date])
            groups[f"{name} · before the split"], groups[f"{name} · after the split"] = got["before"], got["after"]
        else:
            groups[name] = got["all"]
        return got

    def pair(b: dict) -> str:
        return " / ".join(f"{b[k]['avg_r']:+.3f}R" if b[k].get("avg_r") is not None else "no trades"
                          for k in ("before", "after"))

    def avg(b: dict, k: str) -> float | None:
        return b[k].get("avg_r")

    now = _own_book(rows)
    base = show(BASE, now)
    checks, verdicts = [], {}

    def judge(name: str, got: dict, extra: list[dict]) -> None:
        mine = [
            {"check": f"{name}: at least {bar['min_trades']} trades", "result": str(got["all"]["trades"]),
             "ok": got["all"]["trades"] >= bar["min_trades"]},
            {"check": f"{name}: profit after costs, and better than now, before and after the split",
             "result": f"{pair(got)} (now {pair(base)})",
             "ok": all((avg(got, k) or 0) > 0 and avg(base, k) is not None and avg(got, k) > avg(base, k)
                       for k in ("before", "after"))}, *extra]
        checks.extend(mine)
        verdicts[name] = all(c["ok"] for c in mine)

    for key, name in FILTERS.items():
        kept = show(name, _own_book([t for t in rows if not t.get(f"against_{key}")]))
        gone = show(REMOVED[key], _own_book([t for t in rows if t.get(f"against_{key}")]))
        if split_date:
            judge(name, kept, [{
                "check": f"{name}: the trades it removes (at least {bar['min_removed']}) lose before and after",
                "result": f"{gone['all']['trades']} trades, {pair(gone)}",
                "ok": gone["all"]["trades"] >= bar["min_removed"] and all((avg(gone, k) or 0) < 0 for k in ("before", "after"))}])
    for f in cfg["stop_fractions"]:
        name = f"Stop at {100 * f:g}% of the distance"
        tight = []
        for t in now:
            r = (t.get("tight_stop_r") or {}).get(f"{f:g}")
            if t.get("tight_stop_r") is not None and t["status"] == "closed":
                tight.append({**t, "status": "closed" if r is not None else "no_fill",
                              "pnl_r": r - t["cost_r"] / f if r is not None else None, "cost_r": t["cost_r"] / f})
        got = show(name, tight)
        if split_date:
            judge(name, got, [])
    return {"groups": groups, "checks": checks, "verdicts": verdicts,
            "notes": [f"After costs of {bps:g} bps a side. Five changes are tested at once, so one can pass by luck: "
                      "read “± luck” too.",
                      "A tighter stop is measured in its own R: the same rupee loss at the stop, so more lots."]}
