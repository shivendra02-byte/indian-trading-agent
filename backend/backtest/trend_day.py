"""Trend-day futures backtest (asked 16 Dec 2026; backtest only, nothing live reads this).

Why: every live futures setup takes its direction from NIFTY's *daily* regime, so a hard fall
inside a daily uptrend can't be traded. This tests a strategy that reads the day itself.

The day (NIFTY, 10-minute closes, point in time) is a trend day from the first close that is
  1. beyond the first hour's range,
  2. on the same side of yesterday's close,
  3. on a day whose range so far is ``min_range_ratio`` × the usual range by that time of day, and
  4. backed by ``min_breadth_pct`` % of the liquid F&O stocks trading the same side of their own
     previous close.
One signal per day. It trades NIFTY, BANKNIFTY (when beyond its own first hour too) and the
``stocks_per_day`` weakest (strongest) stocks vs NIFTY that are beyond their own first hour.
Entry at the next bar's open, stop ``stop_atr`` daily ATR, breakeven at 1R and then a trail, no
target, always out by ``exit_time``.

Control: NIFTY's first close beyond its first hour on the same side of yesterday's close, with
neither filter 3 nor 4. If the control does as well, the "trend day" idea adds nothing.

Results are after costs (``cost_bps``). Settings: ``trend_day`` in config/research.yaml.
"""

from __future__ import annotations

import bisect
from collections import Counter
from datetime import date, datetime, timedelta
from typing import Any, Callable

BAR_MINUTES = 10
INDEX, STOCK, CONTROL = "trend_day_index", "trend_day_stock", "first_hour_break"
# why a day was not a trend day: the furthest check any of its bars reached
REASONS = ("no close beyond the first hour and yesterday's close", "range so far not unusually large",
           "too few stocks with 10-minute bars", "breadth below the minimum")
NO_TARGET_R = 50.0   # the simulator needs a target; this one is never reached in a session


def settings() -> dict:
    from backend.research.config import load
    x = load().get("trend_day") or {}
    return {
        "history_enabled": bool(x.get("history_enabled", True)),
        "candidate_pool": int(x.get("candidate_pool", 120)),
        "first_hour_bars": int(x.get("first_hour_bars", 6)),
        "range_days": int(x.get("range_days", 14)),
        "min_range_ratio": float(x.get("min_range_ratio", 1.5)),
        "min_breadth_pct": float(x.get("min_breadth_pct", 70)),
        "min_breadth_stocks": int(x.get("min_breadth_stocks", 50)),
        "last_signal": str(x.get("last_signal", "13:45")),
        "exit_time": str(x.get("exit_time", "15:15")),
        "stocks_per_day": int(x.get("stocks_per_day", 3)),
        "max_stock_move_atr": float(x.get("max_stock_move_atr", 2.5)),
        "atr_period": int(x.get("atr_period", 14)),
        "stop_atr": float(x.get("stop_atr", 0.5)),
        "breakeven_at_r": float(x.get("breakeven_at_r", 1.0)),
        "trail_atr": float(x.get("trail_atr", 0.5)),
        "skip_event_days": bool(x.get("skip_event_days", True)),
    }


# --- the day ---------------------------------------------------------------------------------

def bar_end(ts: str) -> str:
    return (datetime.fromisoformat(ts) + timedelta(minutes=BAR_MINUTES)).strftime("%H:%M")


