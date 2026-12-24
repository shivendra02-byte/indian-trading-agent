"""Slow trend books on daily bars (research, shadow).

``trend_ewma`` — Sepp & Lucic's "American" system (Definition A.3):
  * long when EWMA(fast) > EWMA(slow) + buffer × ATR, short mirrored;
  * size fixed at entry so the initial stop (``stop_atr`` × ATR) is 1R;
  * the stop trails ``stop_atr`` × ATR behind each close and never loosens;
  * exit only when the close breaches the previous stop AND the entry signal is off
    (``exit_rule: stop_only`` exits on the breach alone).
``tsmom`` — time-series momentum: the average sign of the last M blocks of L days of
  volatility-scaled returns; hold long/short while |signal| ≥ threshold, re-decided once a
  week; a ``stop_atr`` trailing stop is the safety exit and defines 1R.

Decisions use the close of day t; orders fill at the open of day t+1 (no same-bar fills).
All results are in R after a cost model (research.yaml ``cost_bps``) including a roll per
calendar month held for futures.

Exits (asked 27 Nov 2026: research trades carry a stop and a target and run in the live market):
with ``exit_check: intrabar`` (default) the stop and a ``target_r`` R target are checked against
each bar's low/high — a gap through either fills at the open, a bar touching both counts as the
stop. The stop still trails ``stop_atr`` × ATR behind each close. During market hours the evening
run's daily bars are extended with today's partial bar built from completed hourly bars
(``partial: True``): it can trigger a stop or target but never an entry or a weekly decision.
``exit_check: close_signal`` keeps the paper's rule (exit on a close beyond the stop AND the
signal off, filled at the next open).
"""

from __future__ import annotations

import math
from datetime import date, timedelta
from itertools import product
from typing import Callable

from backend.research import config as rcfg
from backend.research.data import daily_bars, kind_of, point_value, segments
from backend.signals.indicators import atr as wilder_atr


# --- indicators -------------------------------------------------------------------------------

def ewma(values: list[float], span: int) -> list[float]:
    a = 2.0 / (span + 1)
    out, cur = [], None
    for v in values:
        cur = v if cur is None else a * v + (1 - a) * cur
        out.append(cur)
    return out


