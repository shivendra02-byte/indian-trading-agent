"""Bought-option trades on real 5-minute premiums (NIFTY option buying v2, 21 Dec 2026).

Pure functions shared by the journal tracker (live shadow records), the backtest and the
tests. The index decides whether the trade is wrong; the option's own 5-minute bars decide
the result:

* fill at the option's **open** of the bar after the signal bar (no limit fill at the signal
  close: that isn't realistic for an option);
* 1R = the smaller of the estimated premium loss at the index stop (|entry − stop| × delta at
  the fill) and the hard premium stop (``max_premium_loss_pct`` of the fill);
* size = risk budget (``risk_pct`` of capital) ÷ (1R × lot size), whole lots; 0 lots → skipped;
* exits, first one wins (stops before targets inside a bar): index stop (premium estimated
  from the option bar's open and delta, kept inside the bar's range; an index gap through
  the stop exits at the option's open), hard premium stop / breakeven stop; at +1R book
  ``partial_fraction`` when there are ≥ ``partial_min_lots`` lots and move the premium stop to
  breakeven + estimated costs; after that the index stop trails ``trail_atr`` × ATR behind the
  best close and a close back through the 5-minute EMA20 exits; +``final_target_r`` R exits the
  rest (unless ``keep_trailing``); optional time stop (+``time_stop_min_r`` R not reached within
  ``time_stop_bars`` bars); everything out at the close of the bar ending at ``exit_time``.

R is reported gross, as costs (``spread_research.cost_points``: slippage, brokerage, STT,
exchange, GST, stamp, SEBI) and net. Intrabar order inside one 5-minute bar is unknown, so a
bar that touches a stop and a target counts as the stop.
"""

from __future__ import annotations

import math
from datetime import date, datetime, time, timedelta
from typing import Sequence

BAR = timedelta(minutes=5)


# --- contract choice -----------------------------------------------------------------------------

def trading_days_left(day: date, expiry: date) -> int:
    """NSE trading days after ``day`` up to and including ``expiry``."""
    from backend.marketdata.instruments import trading_days_until
    return trading_days_until(expiry, day)


def pick_expiry(expiries: Sequence[str], day: date, min_days: int) -> str | None:
    """Nearest expiry with at least ``min_days`` trading days left after ``day``."""
    for e in sorted(expiries):
        if e >= day.isoformat() and trading_days_left(day, date.fromisoformat(e)) >= min_days:
            return e
    return None


def strike_for(spot: float, direction: str, step: int, offset: int = 0) -> float:
    """ATM strike, or ``offset`` strikes in the money (lower for a call, higher for a put)."""
    atm = round(spot / step) * step
    return float(atm - offset * step if direction == "long" else atm + offset * step)


def option_forward(index: float | None, future: float | None, option_expiry: str, future_expiry: str | None,
                   at: datetime) -> float | None:
    """The index's forward for the option's own expiry (28 Dec 2026: the January future was used for an option
    expiring in December, which understated delta and 1R and bought too many lots). The future's premium over the
    index is scaled to the option's shorter life; without a future or its expiry, the index itself."""
    if not index:
        return future
    if not future or not future_expiry:
        return index
    left = lambda e: max((datetime.combine(date.fromisoformat(str(e)[:10]), time(15, 30)) - at).total_seconds(), 0)   # noqa: E731
    whole = left(future_expiry)
    return index + (future - index) * min(left(option_expiry) / whole, 1.0) if whole else index


def entry_delta(premium: float, forward: float, strike: float, kind: str, expiry: str,
                at: datetime) -> tuple[float, float | None]:
    """(|delta|, IV) at ``at`` from the option's price (Black-76, r = 0); (0.5, None) when no
    volatility reproduces the price."""
    from backend.options import black76
    end = datetime.combine(date.fromisoformat(expiry), time(15, 30))
    T = max((end - at).total_seconds(), 300) / (365 * 86400)
    iv = black76.implied_vol(premium, forward, strike, T, 0.0, kind) if premium and forward else None
    if not iv:
        return 0.5, None
    d = abs(black76.greeks(forward, strike, T, 0.0, iv, kind)["delta"])
    return (round(d, 3) if d > 0.05 else 0.5), round(iv, 4)


# --- costs ---------------------------------------------------------------------------------------

