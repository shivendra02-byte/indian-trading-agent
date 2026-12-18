"""Bar-by-bar trade outcome simulation (pure functions).

Used for every journal record — paper trades and shadow trades alike — and
later by the backtester. Conservative conventions:
* A limit entry fills if price trades through it in the entry window; if the
  bar opens beyond the entry in our favour, the fill is at the open.
* No fill if the market opens beyond the stop before we are filled.
* If one bar touches both stop and target, the stop is assumed first.
* A gap through the stop exits at the open (no free stop); a gap through the
  target exits at the open too.
* MFE/MAE are measured from the fill, in R and in price.
* Exit management (``global.exit_management`` in the YAML) decides the real
  exit: ``fixed`` (stop/target/time stop only), ``breakeven`` (after
  ``breakeven_at_r`` in favour the stop moves to entry + ``breakeven_lock_r``)
  or ``breakeven_trail`` (breakeven as above, then from ``trail_start_r`` the
  stop trails ``trail_atr`` ATR behind the best close, never below breakeven).
  The stop only moves after a bar has closed, and only to a level that bar
  closed beyond: a bar that reaches 1R and closes back below the entry leaves
  the original stop in place until a later bar closes above breakeven.
* ``step_trail`` (17 Dec 2026, Auto-Tune): every full ``step_atr`` ATR the best close has moved in our
  favour from the fill shifts the initial stop by ``step_move_atr`` ATR (same close-beyond rule).
* Early exit (18 Dec 2026, ``early_exit_bars`` / ``early_exit_min_r`` on any mode): a trade whose best
  move has not reached ``early_exit_min_r`` R by the close of its ``early_exit_bars``-th bar (the fill
  bar counts as the first) closes at that close, reason ``early_exit``. Recorded with the same
  exit without it (``no_early_exit``) so the two can be compared on the same trades.
* Trailing shadow exit: after 1.5R in favour, the stop moves to breakeven, then
  trails 2 ATR behind the best close. Same target and time stop. Recorded next
  to the real exit for comparison, as is the plain fixed exit when the real
  exit is managed.
"""

from __future__ import annotations

from typing import Sequence

TRAIL_START_R = 1.5
TRAIL_ATR = 2.0


def _touch(bar: dict, level: float, s: int, side: str) -> bool:
    """side 'adverse': price moved against us to ``level``; 'favour': in our favour."""
    if side == "adverse":
        return bar["low"] <= level if s > 0 else bar["high"] >= level
    return bar["high"] >= level if s > 0 else bar["low"] <= level


EXIT_MODES = ("fixed", "breakeven", "breakeven_trail", "step_trail")


def step_stop(initial_stop: float, fill: float, best_close: float, close: float, s: int, atr: float | None,
              step_atr: float, step_move_atr: float | None = None) -> float | None:
    """The stepped stop: one shift of ``step_move_atr`` ATR (default: the step itself) for every full
    ``step_atr`` ATR of favourable move. None when no step is complete, or when ``close`` is not beyond
    the new level (a stop can't be placed on the wrong side of the market)."""
    if not atr or atr <= 0 or not step_atr or step_atr <= 0:
        return None
    steps = int(s * (best_close - fill) / (step_atr * atr) + 1e-9)
    if steps < 1:
        return None
    level = initial_stop + s * steps * (step_move_atr or step_atr) * atr
    return level if s * (close - level) > 0 else None