def ewma_vol(returns: list[float | None], span: int) -> list[float | None]:
    """EWMA standard deviation of daily returns (zero mean), point in time."""
    a = 2.0 / (span + 1)
    out, var, n = [], None, 0
    for r in returns:
        if r is None:
            out.append(None)
            continue
        var = r * r if var is None else a * r * r + (1 - a) * var
        n += 1
        out.append(math.sqrt(var) if n >= span // 2 and var > 0 else None)
    return out


def is_rebalance(dates: list[str], i: int, weekday: int) -> bool:
    """First session on or after ``weekday`` (Mon=0) in its week."""
    d = date.fromisoformat(dates[i][:10])
    if d.weekday() < weekday:
        return False
    if i == 0:
        return True
    p = date.fromisoformat(dates[i - 1][:10])
    same_week = p.isocalendar()[:2] == d.isocalendar()[:2]
    return not same_week or p.weekday() < weekday


# --- trade bookkeeping ------------------------------------------------------------------------

def _months_between(a: str, b: str) -> int:
    da, db = date.fromisoformat(a[:10]), date.fromisoformat(b[:10])
    return max(0, (db.year - da.year) * 12 + db.month - da.month)


def _close_trade(t: dict, exit_price: float, exit_date: str, reason: str, ctx: dict) -> dict:
    sign = 1 if t["direction"] == "long" else -1
    risk = t["_risk_pts"]
    side_bps = ctx["cost_bps"]
    rolls = _months_between(t["entry_date"], exit_date) if ctx["kind"] != "cash" else 0
    cost_pts = (t["entry_price"] + exit_price) * side_bps / 1e4 + rolls * exit_price * ctx["roll_bps"] / 1e4
    gross_pts = (exit_price - t["entry_price"]) * sign
    t.update(exit_date=exit_date[:10], exit_price=round(exit_price, 2), exit_reason=reason, status="closed",
             pnl_r=round((gross_pts - cost_pts) / risk, 3))
    t["pnl_rupees"] = round((gross_pts - cost_pts) * ctx["pv"] * max(t["lots"] or 0, 1), 0) if ctx["pv"] else None
    t["extra"].update(rolls=rolls, cost_r=round(cost_pts / risk, 3), gross_r=round(gross_pts / risk, 3))
    return _public(t)


def _mark_open(t: dict, last_close: float, last_date: str, stop: float, ctx: dict) -> dict:
    """A trade still open on the last bar. Before a hole in the history (``ctx["data_gap"]``) it is closed
    at that last price instead."""
    if ctx.get("data_gap"):
        return _close_trade(t, last_close, last_date, "data_gap", ctx)
    sign = 1 if t["direction"] == "long" else -1
    risk = t["_risk_pts"]
    entry_cost = t["entry_price"] * ctx["cost_bps"] / 1e4
    t.update(status="open", exit_date=None, exit_price=None, exit_reason=None, pnl_r=round(((last_close - t["entry_price"]) * sign - entry_cost) / risk, 3))
    t["pnl_rupees"] = round(((last_close - t["entry_price"]) * sign - entry_cost) * ctx["pv"]
                            * max(t["lots"] or 0, 1), 0) if ctx["pv"] else None
    t["extra"].update(last_close=round(last_close, 2), last_date=last_date[:10], stop_now=round(stop, 2))
    return _public(t)


def _public(t: dict) -> dict:
    return {k: v for k, v in t.items() if not k.startswith("_")}


def _open_trade(symbol: str, direction: str, entry_date: str, entry: float, risk_pts: float,
                ctx: dict, extra: dict) -> dict:
    lots = None
    if ctx["pv"]:
        extra["lot_risk_rupees"] = round(risk_pts * ctx["pv"], 0)
        lots = int(ctx["one_r"] // (risk_pts * ctx["pv"])) if risk_pts > 0 else 0
        if lots == 0:
            extra["size_note"] = f"1 lot risks ₹{risk_pts * ctx['pv']:,.0f} > 1R ₹{ctx['one_r']:,.0f} (₹ shown for 1 lot)"
    sign = 1 if direction == "long" else -1
    return {"symbol": symbol, "direction": direction, "entry_date": entry_date[:10], "entry_price": round(entry, 2),
            "stop": round(entry - sign * risk_pts, 2), "lots": lots, "extra": extra, "_risk_pts": risk_pts,
            "_best": entry, "mfe_r": 0.0, "mae_r": 0.0}


def _ctx(symbol: str) -> dict:
    kind = kind_of(symbol)
    pv, contract = point_value(symbol)
    return {"kind": kind, "pv": pv, "contract": contract, "cost_bps": rcfg.cost_bps(kind),
            "roll_bps": rcfg.cost_bps("roll"), "one_r": rcfg.one_r_rupees()}


def intrabar_exit(t: dict, bar: dict, stop: float) -> tuple[float, str] | None:
    """Stop / target hit inside ``bar``: (fill price, reason). Stop first when both are touched."""
    sign = 1 if t["direction"] == "long" else -1
    target = t.get("target")
    o, h, l = bar["open"], bar["high"], bar["low"]
    stop_reason = "trailing_stop" if (stop - t["stop"]) * sign > 1e-9 else "stop"
    if (o - stop) * sign <= 0:
        return o, stop_reason                       # opened through the stop
    if target is not None and (o - target) * sign >= 0:
        return o, "target"                          # opened through the target
    if (l if sign > 0 else h) * sign <= stop * sign:
        return stop, stop_reason
    if target is not None and (h if sign > 0 else l) * sign >= target * sign:
        return target, "target"
    return None


def _next_stop(t: dict, close: float, k: float, atr_now: float, stop: float, p: dict) -> float:
    """Where the stop would move after this close: ``k`` ATR behind it (the paper's trail), or with
    ``step_atr`` (17 Dec 2026, Auto-Tune) the initial stop shifted ``step_move_atr`` entry-ATR for every
    full ``step_atr`` entry-ATR the best close has moved in our favour. With ``trail_atr`` (18 Dec 2026,
    backtest only) the stop moves to breakeven once the trade has been ``trail_start_r`` (1R) in favour on a
    close, then trails ``trail_atr`` ATR behind the close — like the futures books' breakeven-then-trail."""
    sign = 1 if t["direction"] == "long" else -1
    tight = p.get("trail_atr")
    if tight and t["mfe_r"] >= float(p.get("trail_start_r", 1.0)):
        level = close - sign * float(tight) * atr_now
        return max(level, t["entry_price"]) if sign > 0 else min(level, t["entry_price"])
    step = p.get("step_atr")
    if not step:
        return close - sign * k * atr_now
    from backend.journal.simulate import step_stop
    t["_best"] = max(t["_best"], close) if sign > 0 else min(t["_best"], close)
    level = step_stop(t["stop"], t["entry_price"], t["_best"], close, sign, t["_risk_pts"] / k, float(step),
                      p.get("step_move_atr"))
    return stop if level is None else level


def _set_target(t: dict, p: dict) -> None:
    r = p.get("target_r")
    if r and p.get("exit_check", "intrabar") == "intrabar":
        sign = 1 if t["direction"] == "long" else -1
        t["target"] = round(t["entry_price"] + sign * float(r) * t["_risk_pts"], 2)
    else:
        t["target"] = None


def _excursion(t: dict, close: float) -> None:
    sign = 1 if t["direction"] == "long" else -1
    move = (close - t["entry_price"]) * sign / t["_risk_pts"]
    t["mfe_r"] = round(max(t["mfe_r"], move), 3)
    t["mae_r"] = round(min(t["mae_r"], move), 3)


# --- American EWMA crossover ------------------------------------------------------------------

def ewma_signal(fast: float, slow: float, atr_v: float, buffer: float) -> int:
    if fast > slow + buffer * atr_v:
        return 1
    if fast < slow - buffer * atr_v:
        return -1
    return 0


def simulate_ewma(bars: list[dict], p: dict, symbol: str, ctx: dict,
                  start: str | None = None, end: str | None = None) -> list[dict]:
    closes = [b["close"] for b in bars]
    dates = [b["ts"][:10] for b in bars]
    fast, slow = ewma(closes, int(p["fast"])), ewma(closes, int(p["slow"]))
    atrs = wilder_atr(bars, int(p["atr_period"]))
    buf, k = float(p["entry_buffer_atr"]), float(p["stop_atr"])
    warm = max(int(p.get("warmup_bars", 300)), int(p["slow"]))
    trades: list[dict] = []
    pos: dict | None = None
    stop = 0.0
    for i in range(warm, len(bars)):
        if atrs[i] is None:
            continue
        sig = ewma_signal(fast[i], slow[i], atrs[i], buf)
        intrabar = p.get("exit_check", "intrabar") == "intrabar"
        if pos is not None:
            sign = 1 if pos["direction"] == "long" else -1
            if intrabar:
                hit = intrabar_exit(pos, bars[i], stop) if dates[i] >= pos["entry_date"] else None
                if hit:
                    trades.append(_close_trade(pos, hit[0], dates[i], hit[1], ctx))
                    pos = None
                    continue
                _excursion(pos, closes[i])
            else:
                _excursion(pos, closes[i])
                breach = closes[i] < stop if sign > 0 else closes[i] > stop
                signal_on = sig == sign
                if breach and (p.get("exit_rule") == "stop_only" or not signal_on):
                    if i + 1 < len(bars):
                        trades.append(_close_trade(pos, bars[i + 1]["open"], dates[i + 1], "trailing_stop", ctx))
                        pos = None
                        continue
            new_stop = _next_stop(pos, closes[i], k, atrs[i], stop, p)
            stop = max(stop, new_stop) if sign > 0 else min(stop, new_stop)
            continue
        if end and dates[i] > end:
            break           # no new entries after the window; an open trade is followed to its exit
        if bars[i].get("partial") or sig == 0 or i + 1 >= len(bars):
            continue
        if (sig > 0 and not p.get("long_enabled", True)) or (sig < 0 and not p.get("short_enabled", True)):
            continue
        entry_date = dates[i + 1]
        if (start and entry_date < start) or (end and entry_date > end):
            continue
        direction = "long" if sig > 0 else "short"
        risk_pts = k * atrs[i]
        pos = _open_trade(symbol, direction, entry_date, bars[i + 1]["open"], risk_pts, ctx,
                          {"signal_date": dates[i], "fast": round(fast[i], 2), "slow": round(slow[i], 2),
                           "atr": round(atrs[i], 2), "contract": ctx.get("contract")})
        _set_target(pos, p)
        stop = pos["stop"]
    if pos is not None:
        trades.append(_mark_open(pos, closes[-1], dates[-1], stop, ctx))
    return trades


def ewma_state(bars: list[dict], p: dict) -> dict:
    """Today's signal numbers for the page."""
    if len(bars) < int(p["slow"]):
        return {"signal": None, "reason": f"only {len(bars)} daily bars (need {p['slow']}+)"}
    closes = [b["close"] for b in bars]
    fast, slow = ewma(closes, int(p["fast"])), ewma(closes, int(p["slow"]))
    a = wilder_atr(bars, int(p["atr_period"]))[-1]
    if a is None:
        return {"signal": None, "reason": "ATR not ready"}
    sig = ewma_signal(fast[-1], slow[-1], a, float(p["entry_buffer_atr"]))
    return {"signal": {1: "long", -1: "short", 0: "flat"}[sig], "date": bars[-1]["ts"][:10],
            "close": round(closes[-1], 2), "fast": round(fast[-1], 2), "slow": round(slow[-1], 2),
            "atr": round(a, 2), "gap_atr": round((fast[-1] - slow[-1]) / a, 2)}


# --- time-series momentum ---------------------------------------------------------------------

def tsmom_signals(closes: list[float], blocks: int, block_days: int, vol_span: int) -> list[float | None]:
    rets: list[float | None] = [None] + [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes))]
    vol = ewma_vol(rets, vol_span)
    z: list[float | None] = [None] * len(closes)
    for i in range(2, len(closes)):
        if rets[i] is not None and vol[i - 1]:
            z[i] = rets[i] / vol[i - 1]
    out: list[float | None] = [None] * len(closes)
    need = blocks * block_days
    for i in range(need + 1, len(closes)):
        signs = []
        for m in range(blocks):
            window = z[i - (m + 1) * block_days + 1:i - m * block_days + 1]
            if any(v is None for v in window):
                break
            s = sum(window)
            signs.append(1 if s > 0 else -1 if s < 0 else 0)
        if len(signs) == blocks:
            out[i] = sum(signs) / blocks
    return out


