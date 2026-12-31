"""The liquidity sweep's last test, on 2016-2021 prices (asked 31 Dec 2026; backtest only, no live rule reads this).

No sweep rule was chosen or tested on these prices. Five versions, each with its own book (one open trade per stock):

  now        today's live stock-futures rules (``sweep_older.find_sweeps``)
  buys       only the buys, and only while NIFTY's daily regime before the day is in ``trend_regimes``
  buys_day   the same trades, closed at that day's last bar at the latest
  fvg        sweep, then a break of structure (BOS), then a limit order in the fair value gap (FVG) the move left
  bos        comparison only: the same sweeps and breaks, entered at once at the break's close

BOS and FVG, for a buy (sells are the mirror), from a sweep today's rules take, in any market:

1. BOS: within ``bos_bars`` 1H bars, a close above the last confirmed swing high before the sweep that is still above
   price. The setup is over if price first trades at the stop or closes below the sweep's low.
2. FVG: three candles of the same day, from the sweep bar on, where the third's low is above the first's high; the middle
   one is at the latest the BOS bar. Price has not been back to the gap yet. Of several, the one with the largest
   middle candle. A gap whose middle candle is the BOS bar is known one bar later, and so is its order.
3. Entry: a limit order at the gap's upper edge for ``gap_bars`` bars, cancelled once price reaches the target first.
4. Stop: 0.25 ATR below the sweep's low, as live; target 2R from the entry; then the live exit. The live stop limits
   apply to the new entry (at least 1% away, at most 3 ATR). The holding time counts from the day of the order.

All R are after stock-futures costs. Prices: 1H bars are a separate download (interval ``60minute_2016``), read by
nothing live; the daily bars are the ``day_long`` series.

Settings, dates, versions and the pass bar: ``sweep_2016`` in config/research.yaml, fixed before the first run.
"""

from __future__ import annotations

import bisect
import copy
from datetime import date, timedelta
from typing import Callable, Sequence

HOURLY, DAILY = "60minute_2016", "day_long"
MAIN, CONTROL = "now", "bos"
NAMES = {MAIN: "Today's rules", "buys": "Buys only, in a strong uptrend", "buys_day": "The same, closed the same day",
         "fvg": "Sweep + BOS + FVG", CONTROL: "Comparison: sweep + BOS, entered at once"}


def settings() -> dict:
    from backend.research.config import load
    return copy.deepcopy(load()["sweep_2016"])


def setup_of(version: str) -> str:
    return f"sweep16_{version}"


def find_bos(hourly: Sequence[dict], j: int, s: int, stop: float, extreme: float, lookback: int, bars: int) -> int | None:
    """The bar that breaks structure after the sweep at bar ``j`` (``s``: 1 buy, -1 sell), or None."""
    from backend.signals.indicators import swing_points
    highs, lows = swing_points(hourly[max(0, j - lookback):j], 2)
    close = hourly[j]["close"]
    levels = [price for _, price in (highs if s > 0 else lows) if s * (price - close) > 0]
    if not levels:
        return None
    for b in range(j + 1, min(len(hourly), j + bars + 1)):
        bar = hourly[b]
        if s * ((bar["low"] if s > 0 else bar["high"]) - stop) <= 0 or s * (bar["close"] - extreme) < 0:
            return None
        if s * (bar["close"] - levels[-1]) > 0:
            return b
    return None


def _edge(hourly: Sequence[dict], m: int, s: int) -> float | None:
    """The near edge of the fair value gap around middle candle ``m``, or None. An overnight jump is not a gap here."""
    first, third = hourly[m - 1], hourly[m + 1]
    if first["ts"][:10] != third["ts"][:10]:
        return None
    near, far = (third["low"], first["high"]) if s > 0 else (third["high"], first["low"])
    return near if s * (near - far) > 0 else None


def _back(bar: dict, level: float, s: int) -> bool:
    return bar["low"] <= level if s > 0 else bar["high"] >= level


