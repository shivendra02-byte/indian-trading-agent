"""30-minute opening range, 15-minute entries (asked 16 Dec 2026; backtest only, nothing live reads this).

One question: after the first 15-minute close beyond the 09:15-09:45 range, is it better to enter at
once (``orb15_first``) or to wait for a retest (``orb15_retest``)? Everything else is identical:

  range     the 09:15 and 09:30 bars
  breakout  the first 15-minute close beyond it, one per instrument and day, bar ending by ``last_signal``
  retest    within ``retest_bars`` bars a bar comes back to the broken level and still closes beyond it;
            a close back inside the range first means the breakout failed and there is no retest trade
  entry     the next bar's open
  stop      the other side of the range, or its middle when the range is wider than ``mid_stop_above_atr``
  target    ``target_r`` R; otherwise out at ``exit_time``. The stop never moves.

No volume, VWAP or ADX filter: each would double the number of versions, and with enough versions one
looks good by luck. On NIFTY, BANKNIFTY and the ``stocks`` most liquid F&O stocks before the start date.
Results are after costs. Settings: ``orb15`` in config/research.yaml.
"""

from __future__ import annotations

import bisect
import math
from datetime import date, datetime, timedelta
from typing import Callable

BAR_MINUTES = 15
RANGE_BARS = 2
FIRST, RETEST = "orb15_first", "orb15_retest"
INDICES = ("NIFTY", "BANKNIFTY")


def settings() -> dict:
    from backend.research.config import load
    x = load().get("orb15") or {}
    return {
        "history_enabled": bool(x.get("history_enabled", True)),
        "history_pool": int(x.get("history_pool", 60)),
        "stocks": int(x.get("stocks", 30)),
        "retest_bars": int(x.get("retest_bars", 3)),
        "last_signal": str(x.get("last_signal", "13:30")),
        "exit_time": str(x.get("exit_time", "15:15")),
        "target_r": float(x.get("target_r", 2.0)),
        "mid_stop_above_atr": float(x.get("mid_stop_above_atr", 0.6)),
        "min_range_atr": float(x.get("min_range_atr", 0.15)),
        "max_range_atr": float(x.get("max_range_atr", 2.0)),
        "max_gap_pct": float(x.get("max_gap_pct", 8.0)),
        "atr_period": int(x.get("atr_period", 14)),
        "skip_event_days": bool(x.get("skip_event_days", True)),
    }


def bar_end(ts: str) -> str:
    return (datetime.fromisoformat(ts) + timedelta(minutes=BAR_MINUTES)).strftime("%H:%M")


def find_signals(bars: list[dict], cfg: dict) -> dict | None:
    """The day's first breakout and what followed, or None when no bar closed beyond the range.

    ``first``: index of the breakout bar. ``retest``: index of the retest bar or None. ``after`` is only
    known afterwards (a label for the results, never an entry condition): ``retest`` | ``failed`` (closed
    back inside first) | ``ran`` (did not come back within ``retest_bars``)."""
    hi = max(b["high"] for b in bars[:RANGE_BARS])
    lo = min(b["low"] for b in bars[:RANGE_BARS])
    for j in range(RANGE_BARS, len(bars) - 1):
        if bar_end(bars[j]["ts"]) > cfg["last_signal"]:
            return None
        c = bars[j]["close"]
        s = 1 if c > hi else -1 if c < lo else 0
        if not s:
            continue
        level = hi if s > 0 else lo
        out = {"side": s, "high": hi, "low": lo, "first": j, "retest": None, "after": "ran"}
        for k in range(j + 1, min(j + 1 + cfg["retest_bars"], len(bars))):
            b = bars[k]
            if s * (b["close"] - level) <= 0:
                out["after"] = "failed"
                break
            if s * ((b["low"] if s > 0 else b["high"]) - level) <= 0:
                out["after"] = "retest"
                if bar_end(b["ts"]) <= cfg["last_signal"]:
                    out["retest"] = k
                break
        return out
    return None