def signal_series(closes: list[float], p: dict) -> list[float | None]:
    """The tsmom signal for settings ``p``: one M × L lookback, or with ``lookback_blend`` (a list of
    block lengths, e.g. [5, 10, 20]) the average of the M × L signals for each L (11 Dec 2026)."""
    blend = p.get("lookback_blend")
    lengths = [int(x) for x in blend] if blend else [int(p["block_days"])]
    series = [tsmom_signals(closes, int(p["blocks"]), n, int(p["vol_span"])) for n in lengths]
    if len(series) == 1:
        return series[0]
    return [None if any(s[i] is None for s in series) else sum(s[i] for s in series) / len(series)
            for i in range(len(closes))]


def size_mult(signal: float, direction: str, p: dict) -> float:
    """Position size as a share of the normal 1R (11 Dec 2026 tests; all off by default = 1.0):
    ``short_size_mult`` for shorts (0 = long only) and ``strength_sizing`` {full_at, partial_mult}:
    full size at |signal| ≥ full_at, ``partial_mult`` below it."""
    m = 1.0
    if direction == "short":
        m *= float(p.get("short_size_mult", 1.0))
    ss = p.get("strength_sizing") or {}
    if ss and abs(signal) < float(ss.get("full_at", 0.4)):
        m *= float(ss.get("partial_mult", 0.5))
    return m


def _scaled(t: dict) -> dict:
    m = float((t.get("extra") or {}).get("size_mult", 1.0))
    if m != 1.0:
        if t.get("pnl_r") is not None:
            t["pnl_r"] = round(t["pnl_r"] * m, 3)
        if t.get("pnl_rupees") is not None:
            t["pnl_rupees"] = round(t["pnl_rupees"] * m, 0)
    return t


def simulate_tsmom(bars: list[dict], p: dict, symbol: str, ctx: dict,
                   start: str | None = None, end: str | None = None) -> list[dict]:
    closes = [b["close"] for b in bars]
    dates = [b["ts"][:10] for b in bars]
    sig = signal_series(closes, p)
    be_at = p.get("breakeven_at_r")
    shorts_on = p.get("short_enabled", True) and float(p.get("short_size_mult", 1.0)) > 0
    atrs = wilder_atr(bars, int(p["atr_period"]))
    thr, k, wd = float(p["entry_threshold"]), float(p["stop_atr"]), int(p.get("rebalance_weekday", 4))
    longest = max([int(x) for x in (p.get("lookback_blend") or [])] + [int(p["block_days"])])
    warm = max(int(p.get("warmup_bars", 150)), int(p["blocks"]) * longest + 2)
    trades: list[dict] = []
    pos: dict | None = None
    stop = 0.0
    trail = p.get("trail") or {}
    by_day = ctx.get("bars_2h_by_day") if trail.get("timeframe") == "2h" else None
    for i in range(warm, len(bars)):
        if atrs[i] is None:
            continue
        intrabar = p.get("exit_check", "intrabar") == "intrabar"
        if pos is not None:
            sign = 1 if pos["direction"] == "long" else -1
            day_2h = by_day.get(dates[i]) if (by_day and intrabar and dates[i] >= pos["entry_date"]) else None
            if day_2h:
                hit, stop = trail_2h_day(pos, day_2h, stop, trail)
                if hit:
                    trades.append(_scaled(_close_trade(pos, hit[0], dates[i], hit[1], ctx)))
                    pos = None
                    continue
            elif intrabar and dates[i] >= pos["entry_date"]:
                hit = intrabar_exit(pos, bars[i], stop)
                if hit:
                    trades.append(_scaled(_close_trade(pos, hit[0], dates[i], hit[1], ctx)))
                    pos = None
                    continue
            _excursion(pos, closes[i])
            breach = (not intrabar) and (closes[i] < stop if sign > 0 else closes[i] > stop)
            flip = False
            if is_rebalance(dates, i, wd) and sig[i] is not None and not bars[i].get("partial"):
                want = 1 if sig[i] >= thr else -1 if sig[i] <= -thr else 0
                flip = want != sign
            if (breach or flip) and i + 1 < len(bars) and not bars[i + 1].get("partial"):
                trades.append(_scaled(_close_trade(pos, bars[i + 1]["open"], dates[i + 1],
                                                   "trailing_stop" if breach else "signal_change", ctx)))
                pos = None
                if breach:
                    continue
            else:
                new_stop = _next_stop(pos, closes[i], k, atrs[i], stop, p)
                if be_at is not None and pos["mfe_r"] >= float(be_at):
                    new_stop = max(new_stop, pos["entry_price"]) if sign > 0 else min(new_stop, pos["entry_price"])
                stop = max(stop, new_stop) if sign > 0 else min(stop, new_stop)
                continue
        if end and dates[i] > end:
            break
        if i + 1 >= len(bars) or sig[i] is None or bars[i].get("partial") or not is_rebalance(dates, i, wd):
            continue
        want = 1 if sig[i] >= thr else -1 if sig[i] <= -thr else 0
        if want == 0 or (want > 0 and not p.get("long_enabled", True)) or (want < 0 and not shorts_on):
            continue
        entry_date = dates[i + 1]
        if (start and entry_date < start) or (end and entry_date > end):
            continue
        direction = "long" if want > 0 else "short"
        pos = _open_trade(symbol, direction, entry_date, bars[i + 1]["open"], k * atrs[i], ctx,
                          {"signal_date": dates[i], "signal": round(sig[i], 2), "atr": round(atrs[i], 2),
                           "contract": ctx.get("contract"), "size_mult": size_mult(sig[i], direction, p)})
        _set_target(pos, p)
        stop = pos["stop"]
    if pos is not None:
        trades.append(_scaled(_mark_open(pos, closes[-1], dates[-1], stop, ctx)))
    return trades


