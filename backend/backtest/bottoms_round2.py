"""Daily bottoms, round 2 (asked 23 Dec 2026; backtest only, nothing live reads this).

Round 1 (``turning_points``) failed on Jun 2024 - Dec 2026: its best version, daily bottoms with RSI divergence
and ADX falling, made +0.429R after June 2025 and nothing before. This asks whether that rule, or one of five
single changes to it, worked on 2016-2023: daily prices no version of the rule had been tested on.

  current   RSI(14) divergence below the 200-day average, ADX(14) >= 20 and falling two days; 2R target, 20 days
  adx25     ADX at least 25
  rsi30     first RSI low at 30 or below (was 40)
  close2    also a close above the previous two highs within ``confirm_bars`` days, ADX still falling (no DI rule)
  trail     no target: breakeven at 1R, then a trailing stop
  hold40    out after 40 days (was 20)

The list and the pass bar were fixed before the first run. Everything not named above is round 1's rule and is
read from its settings, so the two can't drift apart. Each version is compared with ordinary days on the same
stocks *with the same exit*. Prices are a separate download (interval ``day_long``, one consistently adjusted
series per stock): no live scan and no other backtest reads them. Settings: ``bottoms_round2`` in
config/research.yaml.
"""

from __future__ import annotations

import bisect
import copy
from datetime import date
from types import SimpleNamespace
from typing import Callable

from backend.backtest import turning_points as tp

INTERVAL = "day_long"                    # its own key in the candles table
NO_TARGET_R = 1000.0
MAIN = "current"
VERSIONS = {"current": "Current rules", "adx25": "ADX at least 25", "rsi30": "First RSI low at 30 or below",
            "close2": "Close above the last two highs", "trail": "Trailing stop after 1R, no target",
            "hold40": "40-day limit"}
CONTROLS = {"ordinary": "2R, 20 days", "ordinary_trail": "trailing stop", "ordinary_hold40": "2R, 40 days"}
CONTROL_OF = {"trail": "ordinary_trail", "hold40": "ordinary_hold40"}


def settings() -> dict:
    from backend.research.config import load
    return copy.deepcopy(load()["bottoms_round2"])


def name_of(version: str) -> str:
    return f"b2_{version}"


def base_cfg() -> dict:
    return tp.settings()


def exit_cfg(version: str, base: dict, x: dict) -> dict:
    """Round 1's trade settings with this version's exit."""
    kind = CONTROL_OF.get(version, version)
    if kind == "ordinary_trail":
        return {**base, "target_r": NO_TARGET_R, "exit": x["trail_exit"]}
    if kind == "ordinary_hold40":
        return {**base, "day": {**base["day"], "max_hold_bars": x["hold_days"]}}
    return base