def _run_exit(bars: Sequence[dict], start: int, fill: float, stop: float, target: float, s: int,
              time_stop_date: str, atr: float | None, trailing: bool, fill_bar_done: bool,
              trail_start_r: float = TRAIL_START_R, trail_atr: float = TRAIL_ATR,
              breakeven_at_r: float | None = None, breakeven_lock_r: float = 0.0,
              exit_ref_field: str | None = None, step_atr: float | None = None,
              step_move_atr: float | None = None, early_exit_bars: int | None = None,
              early_exit_min_r: float = 0.5) -> dict:
    """``trailing``: trail ``trail_atr`` ATR behind the best close once the trade
    is ``trail_start_r`` in favour (floor: breakeven). ``breakeven_at_r``: move
    the stop to fill + ``breakeven_lock_r`` R once that far in favour."""
    risk = s * (fill - stop)
    best_fav = worst_adv = 0.0                     # price distance from fill
    best_close = fill
    trail = stop
    breakeven = fill + s * breakeven_lock_r * risk
    risk_free = {"ts": None}   # first bar whose close moved the stop to the fill or beyond (7 Dec 2026)

    def _rf(res: dict) -> dict:
        return {**res, "risk_free_ts": risk_free["ts"]}

    def reason_for(level: float, gap: bool) -> str:
        if level == stop:
            return "gap_stop" if gap else "stop"
        return "breakeven_stop" if abs(level - breakeven) < 1e-9 else "trail_stop"
    for i in range(start, len(bars)):
        b = bars[i]
        first = i == start and fill_bar_done       # the fill bar: no gap logic, open already used
        if not first:
            if s * (b["open"] - trail) <= 0:
                return _rf(_exit(b, b["open"], reason_for(trail, True), fill, risk, s,
                             best_fav, max(worst_adv, s * (fill - b["open"])), i))
            if s * (b["open"] - target) >= 0:
                return _rf(_exit(b, b["open"], "target", fill, risk, s, max(best_fav, s * (b["open"] - fill)), worst_adv, i))
        adverse = s * (fill - (b["low"] if s > 0 else b["high"]))
        favour = s * ((b["high"] if s > 0 else b["low"]) - fill)
        if _touch(b, trail, s, "adverse"):
            return _rf(_exit(b, trail, reason_for(trail, False), fill, risk, s, best_fav, max(worst_adv, s * (fill - trail)), i))
        if _touch(b, target, s, "favour"):
            return _rf(_exit(b, target, "target", fill, risk, s, max(best_fav, s * (target - fill)),
                         max(worst_adv, adverse), i))
        best_fav, worst_adv = max(best_fav, favour), max(worst_adv, adverse)
        if s * (b["close"] - best_close) > 0:
            best_close = b["close"]
        managed = breakeven_at_r is not None
        # Managed exits only move the stop to a level the bar closed beyond: a stop
        # can't be placed on the wrong side of the market, so it waits for a better close.
        if managed and best_fav >= breakeven_at_r * risk and s * (breakeven - trail) > 0 \
                and s * (b["close"] - breakeven) > 0:
            trail = breakeven
        if trailing and atr and best_fav >= trail_start_r * risk and (not managed or s * (trail - breakeven) >= 0):
            floor = breakeven if managed else fill
            candidate = max(floor, best_close - trail_atr * atr) if s > 0 else min(floor, best_close + trail_atr * atr)
            if not managed or s * (b["close"] - candidate) > 0:
                trail = max(trail, candidate) if s > 0 else min(trail, candidate)
        if step_atr:
            level = step_stop(stop, fill, best_close, b["close"], s, atr, step_atr, step_move_atr)
            if level is not None and s * (level - trail) > 0:
                trail = level
        if risk_free["ts"] is None and s * (trail - fill) >= 0:
            risk_free["ts"] = b["ts"]
        # 9 Dec 2026 (experiment): close beyond a moving reference (e.g. the 10-day EMA) on a daily
        # bar that carries it → exit at that close. Bars without the field never trigger it.
        ref = b.get(exit_ref_field) if exit_ref_field and b.get("eod", True) else None
        if ref is not None and not first and s * (b["close"] - ref) < 0:
            return _rf(_exit(b, b["close"], "ema_exit", fill, risk, s, best_fav, worst_adv, i))
        if early_exit_bars and i - start + 1 == early_exit_bars and best_fav < early_exit_min_r * risk:
            return _rf(_exit(b, b["close"], "early_exit", fill, risk, s, best_fav, worst_adv, i))
        if b["ts"][:10] >= time_stop_date and b.get("eod", True):
            return _rf(_exit(b, b["close"], "time_stop", fill, risk, s, best_fav, worst_adv, i))
    state = "initial" if trail == stop else "breakeven" if abs(trail - breakeven) < 1e-9 else "trailing"
    return {"status": "open", "mfe_r": round(best_fav / risk, 3), "mae_r": round(worst_adv / risk, 3),
            "trail_stop": round(trail, 4), "stop_state": state,
            "last_close": round(bars[-1]["close"], 4) if len(bars) > start else None,
            "risk_free_ts": risk_free["ts"]}