def trail_2h_day(pos: dict, day_bars: list[dict], stop: float, trail: dict) -> tuple[tuple[float, str] | None, float]:
    """One day of an open trade on its 2H bars (asked 11 Dec 2026: "2H tsl — make it live").

    Each bar in time order: stop / target hit inside it first (so the stop is only ever tested
    against prices after it moved); then, on a completed bar once the trade has been ``start_r``
    in favour, the stop is pulled to ``atr_mult`` × 2H ATR behind the bar's close. Never loosens.
    A 2H bar still forming is checked for a hit but never moves the stop.
    Returns (hit or None, stop)."""
    sign = 1 if pos["direction"] == "long" else -1
    mult, start_r = float(trail.get("atr_mult", 3.0)), float(trail.get("start_r", 1.0))
    extra = pos["extra"]
    extra["trail_2h_days"] = extra.get("trail_2h_days", 0) + 1
    for b in day_bars:
        hit = intrabar_exit(pos, b, stop)
        if hit:
            return hit, stop
        if not b.get("complete"):
            continue
        _excursion(pos, b["close"])
        if b.get("atr") and pos["mfe_r"] >= start_r:
            new = b["close"] - sign * mult * b["atr"]
            moved = max(stop, new) if sign > 0 else min(stop, new)
            if moved != stop:
                extra["stop_by"] = "2h_trail"
            stop = moved
    return None, stop


def bars_2h_by_day(symbol: str, trail: dict, today: date | None = None) -> dict[str, list[dict]]:
    """2H bars of ``symbol`` (from the stored 1H research series), with the 2H ATR and a
    ``complete`` flag, grouped by day. Empty when no hourly bars are stored."""
    from backend.marketdata.candles import resample_hours
    from backend.research.intraday import hourly_bars
    hourly = hourly_bars(symbol)
    if not hourly:
        return {}
    exchange = "MCX" if kind_of(symbol) == "mcx" else "NSE"
    two = resample_hours(hourly, exchange, 2)
    atrs = wilder_atr(two, int(trail.get("atr_period", 14)))
    today_s = (today or date.today()).isoformat()
    last_n = sum(1 for h in hourly if h["ts"] >= two[-1]["ts"]) if two else 0
    out: dict[str, list[dict]] = {}
    for j, b in enumerate(two):
        last = j == len(two) - 1
        complete = (not last) or last_n >= 2 or b["ts"][:10] < today_s
        out.setdefault(b["ts"][:10], []).append({**b, "atr": atrs[j], "complete": complete})
    return out


def tsmom_state(bars: list[dict], p: dict) -> dict:
    closes = [b["close"] for b in bars]
    sig = signal_series(closes, p) if closes else []
    if not sig or sig[-1] is None:
        return {"signal": None, "reason": f"only {len(bars)} daily bars"}
    thr = float(p["entry_threshold"])
    want = "long" if sig[-1] >= thr else "short" if sig[-1] <= -thr else "flat"
    return {"signal": want, "value": round(sig[-1], 2), "date": bars[-1]["ts"][:10], "close": round(closes[-1], 2)}


# --- strategy entry points (registry) -----------------------------------------------------------

# --- Donchian squeeze breakout (asked 14 Dec 2026) ----------------------------------------------
# Volatility compression, then a range break: ATR(14) — as a % of the close, so a long trend's
# rising price does not read as rising volatility — in the bottom ``squeeze_pct`` % of its last
# ``pct_window`` days on one of the ``squeeze_within`` bars before the signal; the signal bar closes
# beyond the prior ``channel_days`` high (low) with a range of at least ``range_mult`` × the previous
# bar's ATR. Entry at the next open; stop ``stop_atr`` × ATR (1R); stop to breakeven at
# ``breakeven_at_r``; then trail the ``trail_days`` Donchian low (high) of completed bars; target
# ``target_r`` R (null = none); out after ``max_hold_days`` sessions. ``squeeze_pct: 100`` (or null)
# = no compression filter, for the comparison.

def atr_pct_ranks(bars: list[dict], atrs: list[float | None], window: int) -> list[float | None]:
    """Percentile (0–100) of today's ATR / close among the last ``window`` values, point in time."""
    vals = [(a / b["close"]) if a and b["close"] else None for a, b in zip(atrs, bars)]
    out: list[float | None] = [None] * len(vals)
    for i in range(window - 1, len(vals)):
        win = vals[i - window + 1:i + 1]
        if vals[i] is None or any(v is None for v in win):
            continue
        out[i] = round(100.0 * sum(1 for v in win if v <= vals[i]) / window, 1)
    return out