def split_days(bars: list[dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for b in bars:
        out.setdefault(b["ts"][:10], []).append(b)
    return out


def complete_opening(day_bars: list[dict], n: int) -> bool:
    """The first ``n`` bars are there, start at 09:15 and have no hole."""
    return (len(day_bars) > n and day_bars[0]["ts"][11:16] == "09:15"
            and bar_end(day_bars[n - 1]["ts"]) == f"{(555 + n * BAR_MINUTES) // 60:02d}:{(555 + n * BAR_MINUTES) % 60:02d}")


def first_hour(day_bars: list[dict], n: int) -> tuple[float, float]:
    return max(b["high"] for b in day_bars[:n]), min(b["low"] for b in day_bars[:n])


def range_by_time(day_bars: list[dict]) -> dict[str, float]:
    """Bar start time → the day's high − low up to and including that bar."""
    out, hi, lo = {}, float("-inf"), float("inf")
    for b in day_bars:
        hi, lo = max(hi, b["high"]), min(lo, b["low"])
        out[b["ts"][11:16]] = hi - lo
    return out


def usual_range(previous: list[dict[str, float]], t: str, min_days: int) -> float | None:
    vals = [p[t] for p in previous if t in p]
    return sum(vals) / len(vals) if len(vals) >= min_days else None


def side_of(close: float, hi: float, lo: float, prev_close: float) -> int:
    """+1 / −1 when the close is beyond the first hour AND on that side of yesterday's close."""
    if close > hi and close > prev_close:
        return 1
    if close < lo and close < prev_close:
        return -1
    return 0


def find_signals(day_bars: list[dict], prev_close: float, previous_ranges: list[dict[str, float]],
                 breadth: dict[str, tuple[int, int, int]], cfg: dict) -> dict[str, Any]:
    """``{"signal": {...} | None, "control": {...} | None, "reason": str}`` for one NIFTY day.

    ``breadth``: full bar ts → (stocks above, stocks below, stocks counted) at that bar's close.
    ``reason`` is the furthest check the day passed when there is no signal."""
    n = cfg["first_hour_bars"]
    hi, lo = first_hour(day_bars, n)
    ranges = range_by_time(day_bars)
    control = None
    furthest = 0
    for j in range(n, len(day_bars) - 1):
        b = day_bars[j]
        if bar_end(b["ts"]) > cfg["last_signal"]:
            break
        s = side_of(b["close"], hi, lo, prev_close)
        if not s:
            continue
        t = b["ts"][11:16]
        usual = usual_range(previous_ranges, t, max(1, cfg["range_days"] // 2))
        ratio = ranges[t] / usual if usual else None
        above, below, counted = breadth.get(b["ts"], (0, 0, 0))
        pct = 100.0 * (above if s > 0 else below) / counted if counted else None
        info = {"index": j, "side": s, "range_ratio": round(ratio, 2) if ratio else None,
                "breadth_pct": round(pct, 1) if pct is not None else None}
        if control is None:
            control = info
        furthest = max(furthest, 1)
        if ratio is None or ratio < cfg["min_range_ratio"]:
            continue
        if counted < cfg["min_breadth_stocks"]:
            furthest = max(furthest, 2)
            continue
        if pct < cfg["min_breadth_pct"]:
            furthest = max(furthest, 3)
            continue
        return {"signal": info, "control": control, "reason": "trend day"}
    return {"signal": None, "control": control, "reason": REASONS[furthest]}


# --- one trade -------------------------------------------------------------------------------

def daily_context(daily: list[dict], dates: list[str], day: str, atr_period: int) -> dict | None:
    """Previous close and ATR from daily bars before ``day`` (None: too little or stale history)."""
    from backend.signals.indicators import atr
    k = bisect.bisect_left(dates, day)
    prev = daily[max(0, k - 60):k]
    if len(prev) < atr_period + 5:
        return None
    if (date.fromisoformat(day) - date.fromisoformat(prev[-1]["ts"][:10])).days > 7:
        return None
    a = atr(prev, atr_period)[-1]
    return {"close": prev[-1]["close"], "atr": a} if a else None


def make_trade(symbol: str, setup: str, side: int, day_bars: list[dict], j: int, daily_atr: float,
               cost_bps_side: float, cfg: dict) -> dict | None:
    """Enter at the open of the bar after ``j``; None when that bar (or the exit bar) is missing."""
    from backend.journal.simulate import simulate
    from backend.signals.orb import mark_exit
    path = mark_exit(day_bars[j + 1:], cfg["exit_time"], BAR_MINUTES)
    if not path or not path[-1]["eod"]:
        return None
    if path[0]["ts"][11:16] != bar_end(day_bars[j]["ts"]):
        return None
    entry = path[0]["open"]
    risk = cfg["stop_atr"] * daily_atr
    if entry <= 0 or risk <= 0:
        return None
    direction = "long" if side > 0 else "short"
    stop = entry - side * risk
    fill_end = datetime.fromisoformat(path[0]["ts"]) + timedelta(minutes=BAR_MINUTES)
    out = simulate(direction=direction, entry=entry, stop=stop, target=entry + side * NO_TARGET_R * risk,
                   atr=daily_atr, bars=path, fill_until=fill_end.isoformat(timespec="seconds"),
                   time_stop_date=path[0]["ts"][:10],
                   exit_rule={"mode": "breakeven_trail", "breakeven_at_r": cfg["breakeven_at_r"],
                              "breakeven_lock_r": 0.0, "trail_start_r": cfg["breakeven_at_r"],
                              "trail_atr": cfg["trail_atr"]})
    if out["status"] != "closed":
        return None
    cost = round(2 * cost_bps_side / 1e4 * entry / risk, 4)
    fixed = (out.get("fixed") or {}).get("pnl_r")
    return {"symbol": symbol, "signal_ts": day_bars[j]["ts"], "setup": setup, "direction": direction,
            "score": None, "decision": "passed", "soft_checks": None, "vol_ratio": None,
            "entry": round(entry, 4), "stop": round(stop, 4), "target": None, "rr": None, "status": "closed",
            "exit_reason": out["exit_reason"], "exit_ts": out["exit_ts"], "mfe_r": out["mfe_r"], "mae_r": out["mae_r"],
            "pnl_r_gross": out["pnl_r"], "cost_r": cost, "pnl_r": round(out["pnl_r"] - cost, 4),
            "fixed_pnl_r": round(fixed - cost, 4) if fixed is not None else None, "trail_pnl_r": None,
            "data": "10minute", "untested": None, "book": f"{setup}:{symbol}", "stop_type": "daily ATR"}


# --- the run ---------------------------------------------------------------------------------

def run(start: date, end: date, symbols: list[dict], nifty: list[dict],
        progress: Callable[[str], None] = lambda m: None, daily_only: bool = False, funnel=None) -> list[dict]:
    """Runner for backtest segment ``trend_day_proxy`` (same signature as the engine's other runners).

    Stocks are read one at a time, twice (breadth first, then the trades of signal days), so two
    years of 10-minute bars for 120 stocks never sit in memory together."""
    from backend.backtest.engine import _market_blocked
    from backend.marketdata.candles import get_candles
    from backend.marketdata.instruments import spot_instrument
    from backend.research.config import cost_bps
    from backend.signals.cash_swing import avg_turnover
    from backend.signals.regime import label_series, regime_at

    cfg = settings()
    n = cfg["first_hour_bars"]
    lo_day, hi_day = start.isoformat(), end.isoformat()
    since = datetime.combine(start - timedelta(days=3 * cfg["range_days"]), datetime.min.time())
    note = (lambda k, v=1: funnel.add(k, v)) if funnel is not None else (lambda k, v=1: None)

    def intraday(token: int) -> dict[str, list[dict]]:
        return split_days([b for b in get_candles(token, "10minute", since=since) if b["ts"][:10] <= hi_day])

    inst = spot_instrument("NIFTY")
    ndays = intraday(inst["instrument_token"]) if inst else {}
    if not any(lo_day <= d for d in ndays):
        raise RuntimeError("no NIFTY 10-minute bars in this period; press Download history first")
    ndates = [b["ts"][:10] for b in nifty]
    labels = label_series(nifty)

    # the pool: most liquid F&O stocks by turnover before the start date
    ranked = []
    for s in symbols:
        before = [b for b in get_candles(s["spot_token"], "day", limit=5000) if b["ts"][:10] < lo_day][-20:]
        if len(before) >= 20:
            ranked.append((avg_turnover(before), s))
    pool = [s for _, s in sorted(ranked, key=lambda x: -x[0])[:cfg["candidate_pool"]]]

    # pass 1: breadth at every NIFTY bar
    counts: dict[str, list[int]] = {}
    with_bars = 0
    for i, s in enumerate(pool, 1):
        daily = get_candles(s["spot_token"], "day", limit=5000)
        dates = [b["ts"][:10] for b in daily]
        used = False
        for day, bars in intraday(s["spot_token"]).items():
            if day < lo_day:
                continue
            ctx = daily_context(daily, dates, day, cfg["atr_period"])
            if not ctx:
                continue
            used = True
            for b in bars:
                c = counts.setdefault(b["ts"], [0, 0, 0])
                c[2] += 1
                if b["close"] > ctx["close"]:
                    c[0] += 1
                elif b["close"] < ctx["close"]:
                    c[1] += 1
        with_bars += used
        if i % 10 == 0 or i == len(pool):
            progress(f"breadth: {i}/{len(pool)} stocks")
    note("pool_stocks", len(pool))
    note("pool_stocks_with_10min_bars", with_bars)
    breadth = {k: tuple(v) for k, v in counts.items()}

    # the days
    trades: list[dict] = []
    signals: dict[str, dict] = {}
    previous: list[dict[str, float]] = []
    blocked: dict = {}
    reasons: Counter = Counter()

    def tag(t: dict | None, info: dict, regime: str | None, **extra) -> None:
        if t is None:
            note("trades_without_entry_or_exit_bar")
            return
        t.update(regime=regime, range_ratio=info["range_ratio"], breadth_pct=info["breadth_pct"], **extra)
        trades.append(t)

    for day in sorted(ndays):
        bars = ndays[day]
        history, whole = previous[-cfg["range_days"]:], complete_opening(bars, n)
        if whole:
            previous.append(range_by_time(bars))
        if day < lo_day:
            continue
        note("days_checked")
        if not whole:
            note("days_incomplete_bars")
            continue
        if cfg["skip_event_days"] and _market_blocked(date.fromisoformat(day), date.fromisoformat(day), blocked):
            note("days_skipped_rbi_budget")
            continue
        ctx = daily_context(nifty, ndates, day, cfg["atr_period"])
        if not ctx:
            note("days_without_daily_history")
            continue
        k = bisect.bisect_left(ndates, day)
        regime = regime_at(labels, k - 1) if k else None
        if funnel is not None and regime:
            funnel.regimes[regime] += 1
        found = find_signals(bars, ctx["close"], history, breadth, cfg)
        if found["control"]:
            c = found["control"]
            tag(make_trade("NIFTY", CONTROL, c["side"], bars, c["index"], ctx["atr"], cost_bps("index_futures"), cfg),
                c, regime, shadow_setup=True, eligible=False)
        if not found["signal"]:
            reasons[found["reason"]] += 1
            continue
        sig = {**found["signal"], "ts": bars[found["signal"]["index"]]["ts"], "regime": regime,
               "move": bars[found["signal"]["index"]]["close"] / ctx["close"] - 1}
        signals[day] = sig
        note("trend_days_down" if sig["side"] < 0 else "trend_days_up")
        tag(make_trade("NIFTY", INDEX, sig["side"], bars, sig["index"], ctx["atr"], cost_bps("index_futures"), cfg),
            sig, regime)
    if funnel is not None and reasons:
        funnel.rejects["not a trend day (days)"] = reasons

    def at_signal(days: dict[str, list[dict]], daily: list[dict], dates: list[str], day: str) -> dict | None:
        """The instrument at the signal bar, if it is beyond its own first hour the same way."""
        sig, bars = signals[day], days.get(day) or []
        if not complete_opening(bars, n):
            return None
        j = next((i for i, b in enumerate(bars) if b["ts"] == sig["ts"]), None)
        ctx = daily_context(daily, dates, day, cfg["atr_period"])
        if j is None or j < n or not ctx:
            return None
        hi, lo = first_hour(bars, n)
        close = bars[j]["close"]
        if side_of(close, hi, lo, ctx["close"]) != sig["side"]:
            return None
        return {"bars": bars, "j": j, "atr": ctx["atr"], "move": close / ctx["close"] - 1,
                "move_atr": abs(close - ctx["close"]) / ctx["atr"]}

    bank = spot_instrument("BANKNIFTY")
    if bank and signals:
        daily = get_candles(bank["instrument_token"], "day", limit=5000)
        dates = [b["ts"][:10] for b in daily]
        days = intraday(bank["instrument_token"])
        for day, sig in signals.items():
            x = at_signal(days, daily, dates, day)
            if x is None:
                note("banknifty_not_confirming")
                continue
            tag(make_trade("BANKNIFTY", INDEX, sig["side"], x["bars"], x["j"], x["atr"], cost_bps("index_futures"), cfg),
                sig, sig["regime"])

    # pass 2: the weakest (strongest) stocks on signal days
    picks: dict[str, list[tuple[float, str, dict]]] = {d: [] for d in signals}
    for i, s in enumerate(pool if signals else [], 1):
        daily = get_candles(s["spot_token"], "day", limit=5000)
        dates = [b["ts"][:10] for b in daily]
        days = intraday(s["spot_token"])
        for day, sig in signals.items():
            x = at_signal(days, daily, dates, day)
            if x is None or x["move_atr"] > cfg["max_stock_move_atr"]:
                continue
            picks[day].append((sig["side"] * (x["move"] - sig["move"]), s["symbol"], x))
            picks[day] = sorted(picks[day], key=lambda p: (-p[0], p[1]))[:cfg["stocks_per_day"]]
        if i % 10 == 0 or i == len(pool):
            progress(f"stocks on trend days: {i}/{len(pool)}")
    for day, rows in picks.items():
        sig = signals[day]
        for rs, symbol, x in rows:
            tag(make_trade(symbol, STOCK, sig["side"], x["bars"], x["j"], x["atr"], cost_bps("stock_futures"), cfg),
                sig, sig["regime"], rs_vs_nifty_pct=round(100 * rs * sig["side"], 2))
    for t in trades:
        t["shortlisted"] = not t.get("shadow_setup")
    trades.sort(key=lambda t: (t["signal_ts"], t["setup"], t["symbol"]))
    return trades


# --- the day table: trades of one day are one bet ----------------------------------------------

def day_summary(trades: list[dict], split_date: str | None = None) -> dict:
    """Results per trend *day*: up to five trades move together, so days, not trades, are the sample."""
    def rows_of(rows: list[dict]) -> dict:
        days: dict[str, list[float]] = {}
        for t in rows:
            days.setdefault(t["signal_ts"][:10], []).append(t["pnl_r"])
        if not days:
            return {"days": 0}
        totals = [sum(v) for v in days.values()]
        per_trade = [sum(v) / len(v) for v in days.values()]
        return {"days": len(days), "trades": len(rows),
                "winning_days_pct": round(100 * sum(1 for x in totals if x > 0) / len(totals), 1),
                "avg_r_per_trade": round(sum(per_trade) / len(per_trade), 3),
                "avg_r_per_day": round(sum(totals) / len(totals), 3), "total_r": round(sum(totals), 2),
                "worst_day_r": round(min(totals), 2), "best_day_r": round(max(totals), 2)}
    main = [t for t in trades if t.get("status") == "closed" and not t.get("shadow_setup")]
    control = [t for t in trades if t.get("status") == "closed" and t.get("shadow_setup")]
    out = {"All trend days": rows_of(main)}
    if split_date:
        out["Before the split"] = rows_of([t for t in main if t["signal_ts"][:10] < split_date])
        out["After the split (the test)"] = rows_of([t for t in main if t["signal_ts"][:10] >= split_date])
    out["Down days (shorts)"] = rows_of([t for t in main if t["direction"] == "short"])
    out["Up days (longs)"] = rows_of([t for t in main if t["direction"] == "long"])
    out["Shorts while NIFTY's daily trend was up"] = rows_of(
        [t for t in main if t["direction"] == "short" and t.get("regime") in ("STRONG_UP", "MODERATE_UP")])
    out["NIFTY trade only"] = rows_of([t for t in main if t["symbol"] == "NIFTY"])
    out["Control: any first-hour break, NIFTY"] = rows_of(control)
    return out