def cost_points(symbol: str, day: str, strike: float, kind: str, fill: float, exit_: float | None,
                lots: int, lot_size: int, costs: dict, slippage: float | None = None) -> float:
    """Round-trip costs of one bought option, in premium points per unit."""
    from backend.options.spread_research import cost_points as spread_cost_points
    c = dict(costs)
    if slippage is not None:
        c["slippage_points_per_leg"] = {**c["slippage_points_per_leg"], symbol: float(slippage)}
    trade = {"legs": [{"side": "long", "price": fill, "strike": strike, "type": kind}],
             "lot_size": lot_size, "lots": max(1, lots), "symbol": symbol, "signal_date": day}
    exits = {(strike, kind): exit_} if exit_ is not None else None
    return spread_cost_points(trade, exits, c)


def lots_for(one_r: float, lot_size: int, capital: float, risk_pct: float) -> int:
    if one_r <= 0 or lot_size <= 0:
        return 0
    return max(0, math.floor(capital * risk_pct / 100 / (one_r * lot_size)))


# --- day limits ------------------------------------------------------------------------------------

def day_block(today: Sequence[dict], cfg: dict) -> str | None:
    """Why a book may not open another trade today. ``today`` = the book's trades of the day in
    signal order, each with ``status`` (pending / open / closed / no_fill / skipped) and ``r``."""
    taken = [t for t in today if t.get("status") not in ("no_fill", "skipped")]
    if any(t.get("status") in ("pending", "open") for t in taken):
        return "a position is already open"
    if len(taken) >= cfg["max_trades_day"]:
        return f"{cfg['max_trades_day']} trades already today"
    closed = [t.get("r") or 0.0 for t in taken if t.get("status") == "closed"]
    k = cfg["max_losses_in_row"]
    if k and len(closed) >= k and all(r < 0 for r in closed[-k:]):
        return f"{k} losses in a row today"
    if closed and sum(closed) <= -cfg["daily_stop_r"]:
        return f"daily stop: {sum(closed):.2f}R today"
    return None


# --- the trade -------------------------------------------------------------------------------------