def squeeze_signal(bars: list[dict], i: int, p: dict, atrs: list[float | None],
                   ranks: list[float | None]) -> tuple[int, dict]:
    """(+1 long / -1 short / 0, detail) for bar ``i`` (its close known; bars after ``i`` unused)."""
    ch = int(p["channel_days"])
    if i < ch + 1 or atrs[i - 1] is None:
        return 0, {}
    prior = bars[i - ch:i]
    hi, lo = max(b["high"] for b in prior), min(b["low"] for b in prior)
    bar = bars[i]
    side = 1 if bar["close"] > hi else -1 if bar["close"] < lo else 0
    if side == 0:
        return 0, {}
    rng = bar["high"] - bar["low"]
    if rng < float(p["range_mult"]) * atrs[i - 1]:
        return 0, {"reason": "no range expansion"}
    within = int(p.get("squeeze_within", 5))
    recent = [r for r in ranks[max(0, i - within):i] if r is not None]
    pct = p.get("squeeze_pct")
    squeeze = min(recent) if recent else None
    if pct is not None and float(pct) < 100 and (squeeze is None or squeeze > float(pct)):
        return 0, {"reason": "no squeeze before the break"}
    return side, {"channel_high": round(hi, 2), "channel_low": round(lo, 2), "range_atr": round(rng / atrs[i - 1], 2),
                  "squeeze_rank": squeeze}


def simulate_squeeze(bars: list[dict], p: dict, symbol: str, ctx: dict,
                     start: str | None = None, end: str | None = None) -> list[dict]:
    closes = [b["close"] for b in bars]
    dates = [b["ts"][:10] for b in bars]
    atrs = wilder_atr(bars, int(p["atr_period"]))
    ranks = atr_pct_ranks(bars, atrs, int(p["pct_window"]))
    k, trail_n = float(p["stop_atr"]), int(p["trail_days"])
    be_r = p.get("breakeven_at_r")
    max_hold = int(p.get("max_hold_days") or 0)
    warm = max(int(p.get("warmup_bars", 120)), int(p["pct_window"]) + int(p["channel_days"]) + 2)
    trades: list[dict] = []
    pos: dict | None = None
    stop, held = 0.0, 0
    for i in range(warm, len(bars)):
        if pos is not None:
            sign = 1 if pos["direction"] == "long" else -1
            if dates[i] >= pos["entry_date"]:
                hit = intrabar_exit(pos, bars[i], stop)
                if hit:
                    reason = "breakeven_stop" if hit[1] == "trailing_stop" and abs(stop - pos["entry_price"]) < 1e-9 \
                        else hit[1]
                    trades.append(_close_trade(pos, hit[0], dates[i], reason, ctx))
                    pos = None
                    continue
                _excursion(pos, closes[i])
                held += 1
                if bars[i].get("partial"):
                    continue          # a partial bar can stop the trade, never move the stop or time it out
                if max_hold and held >= max_hold:
                    if i + 1 < len(bars):
                        trades.append(_close_trade(pos, bars[i + 1]["open"], dates[i + 1], "time_stop", ctx))
                        pos = None
                    continue
                if be_r and (closes[i] - pos["entry_price"]) * sign >= float(be_r) * pos["_risk_pts"]:
                    stop = max(stop, pos["entry_price"]) if sign > 0 else min(stop, pos["entry_price"])
                win = bars[max(0, i - trail_n + 1):i + 1]
                trail = min(b["low"] for b in win) if sign > 0 else max(b["high"] for b in win)
                if (trail - stop) * sign > 0 and (closes[i] - trail) * sign > 0:
                    stop = trail
            continue
        if end and dates[i] > end:
            break
        if bars[i].get("partial") or atrs[i] is None or i + 1 >= len(bars):
            continue
        sig, detail = squeeze_signal(bars, i, p, atrs, ranks)
        if sig == 0 or (sig > 0 and not p.get("long_enabled", True)) or (sig < 0 and not p.get("short_enabled", True)):
            continue
        entry_date = dates[i + 1]
        if (start and entry_date < start) or (end and entry_date > end):
            continue
        direction = "long" if sig > 0 else "short"
        pos = _open_trade(symbol, direction, entry_date, bars[i + 1]["open"], k * atrs[i], ctx,
                          {"signal_date": dates[i], "atr": round(atrs[i], 2), "contract": ctx.get("contract"),
                           **detail})
        _set_target(pos, p)
        stop, held = pos["stop"], 0
        # the entry bar (i + 1) is checked in the next loop pass
    if pos is not None:
        trades.append(_mark_open(pos, closes[-1], dates[-1], stop, ctx))
    return trades


def squeeze_state(bars: list[dict], p: dict) -> dict:
    """Today's numbers for the page: ATR percentile, the channel and whether the last bar broke it."""
    full = [b for b in bars if not b.get("partial")]
    need = int(p["pct_window"]) + int(p["channel_days"]) + 2
    if len(full) < need:
        return {"signal": None, "reason": f"only {len(full)} daily bars (need {need}+)"}
    atrs = wilder_atr(full, int(p["atr_period"]))
    ranks = atr_pct_ranks(full, atrs, int(p["pct_window"]))
    i = len(full) - 1
    sig, detail = squeeze_signal(full, i, p, atrs, ranks)
    ch = full[i - int(p["channel_days"]):i]
    pct = p.get("squeeze_pct")
    return {"signal": {1: "long", -1: "short", 0: "flat"}[sig], "date": full[i]["ts"][:10],
            "close": round(full[i]["close"], 2), "atr": round(atrs[i], 2) if atrs[i] else None,
            "atr_rank": ranks[i], "squeezed": ranks[i] is not None and pct is not None and ranks[i] <= float(pct),
            "channel_high": round(max(b["high"] for b in ch), 2), "channel_low": round(min(b["low"] for b in ch), 2),
            **({"note": detail["reason"]} if detail.get("reason") else {})}


SIMULATORS = {"trend_ewma": (simulate_ewma, ewma_state), "tsmom": (simulate_tsmom, tsmom_state),
              "donchian_squeeze": (simulate_squeeze, squeeze_state)}