def find_gap(hourly: Sequence[dict], j: int, b: int, s: int) -> tuple[int, float] | None:
    """(bar at whose close the order is placed, entry price) for a sweep at ``j`` and a BOS at ``b``, or None.
    Point in time: at bar ``b`` only gaps whose third candle has closed are known."""
    def size(m: int) -> float:
        return hourly[m]["high"] - hourly[m]["low"]
    known = [(size(m), m, e) for m in range(j + 1, b) for e in [_edge(hourly, m, s)]
             if e is not None and not any(_back(hourly[i], e, s) for i in range(m + 2, b + 1))]
    first = max(known) if known else None
    if b + 1 < len(hourly):
        if first and _back(hourly[b + 1], first[2], s):
            return b, first[2]                                     # filled before the BOS bar's own gap is known
        e = _edge(hourly, b, s)
        if e is not None and (not first or size(b) > first[0]):
            return b + 1, e
    return (b, first[2]) if first else None


def _until(path: Sequence[dict], bars: int) -> str:
    return path[bars]["ts"] if len(path) > bars else "9999"


def gap_until(path: Sequence[dict], c: dict, bars: int) -> str:
    """When the limit order ends: after ``bars`` bars, or at the bar that reaches the target before the entry. A bar
    that touches both counts as the target first, unless it opened at the entry or also hit the stop."""
    s = 1 if c["direction"] == "long" else -1
    for b in path[:bars]:
        filled = _back(b, c["entry"], s)
        if s * ((b["high"] if s > 0 else b["low"]) - c["target"]) >= 0 and s * (b["open"] - c["entry"]) > 0 \
                and not _back(b, c["stop"], s):
            return b["ts"]
        if filled:
            break
    return _until(path, bars)


def stock_trades(symbol: str, hourly: list[dict], daily: list[dict], p: dict, x: dict, rule: dict, entry_bars: int,
                 cost_bps: float, nifty: tuple[list[str], list], note: Callable[[str], None] = lambda k: None) -> list[dict]:
    """Every version's trades of one stock, in time order, one open trade per version."""
    from backend.backtest.batch import cost_r
    from backend.backtest.engine import _record, _simulate, mark_eod
    from backend.backtest.sweep_older import entry_until, find_sweeps, sessions_of
    from backend.backtest.turning_points import split_bars
    from backend.signals.indicators import atr
    from backend.signals.regime import regime_at
    found = find_sweeps(hourly, daily, p, x, nifty, note)
    if not found:
        return []
    atrs, sessions, splits = atr(hourly, int(p["atr_period"])), sessions_of(hourly), split_bars(hourly)
    # version -> (bar of the signal, signal, path, order ends, last holding day, market regime)
    signals: dict[str, list[tuple]] = {v: [] for v in NAMES}

    def after(t: int, c: dict, level: float, version: str) -> None:
        """A BOS / FVG order placed at the close of bar ``t``."""
        s, day = (1 if c["direction"] == "long" else -1), hourly[t]["ts"][:10]
        risk = s * (level - c["stop"])
        if day > x["end"] or day in x["event_days"]:
            return
        if risk <= 0 or 100 * risk / level < p["min_stop_pct"] or risk > p["max_stop_atr"] * atrs[t]:
            note(f"{version}: stop too close or too wide")
            return
        row = {**c, "entry": round(level, 2), "target": round(level + s * p["target_r"] * risk, 2), "atr": round(atrs[t], 4)}
        last = sessions[bisect.bisect_left(sessions, day):][:int(p["max_hold_trading_days"])][-1]
        n = bisect.bisect_right([b["ts"][:10] for b in hourly[t + 1:t + 80]], last)
        path = mark_eod(hourly[t + 1:t + 1 + n])
        if not path or any(t < i <= t + n for i in splits):
            return
        if version == "fvg" and s * (hourly[t]["close"] - row["target"]) >= 0:
            return
        before = bisect.bisect_left(nifty[0], day)
        signals[version].append((t, row, path, gap_until(path, row, x["gap_bars"]) if version == "fvg" else _until(path, entry_bars),
                                 last, regime_at(nifty[1], before - 1) if before else None))
    for f in found:
        j, c, path = f["j"], f["c"], f["path"]
        day, until = hourly[j]["ts"][:10], entry_until(hourly[j]["ts"], entry_bars)
        signals["now"].append((j, c, path, until, f["last"], f["market"]))
        if c["direction"] == "long" and f["market"] in x["trend_regimes"]:
            signals["buys"].append((j, c, path, until, f["last"], f["market"]))
            if today := [b for b in path if b["ts"][:10] == day]:
                signals["buys_day"].append((j, c, today, until, day, f["market"]))
        s, extreme = (1 if c["direction"] == "long" else -1), c["pattern"]["extreme"]
        # the live stop, without its widening for a sweep that closed very near its low
        c = {**c, "stop": round(extreme - s * p["stop_buffer_atr"] * c["atr"], 2)}
        b = find_bos(hourly, j, s, c["stop"], extreme, int(p["level_lookback"]), int(x["bos_bars"]))
        if b is None:
            note("no break of structure after the sweep")
            continue
        after(b, c, hourly[b]["close"], CONTROL)
        gap = find_gap(hourly, j, b, s)
        if gap is None:
            note("break of structure without a fair value gap")
            continue
        after(gap[0], c, gap[1], "fvg")
    out = []
    for version, rows in signals.items():
        busy = ""
        for t, c, path, until, last, market in sorted(rows, key=lambda r: (r[0], -r[1]["score"])):
            ts = hourly[t]["ts"]
            if busy > ts:
                continue
            o = _simulate({**c, "exit_rule": rule}, path, until, date.fromisoformat(last), "stock_futures")
            if o["status"] == "closed":
                busy = o["exit_ts"]
            elif o["status"] == "open":
                busy = "9999"
            cost, main = cost_r(c["entry"], c["stop"], cost_bps) or 0.0, version == MAIN
            r = _record({**c, "regime": market}, symbol, ts, "passed", o)
            gross = r["pnl_r"]
            r.update(setup=setup_of(version), book=f"{setup_of(version)}:{symbol}", pnl_r_gross=gross, cost_r=round(cost, 3),
                     pnl_r=round(gross - cost, 3) if gross is not None else None, trail_pnl_r=None, fixed_pnl_r=None,
                     stop_type="beyond the sweep extreme", shadow_setup=not main, eligible=main, shortlisted=main)
            out.append(r)
    return out