def find_signals(bars: list[dict], base: dict, x: dict) -> list[dict]:
    """Bottoms only. ``t`` is the bar whose close decides; nothing after it is used."""
    from backend.signals.divergence import find_divergences
    from backend.signals.indicators import adx, atr, sma
    if len(bars) < base["trend_sma"]:
        return []
    a, ax = atr(bars, 14), adx(bars, base["adx_period"])
    trend = sma([b["close"] for b in bars], base["trend_sma"])

    def fading(t: int, least: float) -> bool:
        v = ax[t - 2:t + 1]
        return len(v) == 3 and None not in v and v[2] >= least and v[0] > v[1] > v[2]

    def below(t: int) -> bool:
        return trend[t] is not None and bars[t]["close"] < trend[t]

    def divergences(rsi_max: float) -> list[dict]:
        rule = SimpleNamespace(**{**base["divergence"], "bullish_rsi_max": rsi_max}, stop_atr=base["stop_buffer_atr"],
                               uptrend_sma=base["trend_sma"], bullish_context="any", require_trend=False)
        return [g for g in find_divergences(bars, rule, require_trend=False, apply_context=False)
                if g["kind"] == "bullish"]

    out = []

    def add(version: str, g: dict, t: int) -> None:
        if a[t] and below(t):
            out.append({"version": version, "direction": "long", "t": t, "first": g["i1"], "atr": a[t],
                        "stop": g["pivot2_price"] - base["stop_buffer_atr"] * a[t],
                        "adx": round(ax[t], 1) if ax[t] is not None else None, "bars_after_turn": t - g["i2"]})
    for g in divergences(base["divergence"]["bullish_rsi_max"]):
        t0 = g["s"]
        if fading(t0, base["adx_min"]):
            for v in ("current", "trail", "hold40"):     # the same entries; only the exit differs
                add(v, g, t0)
        if fading(t0, x["adx_min"]):
            add("adx25", g, t0)
        for t in range(t0, min(len(bars), t0 + base["confirm_bars"] + 1)):
            if bars[t]["low"] < g["pivot2_price"]:
                break                                    # a new low: this turn failed
            if fading(t, base["adx_min"]) and bars[t]["close"] > max(b["high"] for b in bars[t - 2:t]):
                add("close2", g, t)
                break
    for g in divergences(x["rsi_max"]):
        if fading(g["s"], base["adx_min"]):
            add("rsi30", g, g["s"])
    return out


def control_signals(bars: list[dict], symbol: str, first: int, base: dict) -> list[dict]:
    rows = [s for s in tp.control_signals(bars, "day", symbol, first, base) if s["direction"] == "long"]
    return [{**s, "version": c} for s in rows for c in CONTROLS]


def make_trade(symbol: str, sig: dict, bars: list[dict], cost: float, roll: float, cfgs: dict,
               splits: list[int]) -> tuple[dict | None, str]:
    trade, why = tp.make_trade(symbol, sig, bars, "day", cost, roll, cfgs[sig["version"]], splits)
    if trade is None:
        return None, why
    setup = name_of(sig["version"])
    trade.update(setup=setup, book=f"{setup}:{symbol}")
    if trade["rr"] == NO_TARGET_R:
        trade.update(rr=None, target=None)
    return trade, ""


def check_dates(start: date, end: date, x: dict) -> None:
    if start.isoformat() != x["start"] or end.isoformat() < x["min_end"]:
        raise ValueError(f"this test has fixed dates: set From to {x['start']} and To to {x['min_end']} or later")