GRID_KEYS = {"trend_portfolio": ("stop_atr", "max_lot_risk_pct", "max_open_risk_pct", "partial_mult", "capital",
                                 "target_r"),
             "donchian_squeeze": ("squeeze_pct", "channel_days", "stop_atr", "target_r", "range_mult", "trail_days"),
             "trend_ewma": ("fast", "slow", "entry_buffer_atr", "stop_atr", "trail_atr"),
             "tsmom": ("blocks", "block_days", "entry_threshold", "stop_atr", "trail_atr", "target_r", "breakeven_at_r",
                       "short_size_mult")}

# "Improvement tests" (asked 11 Dec 2026): each row = the strategy's own settings with one change,
# run side by side; none of these changes the live book.
IMPROVEMENT_TESTS: dict[str, dict] = {
    "Live settings": {},
    "Target 2R": {"target_r": 2.0},
    "Target 4R": {"target_r": 4.0},
    "No target (trail only)": {"target_r": None},
    "Breakeven at 1R": {"breakeven_at_r": 1.0},
    "Long only": {"short_size_mult": 0.0},
    "Shorts at half size": {"short_size_mult": 0.5},
    "Blended lookbacks 5/10/20": {"lookback_blend": [5, 10, 20]},
    "Size by signal strength": {"strength_sizing": {"full_at": 0.4, "partial_mult": 0.5}},
    "Stop 3 ATR": {"stop_atr": 3.0},
    "Stop 2.5 ATR": {"stop_atr": 2.5},
    "Trail 0.5 ATR from +1R": {"trail_atr": 0.5},
}


def stretches(bars: list[dict], p: dict) -> list[list[dict]]:
    """The unbroken stretches of a market's history (``max_gap_days``; unset = never cut, the old way)."""
    return segments(bars, int(p.get("max_gap_days") or 0))


def recent_stretch(bars: list[dict], p: dict) -> list[dict]:
    """The history since the last hole: all that today's signal may be computed from."""
    parts = stretches(bars, p)
    return parts[-1] if parts else []


def _state_of(state_fn: Callable, bars: list[dict], p: dict) -> dict:
    """Today's signal numbers on the recent stretch, naming the last hole in the history if there is one."""
    parts = stretches(bars, p)
    if not parts:
        return {"signal": None, "reason": "no daily bars stored"}
    st = state_fn(parts[-1], p)
    if len(parts) > 1:
        st["no_prices"] = f"{parts[-2][-1]['ts'][:10]} → {parts[-1][0]['ts'][:10]}"
    return st


def model_of(key: str, p: dict | None = None) -> str:
    """The simulator a strategy uses: its ``model`` (``tsmom_metals`` → ``tsmom``), else its own key."""
    return str((p or {}).get("model") or key)


def bars_with_today(symbol: str) -> list[dict]:
    """Stored daily bars plus today's partial bar from completed hourly bars (live runs)."""
    from backend.research.intraday import partial_today
    bars = daily_bars(symbol)
    try:
        part = partial_today(symbol, bars[-1]["ts"][:10] if bars else None)
    except Exception:                 # hourly data missing: the daily bars alone
        part = None
    return bars + [part] if part else bars


def run_trades(key: str, p: dict, start: str | None = None, end: str | None = None,
               bars_for: Callable[[str], list[dict]] | None = None,
               symbols: list[str] | None = None) -> tuple[list[dict], dict]:
    bars_for = bars_for or daily_bars
    if model_of(key, p) == "trend_portfolio":
        # 15 Dec 2026: one book over all markets (cross-market risk caps), so every market is
        # simulated together; ``symbols`` only filters which trades are returned.
        from backend.research import trend_portfolio
        series = {sym: bars_for(sym) for sym in p["instruments"]}
        trades, report = trend_portfolio.simulate(series, p, start, end)
        states = trend_portfolio.state(series, p)
        for sym, bars in series.items():
            if len(bars) < int(p.get("warmup_bars", 300)) + 5 and not (states.get(sym) or {}).get("no_prices"):
                states.setdefault(sym, {}).update(
                    note=f"{len(bars)} daily bars stored — download research history", short_history=True)
        if symbols is not None:
            trades = [t for t in trades if t["symbol"] in symbols]
        return trades, {**states, "_portfolio": report}
    sim, state_fn = SIMULATORS[model_of(key, p)]
    trades, states = [], {}
    for symbol in p["instruments"]:
        if symbols is not None and symbol not in symbols:
            continue
        bars = bars_for(symbol)
        states[symbol] = _state_of(state_fn, bars, p)
        parts = stretches(bars, p)
        need = int(p.get("warmup_bars", 300)) + 5
        if len(parts) > 1 and len(parts[-1]) < need:
            states[symbol]["note"] = f"{len(parts[-1])} daily bars since the last hole in the history (need {need})"
        elif len(bars) < need:
            states[symbol].update(note=f"{len(bars)} daily bars stored — download research history", short_history=True)
        if max((len(x) for x in parts), default=0) < need:
            continue
        ctx = _ctx(symbol)
        micro = ((p.get("micro") or {}).get("contracts") or {}).get(symbol)
        if micro:   # 18 Dec 2026: traded in the smallest MCX contract; MCX costs and rolls unchanged
            ctx.update(pv=float(micro["value_per_point"]), contract=micro["name"])
        trail = p.get("trail") or {}
        if trail.get("timeframe") == "2h":
            try:
                ctx["bars_2h_by_day"] = bars_2h_by_day(symbol, trail)
            except Exception:             # no hourly series: the daily trail alone
                ctx["bars_2h_by_day"] = {}
        for n, part in enumerate(parts, 1):      # each stretch starts afresh; no trade crosses a hole
            if len(part) >= need:
                trades += sim(part, p, symbol, {**ctx, "data_gap": n < len(parts)}, start, end)
    if p.get("micro"):
        trades = [x for x in (micro_terms(t, p) for t in trades) if x is not None]
    return trades, states


