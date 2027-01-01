"""Does any part of the sweep's score pick better trades? (asked 1 Jan 2027; backtest only, no live rule reads this)

The live sweep score adds five parts (``liquidity_sweep.build()``: level, depth, sweep volume, how strongly the hour
closed, how fast it closed back). The points were set by hand. This takes today's stock-futures sweep rules over both
older price sets (2016-2021 and 2022 - November 2025), one open trade per stock, and splits the same trades into high
and low scorers, one part at a time and for the whole score.

Where a part is split, never from results:

  level         the previous session's low / high (25 points) against an ordinary swing (15)
  whole score   ``total_high`` (80) or more against the rest
  other parts   the middle value of the first period's trades, used in both periods

A part that gives every trade the same points can't rank anything: it is named in the notes and not judged.
No sweep rule is changed or chosen here, and every signal is taken whatever its score, so nothing is left out.

Prices: the two existing downloads (``60minute_2016``, ``60minute_long``, ``day_long``). All R are after costs.
Dates and the pass bar: ``sweep_score`` in config/research.yaml, fixed before the first run.
"""

from __future__ import annotations

import copy
import math
from datetime import date
from statistics import median
from typing import Callable

SETUP = "sweep_range"
TOTAL = "score"
PARTS = {"level": "Level swept", "depth": "Depth of the sweep", "sweep_volume": "Sweep volume",
         "reclaim_close": "How strongly the hour closed", "reclaim_speed": "How fast it closed back",
         TOTAL: "Whole score"}
LEVEL_HIGH = 25.0                     # points for the previous session's low / high


def settings() -> dict:
    from backend.research.config import load
    return copy.deepcopy(load()["sweep_score"])


def stock_trades(symbol: str, hourly: list[dict], daily: list[dict], p: dict, x: dict, rule: dict, entry_bars: int,
                 cost_bps: float, nifty: tuple[list[str], list], note: Callable[[str], None] = lambda k: None) -> list[dict]:
    """Today's rules on one stock, in time order, one open trade at a time. ``x``: the older test's settings."""
    from backend.backtest.batch import cost_r
    from backend.backtest.engine import _record, _simulate
    from backend.backtest.sweep_older import entry_until, find_sweeps
    out, busy = [], ""
    for f in find_sweeps(hourly, daily, p, x, nifty, note):
        c, ts = f["c"], hourly[f["j"]]["ts"]
        if busy > ts:
            continue
        o = _simulate({**c, "exit_rule": rule}, f["path"], entry_until(ts, entry_bars), date.fromisoformat(f["last"]), "stock_futures")
        if o["status"] == "closed":
            busy = o["exit_ts"]
        elif o["status"] == "open":
            busy = "9999"
        cost = cost_r(c["entry"], c["stop"], cost_bps) or 0.0
        r = _record({**c, "regime": f["market"]}, symbol, ts, "passed", o)
        gross = r["pnl_r"]
        r.update(pnl_r_gross=gross, cost_r=round(cost, 3), pnl_r=round(gross - cost, 3) if gross is not None else None,
                 trail_pnl_r=None, fixed_pnl_r=None, stop_type="beyond the sweep extreme", shadow_setup=False, eligible=True,
                 shortlisted=True)
        out.append(r)
    return out


def check_prices(symbols: list[dict]) -> None:
    from backend.backtest import sweep_2016, sweep_older
    from backend.marketdata.candles import last_stored
    sweep_2016.check_prices(symbols, sweep_2016.settings())
    ready = sum(1 for s in symbols if last_stored(s["spot_token"], sweep_older.HOURLY) and last_stored(s["spot_token"], sweep_older.DAILY))
    if ready < len(symbols) * sweep_older.settings()["min_ready_share"]:
        raise RuntimeError(f"2022-2025 prices are ready for only {ready} of {len(symbols)} stocks: choose 'Liquidity sweep on older "
                           "prices' and press 'Download older 1H prices' first")


def run(start: date, end: date, symbols: list[dict], nifty: list[dict], progress: Callable[[str], None] = lambda m: None,
        daily_only: bool = False, funnel=None) -> list[dict]:
    """Runner for backtest segment ``sweep_score``. ``nifty`` (the short stored series) is replaced by the long one."""
    from backend.backtest import sweep_2016, sweep_older
    from backend.backtest.batch import COST_KIND
    from backend.backtest.engine import _sweep_settings
    from backend.decision.config import instrument_or_live
    from backend.marketdata.candles import get_candles
    from backend.marketdata.instruments import spot_instrument
    from backend.research.config import cost_bps
    from backend.signals import liquidity_sweep
    from backend.signals.regime import label_series
    p = _sweep_settings()
    sweep_older.check_dates(start, end, settings())
    if not p or "sweep_range" not in p["setups"]:
        raise RuntimeError("the liquidity sweep is not enabled in this rule set")
    check_prices(symbols)
    note = (lambda k: funnel.add(k)) if funnel is not None else (lambda k: None)
    inst = spot_instrument("NIFTY")
    long_nifty = get_candles(inst["instrument_token"], sweep_older.DAILY) if inst else []
    if not long_nifty or long_nifty[0]["ts"][:10] >= start.isoformat():
        raise RuntimeError("NIFTY's older daily prices are missing: choose 'Liquidity sweep: last test (2016–2021)' and press "
                           "'Download 2016–2021 1H prices' first")
    market = ([b["ts"][:10] for b in long_nifty], label_series(long_nifty))
    entry_bars = int((instrument_or_live("stock_futures").model_extra or {}).get("entry_valid_bars", 2))
    rule, bps = liquidity_sweep.exit_rule("stock_futures", p), cost_bps(COST_KIND["sweep_proxy"])
    tests = [(m.HOURLY, m.settings()) for m in (sweep_2016, sweep_older)]
    trades = []
    for n, stock in enumerate(symbols, 1):
        daily = [b for b in get_candles(stock["spot_token"], sweep_older.DAILY) if min(b["open"], b["low"], b["close"]) > 0]
        for interval, x in tests:
            hourly = get_candles(stock["spot_token"], interval) if daily else []
            if hourly:
                trades += stock_trades(stock["symbol"], hourly, daily, p, x, rule, entry_bars, bps, market, note)
        if n % 5 == 0 or n == len(symbols):
            progress(f"sweep score on 2016-2025: {n}/{len(symbols)} stocks")
    trades.sort(key=lambda t: (t["signal_ts"], t["symbol"]))
    return trades


