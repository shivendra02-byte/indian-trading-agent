"""Buying sharp dips in rising stocks and selling sharp rallies in falling ones, Oct 2022 - Dec 2026 (asked 2 Jan 2027:
"a strategy with win rate of 60 or above", then "reverse it for selling also"; backtest only, nothing live reads this).

The rules are Larry Connors' published RSI(2) rules, unchanged:

  buy    close above the 200-day average and RSI(2) below 10 -> buy at the next day's open
         sell at the open after the first close above the 5-day average, or after ``hold_days`` closes
  sell   the mirror: close below the 200-day average and RSI(2) above 90; out after a close below the 5-day average

There is no stop, so there is no natural R. **Here 1R = 1% of the price at entry** (+0.30R = 0.30% of the trade's value).

A dip day gives dozens of signals at once. So each side is judged as an account: at most ``max_open`` trades, the most
extreme RSI first, same-day signals ranked together. Every signal is shown next to it, and ordinary days of the same
stocks in the same trend, held as long as the usual trade: what the market itself gave.

Prices: ``day_long`` ("Download older daily prices"). Settings and pass bar: ``dip_buying`` in config/research.yaml.
"""

from __future__ import annotations

import bisect
import copy
import zlib
from datetime import date
from statistics import median
from typing import Callable

from backend.backtest import turning_points as tp

INTERVAL = "day_long"
SIDES = {"long": "Buys", "short": "Sells"}
KINDS = {"account": "ten trades at most", "every": "every signal", "ordinary": "ordinary days"}


def settings() -> dict:
    from backend.research.config import load
    return copy.deepcopy(load()["dip_buying"])


def setup_of(kind: str, side: str) -> str:
    return f"dip_{kind}_{'buy' if side == 'long' else 'sell'}"


def days_and_trend(bars: list[dict], x: dict) -> list[tuple[int, float] | None]:
    """Per bar (1 above / -1 below the long average, RSI), from that bar and earlier ones only."""
    from backend.signals.indicators import rsi, sma
    closes = [b["close"] for b in bars]
    avg, r = sma(closes, x["trend_days"]), rsi(closes, x["rsi_days"])
    return [None if avg[i] is None or r[i] is None or closes[i] == avg[i] else (1 if closes[i] > avg[i] else -1, r[i])
            for i in range(len(bars))]


def find_signals(bars: list[dict], x: dict) -> list[dict]:
    """``t`` is the day whose close decides."""
    out = []
    for t, d in enumerate(days_and_trend(bars, x)):
        if d and (d[1] < x["rsi_level"] if d[0] > 0 else d[1] > 100 - x["rsi_level"]):
            out.append({"t": t, "direction": "long" if d[0] > 0 else "short", "extreme": round(d[1] if d[0] > 0 else 100 - d[1], 4)})
    return out


def exit_index(bars: list[dict], t: int, side: str, x: dict) -> tuple[int | None, str | None]:
    """(bar whose open closes a trade entered at the open of ``t + 1``, why). None = still open."""
    s, n = 1 if side == "long" else -1, x["exit_days"]
    for i in range(t + 1, len(bars)):
        avg = sum(b["close"] for b in bars[i - n + 1:i + 1]) / n
        why = "back_past_average" if s * (bars[i]["close"] - avg) > 0 else "time_stop" if i - t >= x["hold_days"] else None
        if why:
            return (i + 1, why) if i + 1 < len(bars) else (None, None)
    return None, None


def make_trade(symbol: str, kind: str, side: str, bars: list[dict], t: int, out: int | None, why: str | None, costs: dict,
               x: dict, splits: list[int], extreme: float | None = None) -> tuple[dict | None, str]:
    if t + 1 >= len(bars):
        return None, "no next day"
    days, last = (bars[t]["ts"][:10], bars[t + 1]["ts"][:10]), out if out is not None else len(bars) - 1
    if (date.fromisoformat(days[1]) - date.fromisoformat(days[0])).days > x["max_entry_gap_days"]:
        return None, "hole in the price history"
    if any(t - x["trend_days"] < i <= last for i in splits):
        return None, "split or bonus"
    s, entry, main = 1 if side == "long" else -1, bars[t + 1]["open"], kind == "account"
    held = bars[t + 1:last] or bars[t + 1:t + 2]
    pct = lambda p: s * (p / entry - 1) * 100       # noqa: E731
    best, worst = (max if s > 0 else min)(b["high" if s > 0 else "low"] for b in held), (min if s > 0 else max)(b["low" if s > 0 else "high"] for b in held)
    gross = round(pct(bars[out]["open"]), 4) if out is not None else None
    roll = costs["roll"] if side == "short" and bars[last]["ts"][:7] != bars[t + 1]["ts"][:7] else 0.0
    cost = round((2 * costs[side] + roll) / 100, 4)
    setup = setup_of(kind, side)
    return {"symbol": symbol, "signal_ts": bars[t]["ts"], "entry_ts": bars[t + 1]["ts"], "setup": setup, "direction": side, "score": None,
            "decision": "passed", "soft_checks": None, "vol_ratio": None, "entry": round(entry, 4), "stop": None, "target": None, "rr": None,
            "status": "closed" if out is not None else "open", "exit_reason": why, "exit_ts": bars[out]["ts"] if out is not None else None,
            "mfe_r": round(max(0.0, pct(best)), 3), "mae_r": round(max(0.0, -pct(worst)), 3), "pnl_r_gross": gross, "cost_r": cost,
            "pnl_r": round(gross - cost, 4) if gross is not None else None, "fixed_pnl_r": None, "trail_pnl_r": None,
            "data": "daily_only", "untested": None, "book": f"{setup}:{symbol}", "stop_type": "no stop (1R = 1%)", "extreme": extreme,
            "bars_held": last - t - 1, "shadow_setup": not main, "eligible": main, "shortlisted": main}, ""