def micro_terms(t: dict, p: dict) -> dict | None:
    """A trade of the micro-contract book (18 Dec 2026) in the book's own terms. Lots = 1% of capital
    (1R) ÷ one micro lot's risk at the stop; when even one lot risks more, 1 lot is taken while it risks
    at most ``max_lot_risk_pct`` of capital, otherwise the trade is skipped (None). ``pnl_r`` becomes book
    R (rupees after costs ÷ 1R), so trades of different sizes add up; the trade's own R is kept in
    ``extra.trade_r``. Prices are the mini contract's continuous series, a stand-in for the micro
    contract's (same metal, same rupee price per unit)."""
    m = p["micro"]
    one_r = rcfg.one_r_rupees()
    capital = float(rcfg.load().get("capital", 1_000_000))
    extra = dict(t.get("extra") or {})
    lot_risk = float(extra.get("lot_risk_rupees") or 0)
    lots = int(t.get("lots") or 0)
    if lots == 0:
        if lot_risk <= 0 or lot_risk > float(m.get("max_lot_risk_pct", 2.0)) / 100 * capital:
            return None
        lots = 1
    extra.pop("size_note", None)
    contract = ((m.get("contracts") or {}).get(t["symbol"]) or {}).get("name")
    rupees = t.get("pnl_rupees")
    book_r = round(float(rupees) / one_r, 3) if rupees is not None else None
    extra.update(contract=contract, trade_r=t.get("pnl_r"), risk_rupees=round(lot_risk * lots, 0),
                 risk_pct_of_capital=round(lot_risk * lots / capital * 100, 2))
    return {**t, "lots": lots, "pnl_r": book_r, "extra": extra}


def micro_table(trades: list[dict], skipped: dict[str, int] | None = None) -> dict:
    """Per instrument: the contract, lots and rupee risk per trade (micro-contract book)."""
    from statistics import median
    out = {}
    for sym in sorted({t["symbol"] for t in trades} | set(skipped or {})):
        mine = [t for t in trades if t["symbol"] == sym]
        xs = [t.get("extra") or {} for t in mine]
        out[sym] = {"contract": xs[0].get("contract") if xs else None, "trades": len(mine),
                    "longs": sum(1 for t in mine if t["direction"] == "long"),
                    "shorts": sum(1 for t in mine if t["direction"] == "short"),
                    "median_lots": median(t["lots"] for t in mine) if mine else None,
                    "median_risk_pct": round(median(x["risk_pct_of_capital"] for x in xs), 2) if xs else None,
                    "largest_risk_pct": max((x["risk_pct_of_capital"] for x in xs), default=None),
                    "one_lot_over_1r": sum(1 for x in xs if x["risk_pct_of_capital"] > float(rcfg.load().get("risk_pct", 1.0))),
                    "skipped": (skipped or {}).get(sym, 0)}
    return out


def run_versions(key: str, bars_for: Callable[[str], list[dict]], symbols: list[str] | None) -> tuple[list[dict], dict]:
    """The live run over every settings version (``rcfg.versions``): a trade is followed to its end with
    the settings it was entered under, so an approved change never moves the stop of an open trade. A new
    version can't enter a market while a trade of an older one is still running there."""
    versions = rcfg.versions(key)
    if len(versions) == 1:
        return run_trades(key, versions[0][1], bars_for=bars_for, symbols=symbols)
    out: list[dict] = []
    states: dict = {}
    for n, (first, p) in enumerate(versions):
        nxt = versions[n + 1][0] if n + 1 < len(versions) else None
        last = (date.fromisoformat(nxt) - timedelta(days=1)).isoformat() if nxt else None
        if first and last and last < first:
            continue
        rows, states = run_trades(key, p, first, last, bars_for=bars_for, symbols=symbols)
        for t in sorted(rows, key=lambda r: r["entry_date"]):
            clash = any(o["symbol"] == t["symbol"] and o.get("_v") != n
                        and (o["status"] == "open" or o["exit_date"] > t["entry_date"]) for o in out)
            if not clash:
                out.append({**t, "_v": n})
    return [{k: v for k, v in t.items() if k != "_v"} for t in out], states


def carried(trades: list[dict]) -> dict[str, dict]:
    """Trades the rules still hold that were entered before the journal starts (``live_start``): symbol →
    trade. They are not journaled or counted anywhere, but the market can't be entered again until they close."""
    since = rcfg.live_start()
    return {t["symbol"]: t for t in trades if t.get("status") == "open" and str(t["entry_date"]) < since}


def _warn_short_history(key: str, p: dict, short: list[str], states: dict, today: date | None) -> None:
    """One Telegram message a day while a live book can't follow a market."""
    from backend.journal.panel import send_once
    label = p.get("label", key)
    need = int(p.get("warmup_bars", 300)) + 5
    names = ", ".join(f"{s} ({states[s].get('bars') or states[s]['note'].split()[0]} days of prices)" for s in short)
    try:
        send_once(today or date.today(), f"short_history:{key}",
                  f"<b>{label}: market not followed</b>\n{names}. The rule needs {need}. No signals, stop moves or exits "
                  "come from it until the older prices are downloaded. The app keeps trying; you can also press "
                  "Download research history on Research Lab.")
    except Exception:                       # an alert problem never stops the run
        pass


def live(key: str, today: date | None = None, group: str | None = None) -> dict:
    """Re-run over stored daily bars (+ today's partial bar from hourly bars, so stops and targets
    are hit during the session). ``group`` ("nse" / "mcx") limits it to that exchange's instruments."""
    from backend.research import journal
    from backend.research.data import group_of
    p = rcfg.strategy(key)
    symbols = [s for s in p["instruments"] if group is None or group_of(s) == group]
    trades, states = run_versions(key, bars_with_today, symbols)
    # 24 Dec 2026: a market without enough history was not simulated, which is not the same as "no trades":
    # its journal rows stay as they are (an open trade used to disappear without an exit)
    short = [s for s in symbols if (states.get(s) or {}).get("short_history")]
    synced = journal.sync(key, trades, rcfg.live_start(), symbols=[s for s in symbols if s not in short])
    out = {"status": "ok", **synced, "states": states}
    if short:
        out["short_history"] = short
        if (p.get("alerts") or {}).get("enabled"):
            _warn_short_history(key, p, short, states, today)
    if (p.get("alerts") or {}).get("enabled"):
        from backend.research import alerts
        try:
            out["alerts"] = alerts.notify(key, p, today=today,
                                          carried={s: t["direction"] for s, t in carried(trades).items()})
        except Exception as exc:          # an alert problem never stops the run
            out["alerts"] = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:200]}
    return out


