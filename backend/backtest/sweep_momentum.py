"""Liquidity sweep with fading momentum (asked 28 Dec 2026; backtest only, no live rule reads this).

The question: a sweep says a breakout / breakdown has just failed; RSI divergence and a falling ADX say the
move into it was tired. Is a sweep better when the move was tired? Four versions of the same signals:

  sweep       every live-rule sweep, as now
  divergence  only with RSI divergence: the sweep's extreme is beyond an earlier confirmed swing
              (``min_bars_apart``-``max_bars_apart`` 1H bars back, nothing beyond the extreme in between) while
              RSI is at least ``min_rsi_gap`` better than there, and RSI was stretched at that earlier swing
  adx         only when ADX is at least ``adx_min`` and has fallen for two bars in a row
  both        only with both

Entry, stop and exit are the sweep's own. Each reading uses 1H bars up to the reclaim's close, never later ones.
Every version, and the sweeps it leaves out, keeps its own book (one open trade per stock per setup), so a filter
can also free a stock for a later signal. Results are after stock-futures costs.

Settings: ``sweep_momentum`` in config/research.yaml; the RSI and ADX rules are the tops-and-bottoms test's
(``turning_points``), used unchanged. The pass bar was set before the first run.
"""

from __future__ import annotations

from typing import Sequence

VERSIONS = {"divergence": "Sweep + RSI divergence", "adx": "Sweep + falling ADX", "both": "Sweep + both"}
LEFT_OUT = {"divergence": "Sweeps without RSI divergence", "adx": "Sweeps without a falling ADX",
            "both": "Sweeps without both"}
BASE = "Sweep alone (as now)"


def settings() -> dict:
    from backend.research.config import load
    x = load()
    t = x["turning_points"]
    return {**t["divergence"], "adx_period": t["adx_period"], "adx_min": t["adx_min"], **x["sweep_momentum"]}


class Momentum:
    """RSI, ADX and swings of one stock's 1H bars, computed once (each value uses earlier bars only)."""

    def __init__(self, bars: Sequence[dict], cfg: dict | None = None):
        from backend.signals.indicators import adx, rsi, swing_points
        self.bars, self.cfg = bars, cfg or settings()
        self.rsi = rsi([b["close"] for b in bars], self.cfg["rsi_period"])
        self.adx = adx(bars, self.cfg["adx_period"])
        self.highs, self.lows = swing_points(bars, self.cfg["swing_bars"])

    def divergence(self, sweep: int, reclaim: int, direction: str) -> bool:
        c, bars, s = self.cfg, self.bars, 1 if direction == "long" else -1
        price = (lambda b: b["low"]) if s > 0 else (lambda b: -b["high"])       # lower = more extreme
        e = min(range(sweep, reclaim + 1), key=lambda i: (price(bars[i]), i))
        if self.rsi[e] is None:
            return False
        for i, _ in reversed(self.lows if s > 0 else self.highs):
            gap = e - i
            # known before the extreme: the swing needs ``swing_bars`` bars after it
            if gap < max(c["min_bars_apart"], c["swing_bars"] + 1):
                continue
            if gap > c["max_bars_apart"] or self.rsi[i] is None:
                break
            stretched = self.rsi[i] <= c["bullish_rsi_max"] if s > 0 else self.rsi[i] >= c["bearish_rsi_min"]
            if (price(bars[e]) < price(bars[i]) and stretched and s * (self.rsi[e] - self.rsi[i]) >= c["min_rsi_gap"]
                    and all(price(b) > price(bars[e]) for b in bars[i + 1:e])):
                return True
        return False

    def fading(self, t: int) -> bool:
        v = self.adx[max(0, t - 2):t + 1]
        return len(v) == 3 and None not in v and v[2] >= self.cfg["adx_min"] and v[0] > v[1] > v[2]

    def tags(self, signal: int, pattern: dict, direction: str) -> dict:
        """``signal``: the entry bar; the sweep and reclaim bars are looked up from the pattern's times."""
        def index(ts: str) -> int:
            i = signal
            while i > 0 and self.bars[i]["ts"][:16] != ts:
                i -= 1
            return i
        reclaim = index(pattern["reclaim_ts"])
        return {"rsi_divergence": self.divergence(index(pattern["sweep_ts"]), reclaim, direction),
                "adx_falling": self.fading(reclaim),
                "rsi": round(self.rsi[reclaim], 1) if self.rsi[reclaim] is not None else None,
                "adx": round(self.adx[reclaim], 1) if self.adx[reclaim] is not None else None}