def check_prices(symbols: list[dict], x: dict) -> None:
    """Refuses to run on part of the prices: this test gets one try."""
    from backend.marketdata.candles import first_stored, last_stored
    start, end = x["start"], x["end"]
    near = (date.fromisoformat(start) + timedelta(days=31)).isoformat()
    span = {s["symbol"]: [str(v)[:10] if v else None for v in (first_stored(s["spot_token"], DAILY), first_stored(s["spot_token"], HOURLY),
                                                               last_stored(s["spot_token"], HOURLY))] for s in symbols}
    traded = [v for v in span.values() if v[0] and v[0] < end]           # listed by then
    early = [v for v in traded if v[0] <= start]
    ready = [v for v in traded if v[1] and v[2] >= end[:8] + "01"]
    share = x["min_ready_share"]
    if sum(1 for v in span.values() if v[0]) < share * len(span) or not traded or len(ready) < share * len(traded):
        raise RuntimeError(f"1H prices are ready for only {len(ready)} of {len(traded) or len(span)} stocks: press 'Download 2016–2021 1H prices' first")
    from_start = sum(1 for v in early if v[1] and v[1] <= near)
    if from_start < share * len(early):
        raise RuntimeError(f"Zerodha's 1H prices reach back to {start} for only {from_start} of {len(early)} stocks, so the first half can't be judged")


def run(start: date, end: date, symbols: list[dict], nifty: list[dict], progress: Callable[[str], None] = lambda m: None,
        daily_only: bool = False, funnel=None) -> list[dict]:
    """Runner for backtest segment ``sweep_2016``. ``nifty`` (the short stored series) is replaced by the long one."""
    from backend.backtest.batch import COST_KIND
    from backend.backtest.engine import _sweep_settings
    from backend.backtest.sweep_older import check_dates
    from backend.decision.config import instrument_or_live
    from backend.marketdata.candles import get_candles
    from backend.marketdata.instruments import spot_instrument
    from backend.research.config import cost_bps
    from backend.signals import liquidity_sweep
    from backend.signals.regime import label_series
    x, p = settings(), _sweep_settings()
    check_dates(start, end, x)
    if not p or "sweep_range" not in p["setups"]:
        raise RuntimeError("the liquidity sweep is not enabled in this rule set")
    note = (lambda k: funnel.add(k)) if funnel is not None else (lambda k: None)
    check_prices(symbols, x)
    inst = spot_instrument("NIFTY")
    long_nifty = get_candles(inst["instrument_token"], DAILY) if inst else []
    if not long_nifty or long_nifty[0]["ts"][:10] >= x["start"]:
        raise RuntimeError("NIFTY's older daily prices are missing: press 'Download 2016–2021 1H prices' first")
    market = ([b["ts"][:10] for b in long_nifty], label_series(long_nifty))
    entry_bars = int((instrument_or_live("stock_futures").model_extra or {}).get("entry_valid_bars", 2))
    rule = liquidity_sweep.exit_rule("stock_futures", p)
    trades = []
    for n, stock in enumerate(symbols, 1):
        hourly = get_candles(stock["spot_token"], HOURLY)
        daily = [b for b in get_candles(stock["spot_token"], DAILY) if min(b["open"], b["low"], b["close"]) > 0]
        if hourly and daily:
            note("stocks with 1H prices")
            trades += stock_trades(stock["symbol"], hourly, daily, p, x, rule, entry_bars,
                                   cost_bps(COST_KIND["sweep_proxy"]), market, note)
        if n % 5 == 0 or n == len(symbols):
            progress(f"liquidity sweep on 2016-2021: {n}/{len(symbols)} stocks")
    trades.sort(key=lambda t: (t["signal_ts"], t["setup"], t["symbol"]))
    return trades