def points(t: dict, part: str) -> float | None:
    return t.get("score") if part == TOTAL else (t.get("factors") or {}).get(part)


def gap(periods: list[tuple[list[dict], list[dict]]], z: float) -> tuple[float, float] | None:
    """(high minus low average R, ``z`` standard errors of it). The gap is taken inside each period and then averaged, so
    a good year with many high scores can't make it. A month of signals counts as one bet: stocks turn together."""
    parts = []
    for high, low in periods:
        if not high or not low:
            return None
        mean = [sum(t["pnl_r"] for t in side) / len(side) for side in (high, low)]
        parts.append((high, low, mean, len(high) * len(low) / (len(high) + len(low))))
    whole = sum(w for *_, w in parts)
    bets: dict[str, float] = {}
    for high, low, mean, w in parts:
        for side, m, sign in ((high, mean[0], 1), (low, mean[1], -1)):
            for t in side:
                k = t["signal_ts"][:7]
                bets[k] = bets.get(k, 0.0) + sign * w / whole * (t["pnl_r"] - m) / len(side)
    g = len(bets)
    if g < 2:
        return None
    return sum(w * (m[0] - m[1]) for _, _, m, w in parts) / whole, z * math.sqrt(g / (g - 1) * sum(b * b for b in bets.values()))


def summary(trades: list[dict], x: dict | None = None) -> dict:
    """``{groups, checks, verdicts, notes}`` like the other sweep comparisons (R already after costs)."""
    from backend.backtest.turning_points import _block
    x = x or settings()
    bar, split = x["pass_bar"], x["split"]
    done = [t for t in trades if t["status"] == "closed" and t.get("pnl_r") is not None]
    halves = {f"before {split}": [t for t in done if t["signal_ts"][:10] < split],
              f"from {split}": [t for t in done if t["signal_ts"][:10] >= split]}
    first = next(iter(halves.values()))
    groups = {f"All sweeps · {h}": _block(rows, 7, bar["luck_z"]) for h, rows in halves.items()}
    checks, verdicts, same = [], {}, []
    for part, name in PARTS.items():
        values = {points(t, part) for t in done} - {None}
        if len(values) < 2:
            same.append(name)
            continue
        early = [v for t in first if (v := points(t, part)) is not None]
        cut = LEVEL_HIGH if part == "level" else float(x["total_high"]) if part == TOTAL else round(median(early), 1) if early else None
        if cut is None:
            continue
        sides = [([t for t in rows if (points(t, part) or 0) >= cut], [t for t in rows if (points(t, part) or 0) < cut])
                 for rows in halves.values()]
        label = (f"{name} (previous day's low or high, against a swing)" if part == "level"
                 else f"{name} ({cut:g} or more, against the rest)")
        blocks = []
        for h, (high, low) in zip(halves, sides):
            pair = [_block(side, 7, bar["luck_z"]) for side in (high, low)]
            blocks.append(pair)
            groups[f"{name} high · {h}"], groups[f"{name} low · {h}"] = pair
        both = all(b["trades"] for pair in blocks for b in pair)
        found = gap(sides, bar["luck_z"])
        mine = [{"check": f"{label}: at least {bar['min_trades']} trades on each side in both periods",
                 "result": " / ".join(f"{a['trades']} and {b['trades']}" for a, b in blocks),
                 "ok": all(b["trades"] >= bar["min_trades"] for pair in blocks for b in pair)},
                {"check": f"{label}: the high side does better before and from {split}",
                 "result": " / ".join(f"{a['avg_r']:+.3f}R against {b['avg_r']:+.3f}R" for a, b in blocks) if both else "no trades on one side",
                 "ok": both and all(a["avg_r"] > b["avg_r"] for a, b in blocks)},
                {"check": f"{label}: the gap is clearly above luck",
                 "result": f"{found[0]:+.3f}R against ±{found[1]:.3f}" if found else "too few trades",
                 "ok": bool(found) and found[0] > found[1]}]
        if part == TOTAL:
            mine.append({"check": f"{label}: the high side makes money in both periods",
                         "result": " / ".join(f"{a['avg_r']:+.3f}R" if a["trades"] else "no trades" for a, _ in blocks),
                         "ok": both and all(a["avg_r"] > 0 for a, _ in blocks)})
        checks += mine
        verdicts[name] = all(c["ok"] for c in mine)
    return {"groups": groups, "checks": checks, "verdicts": verdicts,
            "notes": [*([f"Same points for every trade, so it can't rank anything and isn't judged: {', '.join(same)}."] if same else []),
                      "These prices were already used to test the sweep's rules, but never its score. Several parts are judged at once, "
                      "so “± luck” is wider than usual.",
                      "A part that passes ranks sweeps better than chance. That alone doesn't make them profitable: look at the high side's "
                      "average too. A pass is a reason to propose a new score, not a live change.",
                      "Today's F&O stocks only: companies that did badly and left the list are missing, which can flatter old results."]}