def run(start: date, end: date, symbols: list[dict], nifty: list[dict],
        progress: Callable[[str], None] = lambda m: None, daily_only: bool = False, funnel=None) -> list[dict]:
    """Runner for backtest segment ``bottoms_round2``. ``nifty`` (the shorter stored series) is replaced by the
    long one for the regime labels."""
    from backend.marketdata.candles import get_candles
    from backend.marketdata.instruments import spot_instrument
    from backend.research.config import cost_bps
    from backend.signals.cash_swing import avg_turnover
    from backend.signals.regime import label_series, regime_at

    x, base = settings(), base_cfg()
    check_dates(start, end, x)
    inst = spot_instrument("NIFTY")
    nifty = get_candles(inst["instrument_token"], INTERVAL) if inst else []
    loaded = {s["symbol"]: s["spot_token"] for s in symbols}
    if len(nifty) < 300 or nifty[0]["ts"][:10] >= x["start"]:
        raise RuntimeError("older daily prices are missing: press 'Download older daily prices' first")
    cfgs = {v: exit_cfg(v, base, x) for v in (*VERSIONS, *CONTROLS)}
    lo_day, hi_day = start.isoformat(), end.isoformat()
    note = (lambda k: funnel.add(k)) if funnel is not None else (lambda k: None)
    ndates, labels = [b["ts"][:10] for b in nifty], label_series(nifty)
    cost, roll = cost_bps("stock_futures"), cost_bps("roll")
    trades: list[dict] = []
    for n, (symbol, token) in enumerate(loaded.items(), 1):
        bars = [b for b in get_candles(token, INTERVAL) if min(b["open"], b["low"], b["close"]) > 0]
        if len(bars) < base["trend_sma"] + 20:
            note("stocks without enough older history")
            continue
        days = [b["ts"][:10] for b in bars]
        for from_day in (x["start"], x["split"], x["recent"]):     # how much the older years really cover
            if bisect.bisect_left(days, from_day) >= base["trend_sma"]:
                note(f"stocks ready to trade by {from_day}")
        splits = tp.split_bars(bars)
        first = bisect.bisect_left(days, lo_day)
        busy: dict[str, str] = {}
        for sig in find_signals(bars, base, x) + control_signals(bars, symbol, first, base):
            t, setup = sig["t"], name_of(sig["version"])
            if t < first or days[t] > hi_day:
                continue
            note(f"{setup}: signals")
            if avg_turnover(bars[max(0, t - 19):t + 1]) < base["min_turnover_cr"] * 1e7:
                note(f"{setup}: dropped, turnover")
                continue
            if busy.get(setup, "") > bars[t]["ts"]:
                note(f"{setup}: skipped, already in a trade")
                continue
            trade, why = make_trade(symbol, sig, bars, cost, roll, cfgs, splits)
            if trade is None:
                note(f"{setup}: dropped, {why}")
                continue
            busy[setup] = trade["exit_ts"] or tp.NO_TIME_STOP
            i = bisect.bisect_left(ndates, days[t])              # NIFTY's regime known before the day
            main = sig["version"] == MAIN
            trade.update(regime=regime_at(labels, i - 1) if i else None, shadow_setup=not main, eligible=main,
                         shortlisted=main)
            trades.append(trade)
        if n % 10 == 0 or n == len(loaded):
            progress(f"daily bottoms, round 2: {n}/{len(loaded)} stocks")
    trades.sort(key=lambda t: (t["signal_ts"], t["setup"], t["symbol"]))
    return trades


def summary(trades: list[dict], x: dict | None = None) -> dict:
    """Per version: 2016-2023 whole and in halves, then 2024 on; the verdict uses the pass bar in the YAML."""
    x = x or settings()
    z, need = x["pass_bar"]["luck_z"], x["pass_bar"]["min_trades"]
    start, split, recent = x["start"], x["split"], x["recent"]

    def blocks(version: str) -> dict:
        mine = [t for t in trades if t["setup"] == name_of(version)]

        def between(lo: str, hi: str) -> dict:
            return tp._block([t for t in mine if lo <= t["signal_ts"][:10] < hi], 7, z)
        return {"old": between(start, recent), "first": between(start, split), "second": between(split, recent),
                "recent": between(recent, "9999")}
    got = {v: blocks(v) for v in (*VERSIONS, *CONTROLS)}
    rows = []
    for v, label in VERSIONS.items():
        b, c = got[v], got[CONTROL_OF.get(v, "ordinary")]
        avg, margin = b["old"].get("avg_r"), b["old"].get("margin_r")
        halves = [(b["first"], c["first"]), (b["second"], c["second"])]
        checks = {
            f"at least {need} trades in each half": all(p["trades"] >= need for p, _ in halves),
            "profitable after costs in both halves": all(p.get("avg_r", -1) > 0 for p, _ in halves),
            "better than ordinary days in both halves": all(
                o.get("avg_r") is not None and p.get("avg_r", -9) > o["avg_r"] for p, o in halves),
            "2016-2023 average above the luck margin": avg is not None and margin is not None and avg > margin,
            "profitable since 2024": b["recent"].get("avg_r", -1) > 0,
        }
        failed = [k for k, ok in checks.items() if not ok]
        rows.append({"name": label, "control": False, "passed": not failed, "failed": failed, **b})
    rows += [{"name": f"Ordinary days ({label})", "control": True, "passed": None, "failed": [], **got[c]}
             for c, label in CONTROLS.items()]
    return {"rows": rows, "split": split, "recent": recent}