def _exit(bar, price, reason, fill, risk, s, fav, adv, i) -> dict:
    return {"status": "closed", "exit_ts": bar["ts"], "exit_price": round(price, 4), "exit_reason": reason,
            "pnl_r": round(s * (price - fill) / risk, 3), "mfe_r": round(fav / risk, 3),
            "mae_r": round(adv / risk, 3), "exit_index": i}


def _early_kwargs(rule: dict) -> dict:
    """The early exit of a rule (18 Dec 2026); empty when it has none."""
    bars = rule.get("early_exit_bars")
    if not bars:
        return {}
    return {"early_exit_bars": int(bars), "early_exit_min_r": float(rule.get("early_exit_min_r") or 0.5)}


def _managed_kwargs(exit_rule: dict | None, early: bool = True) -> dict | None:
    """``_run_exit`` arguments for the real exit; None = fixed exit. ``early``: include the early exit."""
    rule = exit_rule or {}
    mode = rule.get("mode", "fixed")
    if mode not in EXIT_MODES:
        raise ValueError(f"exit mode must be one of {EXIT_MODES}")
    extra = _early_kwargs(rule) if early else {}
    if mode == "fixed":
        return {"trailing": False, **extra} if extra else None
    if mode == "step_trail":
        step = float(rule.get("step_atr") or 0.5)
        return {"trailing": False, "step_atr": step, "step_move_atr": float(rule.get("step_move_atr") or step),
                **extra}
    kw = {"breakeven_at_r": float(rule.get("breakeven_at_r", 1.0)),
          "breakeven_lock_r": float(rule.get("breakeven_lock_r", 0.0)), "trailing": False, **extra}
    if mode == "breakeven_trail":
        kw.update(trailing=True, trail_start_r=float(rule.get("trail_start_r", kw["breakeven_at_r"])),
                  trail_atr=float(rule.get("trail_atr", TRAIL_ATR)))
    return kw