def _match(t: dict, version: str) -> bool:
    d, a = bool(t.get("rsi_divergence")), bool(t.get("adx_falling"))
    return {"divergence": d, "adx": a, "both": d and a}[version]


def _own_book(trades: list[dict]) -> list[dict]:
    """The trades taken when only these signals exist: one open trade per stock per setup."""
    from backend.backtest.engine import _book_id, _busy_until, _is_busy
    busy: dict[str, str] = {}
    out = []
    for t in sorted(trades, key=lambda t: (t["signal_ts"], -(t.get("score") or 0))):
        if _is_busy(busy, t):
            continue
        out.append(t)
        if until := _busy_until(t):
            busy[_book_id(t)] = until
    return out


def summary(trades: list[dict], split_date: str | None = None, cfg: dict | None = None) -> dict | None:
    """``{groups, checks, verdicts, notes}`` as the triangle test's; None for a run without the readings."""
    from backend.backtest.batch import COST_KIND, cost_r
    from backend.backtest.turning_points import _block
    from backend.research.config import cost_bps
    if not any("rsi_divergence" in t for t in trades):
        return None
    need = (cfg or settings())["pass_bar"]["min_trades"]
    bps = cost_bps(COST_KIND["sweep_proxy"])
    rows = []
    for t in trades:
        if t.get("decision", "passed") != "passed":       # tracked only (28 Dec 2026: stop too close)
            continue
        c = cost_r(t.get("entry"), t.get("stop"), bps) or 0.0
        rows.append({**t, "cost_r": c, "pnl_r": t["pnl_r"] - c if t.get("pnl_r") is not None else None})

    def blocks(mine: list[dict]) -> dict:
        mine = _own_book(mine)

        def one(part: list[dict]) -> dict:
            return {**_block(part, 10), "still_open": sum(1 for t in part if t["status"] == "open")}
        out = {"all": one(mine)}
        if split_date:
            out["before"] = one([t for t in mine if t["signal_ts"][:10] < split_date])
            out["after"] = one([t for t in mine if t["signal_ts"][:10] >= split_date])
        return out

    groups: dict[str, dict] = {}

    def show(name: str, b: dict) -> None:
        if split_date:
            groups[f"{name} · before the split"], groups[f"{name} · after the split"] = b["before"], b["after"]
        else:
            groups[name] = b["all"]

    show(BASE, blocks(rows))
    checks, verdicts = [], {}
    for v, name in VERSIONS.items():
        got = blocks([t for t in rows if _match(t, v)])
        rest = blocks([t for t in rows if not _match(t, v)])
        show(name, got)
        show(LEFT_OUT[v], rest)
        if not split_date:
            continue
        parts = [(got[p], rest[p]) for p in ("before", "after")]

        def pair(i: int) -> str:
            return " / ".join(f"{p[i]['avg_r']:+.3f}R" if p[i].get("avg_r") is not None else "no trades" for p in parts)
        mine = [
            {"check": f"{name}: at least {need} trades", "result": str(got["all"]["trades"]),
             "ok": got["all"]["trades"] >= need},
            {"check": f"{name}: profit after costs before and after the split", "result": pair(0),
             "ok": all((g.get("avg_r") or 0) > 0 for g, _ in parts)},
            {"check": f"{name}: better than the sweeps it leaves out, before and after", "result": f"left out {pair(1)}",
             "ok": all(g.get("avg_r") is not None and r.get("avg_r") is not None and g["avg_r"] > r["avg_r"]
                       for g, r in parts)}]
        checks += mine
        verdicts[name] = all(c["ok"] for c in mine)
    return {"groups": groups, "checks": checks, "verdicts": verdicts,
            "notes": [f"After costs of {bps:g} bps a side. The live rules don't use RSI or ADX: this only compares past sweeps."]}
