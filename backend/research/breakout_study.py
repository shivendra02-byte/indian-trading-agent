"""Breakout study (asked 21 Dec 2026): classic Donchian channel rules and the QuantConnect "XAUUSD volatility
squeeze breakout" (a TTM squeeze: Bollinger Bands inside Keltner Channels) on the same markets, the same
cost model and the same split, next to buy-and-hold. Backtest only: never run live, never journaled.

Variants (daily bars; a signal on bar t's close fills at bar t+1's open):
  * ``donchian_20_10``  — close beyond the prior 20-day high / low; stop 2 N (N = ATR(20)); out at the next open
    after a close beyond the prior 10-day opposite extreme (Turtle system 1).
  * ``donchian_55_20``  — the same with 55 / 20 (Turtle system 2).
  * ``donchian_20_always`` — always in: a close beyond the 20-day high goes long, beyond the low goes short
    (the position reverses at the next open); no stop, 1R = 2 N for size only, so a loss can exceed 1R.
  * ``donchian_20_squeeze`` — ``donchian_20_10`` taken only when Bollinger Bands were inside Keltner Channels on
    one of the ``squeeze_within`` bars before the break (does the squeeze add anything to a plain breakout?).
  * ``ttm_squeeze``     — the QuantConnect rules: the squeeze fires (Bollinger back outside Keltner after being
    inside); long when momentum > 0, rising and the close is above the ``trend_sma`` average (short mirrored).
    Stop ``stop_atr`` × ATR(14) trailing behind each close (1R = the first stop), target ``target_atr`` × ATR from
    the entry, out at the next open when momentum turns to the other side of zero.
  * ``ttm_momentum_only`` — the same entries and exits without the squeeze: momentum crossing zero in the
    trend's direction (the squeeze's control).

``ttm_squeeze`` is also run on the stored 1H bars of GOLDM and SILVERM (back-adjusted across rolls; about a
year), the timeframe the QuantConnect backtest used. R is after costs (research.yaml); a doubled-cost run is
reported for the TTM rules. Buy-and-hold = the % change of the continuous series (not back-adjusted, rolls
not charged), shown next to each rule's total R × the 1% risk per trade (not compounded).
"""

from __future__ import annotations

import math
from typing import Callable

from backend.research import config as rcfg
from backend.research.data import daily_bars, segments
from backend.research.rolls import Rolls
from backend.research.stats import stats
from backend.research.trend import _close_trade, _ctx, _excursion, _mark_open, _open_trade, intrabar_exit
from backend.signals.indicators import atr as wilder_atr, sma

VARIANTS = ("donchian_20_10", "donchian_55_20", "donchian_20_always", "donchian_20_squeeze", "ttm_squeeze",
            "ttm_momentum_only")
LABELS = {
    "donchian_20_10": "Donchian 20 / 10 (Turtle 1)",
    "donchian_55_20": "Donchian 55 / 20 (Turtle 2)",
    "donchian_20_always": "Donchian 20, always in",
    "donchian_20_squeeze": "Donchian 20 / 10 after a squeeze",
    "ttm_squeeze": "TTM squeeze (QuantConnect rules)",
    "ttm_momentum_only": "TTM rules without the squeeze",
}
HOURLY_SYMBOLS = ("GOLDM", "SILVERM")
GRID_KEYS = ("bb_mult", "kc_mult", "stop_atr", "target_atr", "trend_sma")


# --- indicators -------------------------------------------------------------------------------