def summary(trades: list[dict], x: dict | None = None) -> dict:
    """``{groups, checks, verdicts, notes}`` like the other sweep comparisons (R already after costs)."""
    from backend.backtest.turning_points import _block
    x = x or settings()
    bar, split = x["pass_bar"], x["split"]
    halves, groups, got = ("before", "after"), {}, {}
    for v, name in NAMES.items():
        mine = [t for t in trades if t["setup"] == setup_of(v)]

        def one(part: list[dict]) -> dict:       # a month of signals counts as one bet: stocks turn together
            return {**_block(part, 7, bar["luck_z"]), "still_open": sum(1 for t in part if t["status"] == "open")}
        g = got[v] = {"all": one(mine), "before": one([t for t in mine if t["signal_ts"][:10] < split]),
                      "after": one([t for t in mine if t["signal_ts"][:10] >= split]),
                      "rest": sum(sorted(t["pnl_r"] for t in mine if t["status"] == "closed")[:-bar["best_trades"]])}
        groups[f"{name} · whole period"] = g["all"]
        groups[f"{name} · before {split}"], groups[f"{name} · from {split}"] = g["before"], g["after"]

    def pair(g: dict) -> str:
        return " / ".join(f"{g[k]['avg_r']:+.3f}R" if g[k]["trades"] else "no trades" for k in halves)

    def beats(g: dict, other: dict) -> bool:
        return all(g[k]["trades"] and other[k]["trades"] and g[k]["avg_r"] > other[k]["avg_r"] for k in halves)
    checks, verdicts = [], {}
    for v, name in NAMES.items():
        if v == CONTROL:
            continue
        g, whole = got[v], got[v]["all"]
        margin = whole.get("margin_r")
        mine = [{"check": f"{name}: at least {bar['min_trades']} trades", "result": f"{whole['trades']}",
                 "ok": whole["trades"] >= bar["min_trades"]},
                {"check": f"{name}: profit after costs before and after {split}", "result": pair(g),
                 "ok": all((g[k].get("avg_r") or 0) > 0 for k in halves)},
                {"check": f"{name}: still a profit without its {bar['best_trades']} best trades", "result": f"{g['rest']:+.1f}R",
                 "ok": g["rest"] > 0},
                {"check": f"{name}: average clearly above luck",
                 "result": f"{whole['avg_r']:+.3f}R against ±{margin}" if margin is not None else "too few trades",
                 "ok": margin is not None and whole["avg_r"] > margin}]
        if v != MAIN:
            mine.append({"check": f"{name}: better a trade than today's rules, before and after {split}",
                         "result": f"{pair(g)} (today's rules {pair(got[MAIN])})", "ok": beats(g, got[MAIN])})
        if v == "fvg":
            mine.append({"check": f"{name}: better a trade than entering at the BOS, before and after {split}",
                         "result": f"{pair(g)} (at the BOS {pair(got[CONTROL])})", "ok": beats(g, got[CONTROL])})
        checks += mine
        verdicts[name] = all(c["ok"] for c in mine)
    return {"groups": groups, "checks": checks, "verdicts": verdicts,
            "notes": ["All results are after costs. “± luck” is wider here than in the other tests because four versions are "
                      "judged at once. A pass means paper trading on futures next, not proof.",
                      "Today's F&O stocks only: companies that did badly and left the list are missing, which can flatter old results, "
                      "buys above all."]}