def backtest(key: str, params: dict, progress: Callable[[str], None] | None = None) -> dict:
    """Base settings from research.yaml, overridden by ``params['overrides']``; with
    ``params['grid']`` (key → list of values) every combination is run (sensitivity, not
    selection) and the base combination's trades are returned."""
    base = {**rcfg.strategy(key), **(params.get("overrides") or {})}
    start, end = params.get("start_date"), params.get("end_date")
    trades, states = run_trades(key, base, start, end)
    extra = {"sizing": sizing_table(trades)}
    if base.get("micro"):   # 18 Dec 2026: lots and risk per trade, and the same signals in mini lots
        from backend.research.stats import stats
        mini = {k: v for k, v in base.items() if k not in ("micro", "label")}
        mini_trades, _ = run_trades("trend_ewma", mini, start, end)
        kept = {(t["symbol"], t["entry_date"]) for t in trades}
        skipped: dict[str, int] = {}
        for t in mini_trades:
            if (t["symbol"], t["entry_date"]) not in kept:
                skipped[t["symbol"]] = skipped.get(t["symbol"], 0) + 1
        extra["micro"] = micro_table(trades, skipped)
        extra["mini_same_signals"] = stats(mini_trades)
    if model_of(key, base) == "trend_portfolio":
        from backend.research import trend_portfolio as tp
        extra.update(portfolio=states.get("_portfolio"), by_market=tp.by_market(trades),
                     split=tp.split_stats(trades, params.get("split_date")),
                     compare=tp.compare_books(start, end, params.get("split_date")))
    if params.get("preset") == "improvements" and model_of(key, base) == "tsmom":
        extra["improvements"] = improvement_rows(key, base, start, end, params.get("split_date"), progress)
    grid_rows = []
    grid = {k: v for k, v in (params.get("grid") or {}).items() if k in GRID_KEYS[model_of(key, base)] and v}
    combos = list(product(*grid.values())) if grid else []
    from backend.research.stats import stats
    for n, combo in enumerate(combos, 1):
        p = {**base, **dict(zip(grid.keys(), combo))}
        if model_of(key, p) == "trend_ewma" and int(p["fast"]) >= int(p["slow"]):
            continue
        rows, _ = run_trades(key, p, start, end)
        grid_rows.append({"params": dict(zip(grid.keys(), combo)), **stats(rows)})
        if progress:
            progress(f"grid {n}/{len(combos)}")
    return {"trades": trades, "grid": grid_rows, "settings": base, "extra": extra}


def improvement_rows(key: str, base: dict, start: str | None, end: str | None, split: str | None,
                     progress: Callable[[str], None] | None = None) -> list[dict]:
    """One row per ``IMPROVEMENT_TESTS`` entry: all trades, train / test and per instrument (train / test)."""
    from backend.research.stats import stats
    rows = []
    for n, (name, change) in enumerate(IMPROVEMENT_TESTS.items(), 1):
        rows_trades, _ = run_trades(key, {**base, **change}, start, end)
        closed = [t for t in rows_trades if t.get("status") == "closed"]
        row = {"name": name, "change": change, "all": stats(rows_trades), "by_symbol": {}}
        if split:
            row["train"] = stats(t for t in closed if str(t["entry_date"]) < split)
            row["test"] = stats(t for t in closed if str(t["entry_date"]) >= split)
        for sym in sorted({t["symbol"] for t in closed}):
            mine = [t for t in closed if t["symbol"] == sym]
            row["by_symbol"][sym] = {"all": stats(mine)}
            if split:
                row["by_symbol"][sym]["train"] = stats(t for t in mine if str(t["entry_date"]) < split)
                row["by_symbol"][sym]["test"] = stats(t for t in mine if str(t["entry_date"]) >= split)
        rows.append(row)
        if progress:
            progress(f"improvement tests {n}/{len(IMPROVEMENT_TESTS)}")
    return rows


def sizing_table(trades: list[dict]) -> dict:
    """Per instrument: the median rupee risk of one lot at the stop and the capital at which that is
    1% (the research book's risk per trade) — can the book be traded at its own size?"""
    from statistics import median
    risk_pct = float(rcfg.load().get("risk_pct", 1.0))
    capital = float(rcfg.load().get("capital", 1_000_000))
    out = {}
    for sym in sorted({t["symbol"] for t in trades}):
        risks = [float((t.get("extra") or {}).get("lot_risk_rupees") or 0) for t in trades if t["symbol"] == sym]
        risks = [r for r in risks if r > 0]
        if not risks:
            continue
        med = median(risks)
        out[sym] = {"trades": len(risks), "median_lot_risk": round(med, 0), "max_lot_risk": round(max(risks), 0),
                    "median_risk_pct_of_capital": round(med / capital * 100, 2),
                    "capital_for_1_lot": round(med * 100 / risk_pct, -3)}
    return out


def status(key: str) -> dict:
    """Signal state per instrument now (nothing stored)."""
    p = rcfg.strategy(key)
    states = {}
    if model_of(key, p) == "trend_portfolio":
        from backend.research import trend_portfolio
        series = {sym: daily_bars(sym) for sym in p["instruments"]}
        states = trend_portfolio.state(series, p)
        for sym, bars in series.items():
            states.setdefault(sym, {})["bars"] = len(bars)
        _, report = trend_portfolio.simulate(series, p, rcfg.live_start())
        return {"settings": p, "states": states, "lot_risk": report["lot_risk"]}
    _, state_fn = SIMULATORS[model_of(key, p)]
    for symbol in p["instruments"]:
        bars = daily_bars(symbol)
        states[symbol] = _state_of(state_fn, bars, p)
        states[symbol]["bars"] = len(bars)
    try:                                    # 23 Dec 2026: why a market with a signal gives no new trade
        old = carried(run_versions(key, daily_bars, None)[0])
    except Exception:
        old = {}
    for symbol, t in old.items():
        states[symbol]["old_trade"] = (f"{t['direction']} since {t['entry_date']} at {t['entry_price']:,.2f}, before the "
                                       f"journal began: not counted, no new entry until it closes")
    out = {"settings": p, "states": states}
    if (p.get("alerts") or {}).get("enabled"):
        from backend.research import alerts
        out["alerts"] = alerts.recent(key)
    return out