def stdev(values: list[float], n: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    for i in range(n - 1, len(values)):
        win = values[i - n + 1:i + 1]
        m = sum(win) / n
        out[i] = math.sqrt(sum((v - m) ** 2 for v in win) / n)
    return out


def simple_atr(bars: list[dict], n: int) -> list[float | None]:
    """Keltner's ATR: the simple average of the last ``n`` true ranges."""
    tr = [bars[0]["high"] - bars[0]["low"]] + [
        max(b["high"] - b["low"], abs(b["high"] - p["close"]), abs(b["low"] - p["close"]))
        for p, b in zip(bars, bars[1:])]
    return sma(tr, n)


def squeeze_on(bars: list[dict], p: dict) -> list[bool | None]:
    """Bollinger Bands (``length``, ``bb_mult``) inside Keltner Channels (``length``, ``kc_mult`` × simple ATR)."""
    n = int(p.get("length", 20))
    closes = [b["close"] for b in bars]
    mid, sd, rng = sma(closes, n), stdev(closes, n), simple_atr(bars, n)
    out: list[bool | None] = []
    for m, s, r in zip(mid, sd, rng):
        if m is None or s is None or r is None:
            out.append(None)
        else:
            out.append(float(p.get("bb_mult", 2.0)) * s < float(p.get("kc_mult", 1.5)) * r)
    return out


def linreg_next(values: list[float], n: int) -> float:
    """Least-squares line through ``values`` (x = 0..n-1), projected one bar ahead (x = n)."""
    xm = (n - 1) / 2
    ym = sum(values) / n
    sxx = sum((x - xm) ** 2 for x in range(n))
    slope = sum((x - xm) * (y - ym) for x, y in enumerate(values)) / sxx
    return ym + slope * (n - xm)


def momentum(bars: list[dict], n: int) -> list[float | None]:
    """TTM momentum: close − the average of (the ``n``-bar high/low midpoint, the ``n``-bar SMA), smoothed by a
    ``n``-bar linear regression projected one bar ahead."""
    closes = [b["close"] for b in bars]
    avg = sma(closes, n)
    delta: list[float | None] = [None] * len(bars)
    for i in range(n - 1, len(bars)):
        win = bars[i - n + 1:i + 1]
        mid = (max(b["high"] for b in win) + min(b["low"] for b in win)) / 2
        delta[i] = closes[i] - (mid + avg[i]) / 2
    out: list[float | None] = [None] * len(bars)
    for i in range(2 * n - 2, len(bars)):
        win = delta[i - n + 1:i + 1]
        if all(v is not None for v in win):
            out[i] = linreg_next([float(v) for v in win], n)
    return out


# --- one simulator for every variant ----------------------------------------------------------

def _pre(bars: list[dict], p: dict) -> dict:
    n = int(p.get("length", 20))
    sq = squeeze_on(bars, p)
    return {"n20": wilder_atr(bars, 20), "atr": wilder_atr(bars, int(p.get("atr_period", 14))),
            "sq": sq, "mom": momentum(bars, n), "trend": sma([b["close"] for b in bars], int(p.get("trend_sma", 200))),
            "warm": max(int(p.get("trend_sma", 200)), 2 * n, 60) + 2}


def _channel(bars: list[dict], i: int, days: int) -> tuple[float, float] | None:
    if i < days:
        return None
    win = bars[i - days:i]
    return max(b["high"] for b in win), min(b["low"] for b in win)


def entry_signal(variant: str, bars: list[dict], i: int, p: dict, pre: dict) -> tuple[int, float | None, dict]:
    """(side +1/-1/0, 1R in points, detail) on bar ``i``'s close."""
    close = bars[i]["close"]
    if variant.startswith("donchian"):
        days = 55 if variant == "donchian_55_20" else 20
        ch, n = _channel(bars, i, days), pre["n20"][i]
        if ch is None or n is None:
            return 0, None, {}
        side = 1 if close > ch[0] else -1 if close < ch[1] else 0
        if side and variant == "donchian_20_squeeze":
            within = int(p.get("squeeze_within", 5))
            if not any(pre["sq"][j] for j in range(max(0, i - within), i)):
                return 0, None, {}
        return side, 2.0 * n, {"channel_high": round(ch[0], 2), "channel_low": round(ch[1], 2), "n": round(n, 2)}
    mom, trend, a = pre["mom"], pre["trend"], pre["atr"][i]
    if mom[i] is None or mom[i - 1] is None or trend[i] is None or a is None:
        return 0, None, {}
    if variant == "ttm_squeeze":
        fired = pre["sq"][i - 1] is True and pre["sq"][i] is False
    else:
        fired = (mom[i] > 0 >= mom[i - 1]) or (mom[i] < 0 <= mom[i - 1])
    if not fired:
        return 0, None, {}
    if mom[i] > 0 and mom[i] > mom[i - 1] and close > trend[i]:
        side = 1
    elif mom[i] < 0 and mom[i] < mom[i - 1] and close < trend[i]:
        side = -1
    else:
        return 0, None, {}
    return side, float(p.get("stop_atr", 3.5)) * a, {"momentum": round(mom[i], 2), "atr": round(a, 2)}


def exit_signal(variant: str, bars: list[dict], i: int, side: int, pre: dict) -> bool:
    """Exit at the next open after bar ``i``'s close (the stop and target are checked inside the bar)."""
    if variant == "donchian_20_always":
        return False                  # only a reversal ends a trade
    if variant.startswith("donchian"):
        ch = _channel(bars, i, 20 if variant == "donchian_55_20" else 10)
        return ch is not None and (bars[i]["close"] < ch[1] if side > 0 else bars[i]["close"] > ch[0])
    m = pre["mom"][i]
    return m is not None and (m < 0 if side > 0 else m > 0)


def simulate(variant: str, bars: list[dict], p: dict, symbol: str, ctx: dict, start: str | None = None,
             end: str | None = None) -> list[dict]:
    pre = _pre(bars, p)
    ts = [b["ts"] for b in bars]
    daily = p.get("_timeframe", "day") == "day"
    stamp = (lambda k: ts[k][:10]) if daily else (lambda k: ts[k][:16].replace("T", " "))
    trailing = variant.startswith("ttm")
    target_atr = p.get("target_atr")
    trades: list[dict] = []
    pos: dict | None = None
    stop = 0.0

    def close_at(k: int, price: float, reason: str) -> None:
        nonlocal pos
        t = _close_trade(pos, price, ts[k][:10], reason, ctx)
        t["exit_ts"] = stamp(k)
        trades.append(t)
        pos = None

    def open_at(k: int, side: int, risk: float, detail: dict, signal_k: int) -> None:
        nonlocal pos, stop
        pos = _open_trade(symbol, "long" if side > 0 else "short", ts[k][:10], bars[k]["open"], risk, ctx,
                          {"variant": variant, "signal": stamp(signal_k), **detail})
        pos["entry_ts"] = stamp(k)
        if variant == "donchian_20_always":
            pos["stop"] = None
        if trailing and target_atr:
            a = pre["atr"][signal_k] or 0.0
            pos["target"] = round(pos["entry_price"] + side * float(target_atr) * a, 2)
        else:
            pos["target"] = None
        stop = pos["stop"] if pos["stop"] is not None else 0.0

    for i in range(pre["warm"], len(bars) - 1):
        if pos is not None:
            side = 1 if pos["direction"] == "long" else -1
            if pos["stop"] is not None:
                hit = intrabar_exit(pos, bars[i], stop)
                if hit:
                    close_at(i, hit[0], hit[1])
                    continue
            _excursion(pos, bars[i]["close"])
            if trailing and pre["atr"][i]:
                level = bars[i]["close"] - side * float(p.get("stop_atr", 3.5)) * pre["atr"][i]
                stop = max(stop, level) if side > 0 else min(stop, level)
            if variant == "donchian_20_always":
                new, risk, detail = entry_signal(variant, bars, i, p, pre)
                if new and new != side:
                    close_at(i + 1, bars[i + 1]["open"], "reverse")
                    if not (end and ts[i + 1][:10] > end):
                        open_at(i + 1, new, risk, detail, i)
                continue
            if exit_signal(variant, bars, i, side, pre):
                close_at(i + 1, bars[i + 1]["open"], "channel_exit" if variant.startswith("donchian")
                         else "momentum_fade")
            continue
        if end and ts[i][:10] > end:
            break
        side, risk, detail = entry_signal(variant, bars, i, p, pre)
        if not side or not risk or risk <= 0:
            continue
        if (side > 0 and not p.get("long_enabled", True)) or (side < 0 and not p.get("short_enabled", True)):
            continue
        if start and ts[i + 1][:10] < start:
            continue
        open_at(i + 1, side, risk, detail, i)
    if pos is not None:
        trades.append(_mark_open(pos, bars[-1]["close"], ts[-1][:10], stop, ctx))
    for t in trades:
        if t.get("stop") is None and variant == "donchian_20_always":
            t["extra"]["note"] = "no stop: 1R = 2 N for size only"
    return trades


# --- runs ---------------------------------------------------------------------------------------

def _bars(symbol: str, timeframe: str) -> list[dict]:
    if timeframe == "day":
        return daily_bars(symbol)
    from backend.research.classic_1h import hourly_series
    return hourly_series(symbol)


def run_variant(variant: str, p: dict, start: str | None, end: str | None, symbols: list[str],
                timeframe: str = "day", cost_mult: float = 1.0,
                bars_for: Callable[[str, str], list[dict]] | None = None) -> list[dict]:
    bars_for = bars_for or _bars
    p = {**p, "_timeframe": timeframe}
    gap = int(p.get("max_gap_days", 10)) if timeframe == "day" else int(p.get("max_gap_days_1h", 5))
    out: list[dict] = []
    for symbol in symbols:
        bars = bars_for(symbol, timeframe)
        ctx = _ctx(symbol)
        ctx["cost_bps"] *= cost_mult
        ctx["roll_bps"] *= cost_mult
        if timeframe == "day":           # the 1H series is already adjusted for contract changes
            ctx["rolls"] = Rolls(symbol)
        parts = segments(bars, gap) if gap else [bars]
        for n, part in enumerate(parts, 1):
            if len(part) > 260:
                out += simulate(variant, part, p, symbol, {**ctx, "data_gap": n < len(parts)}, start, end)
    return out


def buy_and_hold(symbols: list[str], start: str | None, end: str | None, split: str | None,
                 bars_for: Callable[[str, str], list[dict]] | None = None) -> dict:
    """% change of each continuous daily series over the period (and before / after the split)."""
    bars_for = bars_for or _bars

    def change(bars: list[dict], a: str | None, b: str | None) -> float | None:
        sel = [x for x in bars if (not a or x["ts"][:10] >= a) and (not b or x["ts"][:10] < b)]
        return round(100 * (sel[-1]["close"] / sel[0]["close"] - 1), 1) if len(sel) > 1 else None

    out = {}
    for sym in symbols:
        bars = [b for b in bars_for(sym, "day") if not end or b["ts"][:10] <= end]
        out[sym] = {"all": change(bars, start, None),
                    "train": change(bars, start, split) if split else None,
                    "test": change(bars, split, None) if split else None}
    return out


def _table(trades: list[dict], split: str | None) -> dict:
    closed = [t for t in trades if t.get("status") == "closed"]
    row = {"all": stats(trades), "by_symbol": {}, "by_direction": {}}
    if split:
        row["train"] = stats(t for t in closed if str(t["entry_date"]) < split)
        row["test"] = stats(t for t in closed if str(t["entry_date"]) >= split)
    for sym in sorted({t["symbol"] for t in closed}):
        mine = [t for t in closed if t["symbol"] == sym]
        row["by_symbol"][sym] = {"all": stats(mine)}
        if split:
            row["by_symbol"][sym]["train"] = stats(t for t in mine if str(t["entry_date"]) < split)
            row["by_symbol"][sym]["test"] = stats(t for t in mine if str(t["entry_date"]) >= split)
    for d in ("long", "short"):
        row["by_direction"][d] = stats(t for t in closed if t["direction"] == d)
    return row


def backtest(params: dict, progress: Callable[[str], None] | None = None,
             bars_for: Callable[[str, str], list[dict]] | None = None) -> dict:
    p = {**rcfg.strategy("breakout_study"), **(params.get("overrides") or {})}
    start, end, split = params.get("start_date"), params.get("end_date"), params.get("split_date")
    symbols = list(p["instruments"])
    tables, main = {}, []
    for n, v in enumerate(VARIANTS, 1):
        trades = run_variant(v, p, start, end, symbols, bars_for=bars_for)
        tables[v] = {"label": LABELS[v], **_table(trades, split)}
        if v == p.get("main_variant", "ttm_squeeze"):
            main = trades
        if progress:
            progress(f"daily rules {n}/{len(VARIANTS)}")
    extra: dict = {"variants": tables, "buy_hold": buy_and_hold(symbols, start, end, split, bars_for),
                   "risk_pct": float(rcfg.load().get("risk_pct", 1.0))}
    double = run_variant("ttm_squeeze", p, start, end, symbols, cost_mult=2.0, bars_for=bars_for)
    extra["ttm_double_costs"] = stats(double)
    hourly_syms = [s for s in p.get("hourly_instruments", HOURLY_SYMBOLS)]
    if progress:
        progress("TTM squeeze on 1H bars")
    try:
        h = run_variant("ttm_squeeze", p, None, end, hourly_syms, timeframe="1h", bars_for=bars_for)
        h2 = run_variant("ttm_squeeze", p, None, end, hourly_syms, timeframe="1h", cost_mult=2.0, bars_for=bars_for)
        first = min((t["entry_date"] for t in h), default=None)
        extra["hourly"] = {"from": first, **_table(h, None), "double_costs": stats(h2)}
    except Exception as exc:          # no hourly series: the daily study stands alone
        extra["hourly"] = {"error": f"{type(exc).__name__}: {exc}"[:200]}
    from backend.research.trend import sizing_table
    extra["sizing"] = sizing_table(main)
    grid_rows = []
    grid = {k: v for k, v in (params.get("grid") or {}).items() if k in GRID_KEYS and v}
    if grid:
        from itertools import product
        combos = list(product(*grid.values()))
        for n, combo in enumerate(combos, 1):
            g = {**p, **dict(zip(grid.keys(), combo))}
            rows = run_variant("ttm_squeeze", g, start, end, symbols, bars_for=bars_for)
            grid_rows.append({"params": dict(zip(grid.keys(), combo)), **stats(rows)})
            if progress:
                progress(f"grid {n}/{len(combos)}")
    return {"trades": main, "grid": grid_rows, "settings": p, "extra": extra}


def status() -> dict:
    return {"settings": rcfg.strategy("breakout_study"), "note": "backtest only — nothing runs live"}


LIMITS = [
    "Backtest only: nothing here runs live, sends an alert or is journaled.",
    "Daily: the continuous daily series (MCX front contract joined at expiry; the price jump between contracts is "
    "taken out of each result since 28 Dec 2026, not out of the buy-and-hold line; one roll cost a month); NIFTY / BANKNIFTY on the index. Holes longer than max_gap_days close the trade at the last price.",
    "1H: GOLDM / SILVERM stitched 1H bars (back-adjusted across rolls), only about a year — too short to judge alone.",
    "Signals on a bar's close fill at the next bar's open; stop / target inside the bar, stop first when both "
    "are touched. Costs from research.yaml (a model); a doubled-cost run is shown for the TTM rules.",
    "QuantConnect risked 5% per trade with up to 10x leverage on spot gold, with no fees; here every trade is 1R and "
    "returns are total R × 1% (not compounded), so the two are not comparable in % terms.",
    "Buy-and-hold is the % change of the continuous series, without roll costs or leverage.",
]


def entry() -> dict:
    return {"key": "breakout_study", "page": "trend", "kind": "trades", "live_after": "none", "hourly": False,
            "live": lambda today=None, group=None: {"status": "skipped", "reason": "backtest only"},
            "backtest": lambda params, progress=None: backtest(params, progress),
            "status": status, "limitations": LIMITS}