def make_trade(symbol: str, setup: str, sig: dict, bars: list[dict], j: int, daily_atr: float,
               cost_bps_side: float, cfg: dict) -> dict | None:
    """Enter at the open of the bar after ``j``; None when that bar or the 15:15 exit bar is missing."""
    from backend.journal.simulate import simulate
    from backend.signals.orb import mark_exit
    path = mark_exit(bars[j + 1:], cfg["exit_time"], BAR_MINUTES)
    if not path or not path[-1]["eod"] or path[0]["ts"][11:16] != bar_end(bars[j]["ts"]):
        return None
    s, width = sig["side"], sig["high"] - sig["low"]
    wide = width > cfg["mid_stop_above_atr"] * daily_atr
    stop = (sig["high"] + sig["low"]) / 2 if wide else (sig["low"] if s > 0 else sig["high"])
    entry = path[0]["open"]
    risk = s * (entry - stop)
    if entry <= 0 or risk <= 0:
        return None
    direction = "long" if s > 0 else "short"
    fill_end = datetime.fromisoformat(path[0]["ts"]) + timedelta(minutes=BAR_MINUTES)
    out = simulate(direction=direction, entry=entry, stop=stop, target=entry + s * cfg["target_r"] * risk,
                   atr=daily_atr, bars=path, fill_until=fill_end.isoformat(timespec="seconds"),
                   time_stop_date=path[0]["ts"][:10], exit_rule=None)
    if out["status"] != "closed":
        return None
    cost = round(2 * cost_bps_side / 1e4 * entry / risk, 4)
    return {"symbol": symbol, "signal_ts": bars[j]["ts"], "setup": setup, "direction": direction,
            "score": None, "decision": "passed", "soft_checks": None, "vol_ratio": None,
            "entry": round(entry, 4), "stop": round(stop, 4), "target": round(entry + s * cfg["target_r"] * risk, 4),
            "rr": cfg["target_r"], "status": "closed", "exit_reason": out["exit_reason"], "exit_ts": out["exit_ts"],
            "mfe_r": out["mfe_r"], "mae_r": out["mae_r"], "pnl_r_gross": out["pnl_r"], "cost_r": cost,
            "pnl_r": round(out["pnl_r"] - cost, 4), "fixed_pnl_r": None, "trail_pnl_r": None, "data": "15minute",
            "untested": None, "book": f"{setup}:{symbol}", "range_atr": round(width / daily_atr, 2),
            "after_breakout": sig["after"], "stop_type": "middle of the range" if wide else "other side of the range"}


def run(start: date, end: date, symbols: list[dict], nifty: list[dict],
        progress: Callable[[str], None] = lambda m: None, daily_only: bool = False, funnel=None) -> list[dict]:
    """Runner for backtest segment ``orb15_proxy`` (same signature as the engine's other runners)."""
    from backend.backtest.engine import _market_blocked
    from backend.backtest.trend_day import daily_context, split_days
    from backend.marketdata.candles import get_candles
    from backend.marketdata.instruments import spot_instrument
    from backend.research.config import cost_bps
    from backend.signals.cash_swing import avg_turnover
    from backend.signals.regime import label_series, regime_at

    cfg = settings()
    lo_day, hi_day = start.isoformat(), end.isoformat()
    since = datetime.combine(start, datetime.min.time())
    note = (lambda k, v=1: funnel.add(k, v)) if funnel is not None else (lambda k, v=1: None)

    def intraday(token: int) -> dict[str, list[dict]]:
        return split_days([b for b in get_candles(token, "15minute", since=since) if b["ts"][:10] <= hi_day])

    # the most liquid stocks before the start date, among those whose 15-minute bars are stored
    ranked = []
    for s in symbols:
        before = [b for b in get_candles(s["spot_token"], "day", limit=5000) if b["ts"][:10] < lo_day][-20:]
        if len(before) >= 20:
            ranked.append((avg_turnover(before), s))
    book: list[tuple[str, int, str, dict]] = []
    for name in INDICES:
        inst = spot_instrument(name)
        days = intraday(inst["instrument_token"]) if inst else {}
        if days:
            book.append((name, inst["instrument_token"], "index_futures", days))
    stocks = 0
    for _, s in sorted(ranked, key=lambda x: -x[0]):
        if stocks == cfg["stocks"]:
            break
        days = intraday(s["spot_token"])
        if days:
            book.append((s["symbol"], s["spot_token"], "stock_futures", days))
            stocks += 1
            progress(f"reading 15-minute bars: {stocks}/{cfg['stocks']} stocks")
    if not book:
        raise RuntimeError("no 15-minute bars in this period; press Download history first")
    note("indices_with_15min_bars", len(book) - stocks)
    note("stocks_with_15min_bars", stocks)

    ndates = [b["ts"][:10] for b in nifty]
    labels = label_series(nifty)
    regimes: dict[str, str | None] = {}

    def regime_of(day: str) -> str | None:           # NIFTY's daily regime known before the open
        if day not in regimes:
            k = bisect.bisect_left(ndates, day)
            regimes[day] = regime_at(labels, k - 1) if k else None
            if funnel is not None and regimes[day]:
                funnel.regimes[regimes[day]] += 1
        return regimes[day]

    trades: list[dict] = []
    blocked: dict = {}
    for i, (name, token, kind, days) in enumerate(book, 1):
        daily = get_candles(token, "day", limit=5000)
        dates = [b["ts"][:10] for b in daily]
        for day, bars in sorted(days.items()):
            if day < lo_day:
                continue
            note("instrument_days_checked")
            if len(bars) <= RANGE_BARS or [b["ts"][11:16] for b in bars[:RANGE_BARS]] != ["09:15", "09:30"]:
                note("skipped_incomplete_opening")
                continue
            if cfg["skip_event_days"] and _market_blocked(date.fromisoformat(day), date.fromisoformat(day), blocked):
                note("skipped_rbi_budget")
                continue
            ctx = daily_context(daily, dates, day, cfg["atr_period"])
            if not ctx:
                note("skipped_no_daily_history")
                continue
            if abs(bars[0]["open"] / ctx["close"] - 1) * 100 > cfg["max_gap_pct"]:
                note("skipped_opening_gap")
                continue
            width = max(b["high"] for b in bars[:RANGE_BARS]) - min(b["low"] for b in bars[:RANGE_BARS])
            if not cfg["min_range_atr"] <= width / ctx["atr"] <= cfg["max_range_atr"]:
                note("skipped_range_too_small_or_large")
                continue
            regime = regime_of(day)
            sig = find_signals(bars, cfg)
            if not sig:
                note("no_breakout")
                continue
            note(f"breakouts_that_{ {'ran': 'never_came_back', 'failed': 'closed_back_inside', 'retest': 'held_a_retest'}[sig['after']]}")
            for setup, j in ((FIRST, sig["first"]), (RETEST, sig["retest"])):
                if j is None:
                    continue
                t = make_trade(name, setup, sig, bars, j, ctx["atr"], cost_bps(kind), cfg)
                if t is None:
                    note("trades_without_entry_or_exit_bar")
                    continue
                # both versions trade the same breakouts: only one can be the headline, or they count twice
                t.update(regime=regime, shadow_setup=setup == RETEST, eligible=setup == FIRST,
                         shortlisted=setup == FIRST)
                trades.append(t)
        progress(f"opening range: {i}/{len(book)} instruments")
    trades.sort(key=lambda t: (t["signal_ts"], t["setup"], t["symbol"]))
    return trades