def account(trades: list[dict], max_open: int) -> list[dict]:
    """The trades one account could take: same-day signals by extreme RSI, a slot is free again on the day its trade is
    closed (both happen at the open)."""
    taken, busy = [], []
    for t in sorted(trades, key=lambda t: (t["entry_ts"], t["extreme"], t["symbol"])):
        busy = [e for e in busy if e > t["entry_ts"]]
        if len(busy) < max_open:
            busy.append(t["exit_ts"] or tp.NO_TIME_STOP)
            setup = setup_of("account", t["direction"])
            taken.append({**t, "setup": setup, "book": f"{setup}:{t['symbol']}", "shadow_setup": False, "eligible": True, "shortlisted": True})
    return taken


def run(start: date, end: date, symbols: list[dict], nifty: list[dict], progress: Callable[[str], None] = lambda m: None,
        daily_only: bool = False, funnel=None) -> list[dict]:
    """Runner for backtest segment ``dip_buying``. One stock's prices are in memory at a time."""
    from backend.backtest.sweep_older import check_dates
    from backend.marketdata.candles import get_candles
    from backend.marketdata.instruments import spot_instrument
    from backend.research.config import cost_bps
    from backend.signals.cash_swing import avg_turnover
    from backend.signals.regime import label_series, regime_at
    x = settings()
    check_dates(start, end, x)
    inst = spot_instrument("NIFTY")
    nifty = get_candles(inst["instrument_token"], INTERVAL) if inst else []
    if len(nifty) < 300 or nifty[0]["ts"][:10] >= x["history_by"] or nifty[-1]["ts"][:10] < x["history_until"]:
        raise RuntimeError("daily prices are missing or end too early: press 'Download older daily prices' first")
    note = (lambda k: funnel.add(k)) if funnel is not None else (lambda k: None)
    ndates, labels = [b["ts"][:10] for b in nifty], label_series(nifty)
    costs = {"long": cost_bps("cash"), "short": cost_bps("stock_futures"), "roll": cost_bps("roll")}

    def load(s: dict) -> list[dict]:
        return [b for b in get_candles(s["spot_token"], INTERVAL) if min(b["open"], b["low"], b["close"]) > 0]

    def add(rows: list[dict], trade: dict | None, why: str, name: str) -> dict | None:
        if trade is None:
            note(f"{name}: dropped, {why}")
            return None
        i = bisect.bisect_left(ndates, trade["signal_ts"][:10])
        trade["regime"] = regime_at(labels, i - 1) if i else None
        rows.append(trade)
        return trade
    every: list[dict] = []
    for n, s in enumerate(symbols, 1):
        bars = load(s)
        if len(bars) <= x["trend_days"]:
            note("stocks without enough history")
            continue
        splits, free = tp.split_bars(bars), {"long": "", "short": ""}
        for sig in find_signals(bars, x):
            t, side = sig["t"], sig["direction"]
            if not x["start"] <= bars[t]["ts"][:10] <= x["end"]:
                continue
            name = SIDES[side].lower()
            note(f"{name}: signals")
            if avg_turnover(bars[max(0, t - 19):t + 1]) < x["min_turnover_cr"] * 1e7:
                note(f"{name}: dropped, turnover")
                continue
            if free[side] > bars[t]["ts"]:
                note(f"{name}: skipped, already in a trade")
                continue
            trade = add(every, *make_trade(s["symbol"], "every", side, bars, t, *exit_index(bars, t, side, x), costs, x, splits, sig["extreme"]), name)
            if trade:
                free[side] = trade["exit_ts"] or tp.NO_TIME_STOP
        if n % 10 == 0:
            progress(f"dips: {n}/{len(symbols)} stocks")
    trades = list(every)
    for side, name in SIDES.items():
        mine = [t for t in every if t["direction"] == side]
        took = account(mine, x["max_open"])
        for _ in range(len(mine) - len(took)):
            note(f"{name.lower()}: skipped, {x['max_open']} trades already open")
        trades += took
    usual = {side: round(median(rows)) for side in SIDES if (rows := [t["bars_held"] for t in every if t["direction"] == side and t["status"] == "closed"])}
    for n, s in enumerate(symbols, 1):
        bars = load(s)
        if len(bars) <= x["trend_days"]:
            continue
        splits, states = tp.split_bars(bars), days_and_trend(bars, x)
        signal_days = {g["t"] for g in find_signals(bars, x)}
        first, step = bisect.bisect_left([b["ts"][:10] for b in bars], x["start"]), x["ordinary_every"]
        for t in range(first + zlib.crc32(s["symbol"].encode()) % step, len(bars), step):
            d = states[t]
            side = None if d is None else "long" if d[0] > 0 else "short"
            if side not in usual or t in signal_days or bars[t]["ts"][:10] > x["end"] \
                    or avg_turnover(bars[max(0, t - 19):t + 1]) < x["min_turnover_cr"] * 1e7:
                continue
            out = t + 1 + max(1, usual[side])
            add(trades, *make_trade(s["symbol"], "ordinary", side, bars, t, *((out, "time_stop") if out < len(bars) else (None, None)),
                                    costs, x, splits), "ordinary days")
        if n % 20 == 0:
            progress(f"dips: ordinary days {n}/{len(symbols)}")
    trades.sort(key=lambda t: (t["signal_ts"], t["setup"], t["symbol"]))
    return trades