def simulate(*, direction: str, entry: float, stop: float, target: float, atr: float | None,
             bars: Sequence[dict], fill_until: str, time_stop_date: str,
             trail_start_r: float = TRAIL_START_R, trail_atr: float = TRAIL_ATR,
             exit_rule: dict | None = None, entry_type: str = "limit",
             exit_ref_field: str | None = None) -> dict:
    """``bars``: chronological bars from the start of the entry window onward.
    ``fill_until``: last bar ts (exclusive) in which the limit entry may fill.
    ``time_stop_date``: exit at the close of the last bar of this date.
    Daily bars are end-of-day bars; intraday bars mark their last bar of the day
    with ``eod=True`` (the caller sets it).
    ``exit_rule``: ``global.exit_management`` as a dict (None = fixed exit).
    ``trail_start_r`` / ``trail_atr``: the trailing *shadow* exit.
    ``entry_type``: "limit" (fills when price comes back to ``entry``) or "stop" (a buy / sell stop:
    fills when price trades through ``entry`` in the trade's direction, at the open if it gaps past).
    ``exit_ref_field``: the real exit also closes on a daily close beyond ``bar[exit_ref_field]``."""
    s = 1 if direction == "long" else -1
    fill = fill_i = None
    for i, b in enumerate(bars):
        if b["ts"] >= fill_until:
            break
        if s * (b["open"] - stop) <= 0:
            return {"status": "no_fill", "reason": "opened beyond the stop"}
        if entry_type == "stop":
            if _touch(b, entry, s, "favour"):
                fill = max(b["open"], entry) if s > 0 else min(b["open"], entry)
                fill_i = i
                break
        elif _touch(b, entry, s, "adverse"):
            fill = min(b["open"], entry) if s > 0 else max(b["open"], entry)
            fill_i = i
            break
    if fill is None:
        if bars and bars[-1]["ts"] >= fill_until:
            return {"status": "no_fill", "reason": "stop entry not triggered in the entry window" if entry_type == "stop"
                    else "limit not reached in the entry window"}
        return {"status": "pending"}
    base = {"fill_ts": bars[fill_i]["ts"], "fill_price": round(fill, 4), "risk_per_unit": round(s * (fill - stop), 4)}
    if base["risk_per_unit"] <= 0:
        return {"status": "no_fill", "reason": "fill at or beyond the stop"}
    keep = ("status", "exit_ts", "exit_price", "exit_reason", "pnl_r")
    fixed = _run_exit(bars, fill_i, fill, stop, target, s, time_stop_date, atr, trailing=False, fill_bar_done=True)
    trail = _run_exit(bars, fill_i, fill, stop, target, s, time_stop_date, atr, trailing=True, fill_bar_done=True,
                      trail_start_r=trail_start_r, trail_atr=trail_atr)
    managed = _managed_kwargs(exit_rule)
    real = fixed
    if managed is not None:
        real = _run_exit(bars, fill_i, fill, stop, target, s, time_stop_date, atr, fill_bar_done=True,
                         exit_ref_field=exit_ref_field, **managed)
    elif exit_ref_field:
        real = _run_exit(bars, fill_i, fill, stop, target, s, time_stop_date, atr, trailing=False,
                         fill_bar_done=True, exit_ref_field=exit_ref_field)
    out = {**base, **{k: v for k, v in real.items() if k != "exit_index"}}
    out["trail"] = {k: v for k, v in trail.items() if k in keep}
    if _early_kwargs(exit_rule or {}):   # the same exit without the early exit, for comparison
        plain = _managed_kwargs(exit_rule, early=False)
        alt = (_run_exit(bars, fill_i, fill, stop, target, s, time_stop_date, atr, fill_bar_done=True,
                         exit_ref_field=exit_ref_field, **plain) if plain is not None else fixed)
        out["no_early_exit"] = {k: v for k, v in alt.items() if k in keep}
    if managed is not None:
        out["exit_mode"] = (exit_rule or {}).get("mode")
        out["fixed"] = {k: v for k, v in fixed.items() if k in keep}
    return out


# --- charges (Zerodha equity delivery) --------------------------------------------

def delivery_charges(buy_value: float, sell_value: float) -> float:
    """Approximate all-in delivery charges: STT 0.1% both sides, stamp duty 0.015%
    on buy, NSE transaction 0.00297% + SEBI 0.0001% both sides, 18% GST on
    exchange + SEBI fees, DP charge ₹15.34 per sell. Brokerage ₹0."""
    stt = 0.001 * (buy_value + sell_value)
    stamp = 0.00015 * buy_value
    exch = 0.0000297 * (buy_value + sell_value)
    sebi = 0.000001 * (buy_value + sell_value)
    gst = 0.18 * (exch + sebi)
    dp = 15.34 if sell_value else 0.0
    return round(stt + stamp + exch + sebi + gst + dp, 2)


def futures_charges(buy_value: float, sell_value: float, exchange: str = "NFO") -> float:
    """Approximate Zerodha futures charges for one round trip.

    Brokerage: lower of ₹20 or 0.03% per executed order. NSE futures: STT 0.05%
    on the sell side (from 1 Apr 2026), exchange transaction ~0.00173%. MCX
    (non-agri): CTT 0.01% on the sell side, exchange transaction ~0.0021%.
    Both: SEBI 0.0001%, stamp duty 0.002% on buy, 18% GST on brokerage +
    exchange + SEBI fees."""
    brokerage = min(20.0, 0.0003 * buy_value) + min(20.0, 0.0003 * sell_value)
    if exchange == "MCX":
        tax, exch_rate = 0.0001 * sell_value, 0.000021
    else:
        tax, exch_rate = 0.0005 * sell_value, 0.0000173
    exch = exch_rate * (buy_value + sell_value)
    sebi = 0.000001 * (buy_value + sell_value)
    stamp = 0.00002 * buy_value
    gst = 0.18 * (brokerage + exch + sebi)
    return round(brokerage + tax + exch + sebi + stamp + gst, 2)