def simulate(*, direction: str, entry: float, stop: float, atr: float, index_bars: Sequence[dict],
             option_bars: Sequence[dict], fill_after: str, cfg: dict, delta_fn, lot_size: int,
             capital: float, time_stop: bool, costs: dict, symbol: str, strike: float, kind: str,
             final: bool = True) -> dict:
    """Follow one bought option. ``index_bars``: the index's 5-minute bars from the signal bar's
    end on (same day), each with ``ema`` = the 5-minute EMA20 at that bar; ``option_bars``: the
    option's 5-minute bars of the day; ``fill_after``: the signal bar's end (ISO);
    ``delta_fn(premium, fill_ts)`` → (|delta|, IV) at the fill. ``final``: the day's bars are
    complete (no fill → ``no_fill``, nothing left open), else ``pending`` / ``open``."""
    s = 1 if direction == "long" else -1
    day = fill_after[:10]
    opt = {b["ts"]: b for b in option_bars if b["ts"][:10] == day}
    first = next((b for b in sorted(opt.values(), key=lambda x: x["ts"]) if b["ts"] >= fill_after[:19]), None)
    if first is None:
        return {"status": "no_fill" if final else "pending",
                **({"reason": "no option bar after the signal"} if final else {})}
    fill_ts, p_fill = first["ts"], float(first["open"])
    if p_fill <= 0:
        return {"status": "no_fill", "reason": "no option price"}
    delta, iv = delta_fn(p_fill, datetime.fromisoformat(fill_ts))
    est = abs(entry - stop) * delta
    hard = p_fill * cfg["max_premium_loss_pct"] / 100
    one_r = min(est, hard) if est > 0 else hard
    lots = lots_for(one_r, lot_size, capital, cfg["risk_pct"])
    base = {"fill_ts": fill_ts, "premium_fill": round(p_fill, 2), "delta_at_entry": delta, "iv_at_entry": iv,
            "one_r_premium": round(one_r, 2), "est_premium_risk": round(est, 2), "lots": lots,
            "lot_size": lot_size, "risk_basis": "index stop" if est <= hard else "premium stop"}
    if lots < 1:
        return {"status": "skipped", "reason": "size 0: one lot risks more than the budget", **base}
    cost_unit = cost_points(symbol, day, strike, kind, p_fill, p_fill, lots, lot_size, costs, cfg.get("slippage_points"))
    p_stop = p_fill - hard
    idx_stop = stop
    be = trailing = False
    best = None
    open_lots = lots
    exits: list[tuple[int, float, str, str]] = []
    hi = lo = p_fill
    n = 0
    exit_time = cfg["exit_time"]
    for b in index_bars:
        if b["ts"] < fill_ts:
            continue
        ob = opt.get(b["ts"])
        if ob is None:
            continue
        n += 1
        o_open = float(ob["open"]) if n > 1 else p_fill
        # 1. stops (stop first when a bar also reaches a target)
        hits = []
        if float(ob["low"]) <= p_stop:
            hits.append((min(o_open, p_stop), "breakeven_stop" if be else "premium_stop"))
        if s * ((b["low"] if s > 0 else b["high"]) - idx_stop) <= 0:
            if s * (b["open"] - idx_stop) <= 0:
                px = o_open
            else:
                px = o_open + delta * s * (idx_stop - b["open"])
                px = min(max(px, float(ob["low"])), float(ob["high"]))
            hits.append((px, "trail_stop" if trailing else "index_stop"))
        if hits:
            px, why = min(hits)
            lo = min(lo, float(ob["low"]))
            exits.append((open_lots, max(px, 0.05), why, b["ts"]))
            open_lots = 0
            break
        hi = max(hi, float(ob["high"]))
        lo = min(lo, float(ob["low"]))
        # 2. targets on the option's high
        if not be and hi >= p_fill + cfg["breakeven_at_r"] * one_r:
            be = True
            p_stop = max(p_stop, p_fill + cost_unit)
        if hi >= p_fill + cfg["partial_at_r"] * one_r and open_lots == lots and lots >= cfg["partial_min_lots"]:
            part = max(1, math.floor(lots * cfg["partial_fraction"]))
            if part < lots:
                exits.append((part, p_fill + cfg["partial_at_r"] * one_r, "partial", b["ts"]))
                open_lots -= part
        if not cfg.get("keep_trailing") and hi >= p_fill + cfg["final_target_r"] * one_r:
            exits.append((open_lots, p_fill + cfg["final_target_r"] * one_r, "target", b["ts"]))
            open_lots = 0
            break
        # 3. on the close
        end = (datetime.fromisoformat(b["ts"]) + BAR).strftime("%H:%M")
        close_exit = None
        if be:
            best = b["close"] if best is None else (max(best, b["close"]) if s > 0 else min(best, b["close"]))
            new = best - s * cfg["trail_atr"] * atr
            if s * (new - idx_stop) > 0:
                idx_stop, trailing = new, True
            if cfg.get("ema_exit") and b.get("ema") is not None and s * (b["close"] - b["ema"]) < 0:
                close_exit = "ema_exit"
        if close_exit is None and time_stop and n == cfg["time_stop_bars"] \
                and hi < p_fill + cfg["time_stop_min_r"] * one_r:
            close_exit = "time_stop"
        if close_exit is None and end >= exit_time:
            close_exit = "session_end"
        if close_exit:
            exits.append((open_lots, float(ob["close"]), close_exit, b["ts"]))
            open_lots = 0
            break
    result = {**base, "mfe_r": round((hi - p_fill) / one_r, 3), "mae_r": round((lo - p_fill) / one_r, 3),
              "bars_held": n, "index_stop_now": round(idx_stop, 2), "premium_stop_now": round(p_stop, 2),
              "stop_state": "trailing" if trailing else "breakeven" if be else "initial"}
    if open_lots:
        if final:   # data ran out before the session end (a gap in the option bars)
            last = max((x for x in opt.values() if x["ts"] >= fill_ts), key=lambda x: x["ts"])
            exits.append((open_lots, float(last["close"]), "data_end", last["ts"]))
        else:
            return {"status": "open", **result,
                    **({"partial": exits} if exits else {})}
    avg_exit = sum(q * p for q, p, _, _ in exits) / lots
    costs_pts = cost_points(symbol, day, strike, kind, p_fill, avg_exit, lots, lot_size, costs,
                            cfg.get("slippage_points"))
    gross = avg_exit - p_fill
    reason = exits[-1][2]
    return {"status": "closed", **result, "exit_ts": exits[-1][3], "exit_reason": reason,
            "premium_exit": round(avg_exit, 2), "partial_booked": any(e[2] == "partial" for e in exits),
            "premium_r_gross": round(gross / one_r, 3), "cost_r": round(costs_pts / one_r, 3),
            "premium_r_net": round((gross - costs_pts) / one_r, 3),
            "pnl_rupees": round((gross - costs_pts) * lots * lot_size, 2),
            "charges": round(costs_pts * lots * lot_size, 2)}


def with_ema(bars: Sequence[dict], period: int) -> list[dict]:
    """Copies of ``bars`` with ``ema`` = EMA(period) of the closes at each bar."""
    from backend.signals.indicators import ema
    e = ema([b["close"] for b in bars], period)
    return [{**b, "ema": e[k]} for k, b in enumerate(bars)]