def largest_drop(trades: list[dict]) -> float:
    """Of the running total, in R, by the day each trade closed."""
    by_day: dict[str, float] = {}
    for t in trades:
        by_day[t["exit_ts"][:10]] = by_day.get(t["exit_ts"][:10], 0.0) + t["pnl_r"]
    total = top = drop = 0.0
    for day in sorted(by_day):
        total += by_day[day]
        top = max(top, total)
        drop = max(drop, top - total)
    return round(drop, 1)


def summary(trades: list[dict], x: dict | None = None) -> dict:
    """``{groups, checks, verdicts, notes}`` like the other fixed tests, buys and sells judged apart (after costs)."""
    x = x or settings()
    bar, split = x["pass_bar"], x["split"]
    groups, checks, verdicts, notes = {}, [], {}, []
    pair = lambda g: " / ".join(f"{g[h]['avg_r']:+.3f}%" if g[h]["trades"] else "no trades" for h in ("before", "from"))     # noqa: E731
    for side, name in SIDES.items():
        got = {}
        for kind, label in KINDS.items():
            mine = [t for t in trades if t["setup"] == setup_of(kind, side)]
            one = lambda rows: tp._block(rows, 7, bar["luck_z"])      # noqa: E731 - a month of signals counts as one bet
            got[kind] = {"all": one(mine), "before": one([t for t in mine if t["signal_ts"][:10] < split]),
                         "from": one([t for t in mine if t["signal_ts"][:10] >= split])}
            groups.update({f"{name}, {label} · {when}": got[kind][h] for h, when in (
                ("all", "whole period"), ("before", f"before {split}"), ("from", f"from {split}"))})
        g, c = got["account"], got["ordinary"]
        closed = [t for t in trades if t["setup"] == setup_of("account", side) and t["status"] == "closed"]
        avg, margin, drop, total = g["all"].get("avg_r"), g["all"].get("margin_r"), largest_drop(closed), sum(t["pnl_r"] for t in closed)
        mine = [{"check": f"{name}: at least {bar['min_trades']} trades in each period", "result": f"{g['before']['trades']} / {g['from']['trades']}",
                 "ok": min(g["before"]["trades"], g["from"]["trades"]) >= bar["min_trades"]},
                {"check": f"{name}: at least {bar['min_win_rate']}% winners", "result": f"{g['all'].get('win_rate', 0)}%",
                 "ok": g["all"].get("win_rate", 0) >= bar["min_win_rate"]},
                {"check": f"{name}: profit after costs before and from {split}", "result": pair(g),
                 "ok": all((g[h].get("avg_r") or 0) > 0 for h in ("before", "from"))},
                {"check": f"{name}: average bigger than luck", "result": f"{avg:+.3f}% against ±{margin:.3f}%" if margin is not None else "too few trades",
                 "ok": margin is not None and avg > margin},
                {"check": f"{name}: better a trade than ordinary days in both periods", "result": f"{pair(g)} (they made {pair(c)})",
                 "ok": all(g[h]["trades"] and c[h]["trades"] and g[h]["avg_r"] > c[h]["avg_r"] for h in ("before", "from"))},
                {"check": f"{name}: total profit bigger than the largest drop", "result": f"{total:+.1f} against {drop:.1f}", "ok": total > drop}]
        checks += mine
        verdicts[f"{name}, {KINDS['account']}"] = all(k["ok"] for k in mine)
        if closed:
            notes.append(f"{name}: with ₹1 lakh in each trade, ₹{total * 1000:,.0f} in all, largest drop ₹{drop * 1000:,.0f}, "
                         f"worst trade {min(t['pnl_r'] for t in closed):.1f}%.")
    return {"groups": groups, "checks": checks, "verdicts": verdicts,
            "notes": ["In this test 1R means 1% of the price at entry, because the rules have no stop.", *notes,
                      "Sells use stock futures, where one lot is worth far more than ₹1 lakh: read their rupees as a comparison, not as a real account.",
                      "A pass means paper trading next, not a live change. A side that does not pass is dropped."]}