def day_summary(trades: list[dict], split_date: str | None = None) -> dict:
    """Per version and side, by *day*: thirty stocks breaking out together are close to one bet, so each
    day counts once (the average of its trades). ``margin_r``: two standard errors of that daily average.
    Not split by what the breakout did next (``after_breakout``): on random prices the ones that never
    came back average about +0.5R, because the label already knows they kept going."""
    def rows_of(rows: list[dict]) -> dict:
        days: dict[str, list[float]] = {}
        for t in rows:
            days.setdefault(t["signal_ts"][:10], []).append(t["pnl_r"])
        if not days:
            return {"days": 0}
        totals = [sum(v) for v in days.values()]
        means = [sum(v) / len(v) for v in days.values()]
        n, avg = len(means), sum(means) / len(means)
        margin = 2 * math.sqrt(sum((x - avg) ** 2 for x in means) / (n - 1) / n) if n > 1 else None
        return {"days": n, "trades": len(rows),
                "winning_days_pct": round(100 * sum(1 for x in totals if x > 0) / n, 1),
                "avg_r_per_trade": round(avg, 3), "margin_r": round(margin, 3) if margin is not None else None,
                "avg_r_per_day": round(sum(totals) / n, 3), "total_r": round(sum(totals), 2),
                "worst_day_r": round(min(totals), 2), "best_day_r": round(max(totals), 2)}

    closed = [t for t in trades if t.get("status") == "closed"]
    out: dict[str, dict] = {}
    for setup, name in ((FIRST, "First breakout"), (RETEST, "Retest")):
        mine = [t for t in closed if t["setup"] == setup]
        for side in ("long", "short"):
            rows = [t for t in mine if t["direction"] == side]
            if split_date:
                out[f"{name}, {side}s, before the split"] = rows_of([t for t in rows if t["signal_ts"][:10] < split_date])
                out[f"{name}, {side}s, after the split"] = rows_of([t for t in rows if t["signal_ts"][:10] >= split_date])
            else:
                out[f"{name}, {side}s"] = rows_of(rows)
    for setup, name in ((FIRST, "First breakout"), (RETEST, "Retest")):
        mine = [t for t in closed if t["setup"] == setup]
        out[f"{name}, NIFTY and BANKNIFTY only"] = rows_of([t for t in mine if t["symbol"] in INDICES])
        out[f"{name}, shorts while NIFTY's daily trend was up"] = rows_of(
            [t for t in mine if t["direction"] == "short" and t.get("regime") in ("STRONG_UP", "MODERATE_UP")])
    return out
