"""RSI overbought / oversold fade on futures (asked 6 Dec 2026): **daily RSI picks the
extreme, a 1H reversal times the entry**. Shadow until its backtest shows an edge.

Agreed rules (stock futures and MCX minis, both sides, no trend filter):

1. **Daily extreme.** On completed daily bars (before today), RSI is at or below ``oversold``
   (long watch) or at or above ``overbought`` (short watch) on one of the last
   ``watch_sessions`` daily bars. Two variants run side by side, each its own setup:
   ``rsi14_fade`` (RSI 14 at 30/70) and ``rsi2_fade`` (RSI 2 at 10/90).
2. **1H trigger.** In the sessions after that day, the first 1H close above the highest high
   of the previous ``trigger_lookback`` 1H bars and above the variant's 1H ``trigger_ema`` (mirror for
   shorts). Only the first trigger counts; a later one for the same extreme is ignored.
3. **Levels.** Stop beyond the move's extreme (lowest 1H low from the signal day to the
   trigger) ± ``stop_buffer_atr`` 1H ATR, at least ``min_stop_atr`` 1H ATR, rejected when
   wider than ``max_stop_daily_atr`` daily ATR. Target = the daily ``target_ema`` (the mean the
   fade aims for), rejected when it is less than ``min_rr`` R away, capped at ``max_rr``. Then
   the book's own exit (breakeven / trail), and out after ``max_hold_trading_days`` sessions.

Pure: no database, no clock. ``candidates()`` returns rows shaped like ``setups.evaluate()``.
"""

from __future__ import annotations

from typing import Sequence

from backend.decision.config import get_config
from backend.signals.indicators import atr as atr_series
from backend.signals.indicators import ema, sma
from backend.signals.indicators import rsi as rsi_series
from backend.signals.setups import stage

VARIANT_DEFAULTS = {
    "rsi14_fade": {"rsi_period": 14, "oversold": 30.0, "overbought": 70.0, "target_ema": 20,
                   "trigger_ema": 20, "max_hold_trading_days": 5},
    # RSI 2 lives on a ~3-session horizon: a 1H 20 EMA (~3 sessions of bars) would trigger too late
    "rsi2_fade": {"rsi_period": 2, "oversold": 10.0, "overbought": 90.0, "target_ema": 5,
                  "trigger_ema": 9, "max_hold_trading_days": 3},
}
DEFAULTS = {
    "watch_sessions": 2, "trigger_lookback": 3, "atr_period": 14,
    "stop_buffer_atr": 0.25, "min_stop_atr": 1.0, "max_stop_daily_atr": 1.5,
    "min_rr": 1.0, "max_rr": 3.0, "min_daily_bars": 60,
    "trend_sma": None,     # 7 Dec 2026: e.g. 200 — fade only with the long trend (Connors): longs above, shorts below
}
SETUPS = tuple(VARIANT_DEFAULTS)


def params(block: dict | None) -> dict:
    """DEFAULTS + the enabled variants (each with its own RSI period, levels, mean and hold)."""
    block = block or {}
    p = {**DEFAULTS, **{k: v for k, v in block.items() if k in DEFAULTS}}
    chosen = block.get("variants") or list(VARIANT_DEFAULTS)
    variants = {}
    for item in chosen:
        name, over = (item, {}) if isinstance(item, str) else (item["setup"], item)
        if name not in VARIANT_DEFAULTS:
            raise ValueError(f"unknown RSI fade variant {name!r} (have: {', '.join(VARIANT_DEFAULTS)})")
        v = {**VARIANT_DEFAULTS[name], **{k: val for k, val in over.items() if k in VARIANT_DEFAULTS[name]}}
        if not v["oversold"] < 50 < v["overbought"]:
            raise ValueError(f"{name}: oversold must be below 50 and overbought above 50")
        variants[name] = v
    p["variants"] = variants
    return p


def config_for(instrument_extra: dict | None) -> dict | None:
    """``instruments.<stock_futures|mcx>.rsi_extreme`` when enabled, else None."""
    block = (instrument_extra or {}).get("rsi_extreme")
    return params(block) if block and block.get("enabled") else None


def _daily_signal(daily: Sequence[dict], v: dict, direction: str, watch: int) -> dict | None:
    """The latest daily bar of the last ``watch`` with RSI at the extreme for ``direction``."""
    values = rsi_series([b["close"] for b in daily], v["rsi_period"])
    for k in range(len(daily) - 1, max(-1, len(daily) - 1 - watch), -1):
        r = values[k]
        if r is None:
            continue
        if (direction == "long" and r <= v["oversold"]) or (direction == "short" and r >= v["overbought"]):
            return {"index": k, "day": daily[k]["ts"][:10], "rsi": round(r, 1)}
    return None


def _triggers(hourly: Sequence[dict], i: int, s: int, lookback: int, ema_vals: Sequence[float | None]) -> bool:
    if i < lookback or ema_vals[i] is None:
        return False
    prior = hourly[i - lookback:i]
    level = max(b["high"] for b in prior) if s > 0 else min(b["low"] for b in prior)
    c = hourly[i]["close"]
    return s * (c - level) > 0 and s * (c - ema_vals[i]) > 0


def _close_pos(bar: dict, s: int) -> float:
    rng = bar["high"] - bar["low"]
    if rng <= 0:
        return 0.5
    pos = (bar["close"] - bar["low"]) / rng
    return pos if s > 0 else 1 - pos


def build(hourly: Sequence[dict], daily: Sequence[dict], setup: str, direction: str, p: dict,
          regime: str | None = None) -> dict:
    """One variant × direction at the last 1H bar → a row like ``setups.evaluate()``."""
    v = p["variants"][setup]
    s = 1 if direction == "long" else -1
    row = {"setup": setup, "direction": direction, "valid": False, "trackable": False, "regime": regime,
           "stages": [], "rule_version": get_config().rule_version,
           "max_hold_trading_days": v["max_hold_trading_days"]}

    def fail(step: str, why: str) -> dict:
        row["reject_reason"] = why
        row["stages"].append(stage(step, "fail", why))
        return row

    if not hourly:
        return fail("setup", "no 1H bars")
    today = hourly[-1]["ts"][:10]
    daily = [b for b in daily if b["ts"][:10] < today]          # completed sessions only (point in time)
    if len(daily) < p["min_daily_bars"]:
        return fail("setup", f"only {len(daily)} daily bars (need {p['min_daily_bars']})")
    sig = _daily_signal(daily, v, direction, p["watch_sessions"])
    if not sig:
        side = f"≤ {v['oversold']:g}" if s > 0 else f"≥ {v['overbought']:g}"
        row["quiet"] = True     # no extreme: the normal case, left out of the scan's reject list
        return fail("setup", f"daily RSI {v['rsi_period']} not {side} in the last {p['watch_sessions']} sessions")
    n = p.get("trend_sma")
    if n:
        avg = sma([b["close"] for b in daily], int(n))[-1]
        if avg is None:
            return fail("regime", f"{n}-day average not ready")
        if s * (daily[-1]["close"] - avg) <= 0:
            return fail("regime", f"{direction} fade {'below' if s > 0 else 'above'} the {n}-day average "
                                  f"(trend filter: buy dips only above it, sell rallies only below)")
        row["stages"].append(stage("regime", "pass", f"close {'above' if s > 0 else 'below'} the {n}-day average"))
    else:
        row["stages"].append(stage("regime", "not_applicable", "fade both sides, no trend filter"))
    row["stages"].append(stage("setup", "pass", f"daily RSI {v['rsi_period']} = {sig['rsi']} on {sig['day']}",
                               rsi=sig["rsi"], signal_day=sig["day"]))

    ema_1h = ema([b["close"] for b in hourly], v["trigger_ema"])
    first_watch = next((i for i, b in enumerate(hourly) if b["ts"][:10] > sig["day"]), None)
    last = len(hourly) - 1
    if first_watch is None:
        return fail("trigger", "no 1H bar after the signal day yet")
    fired = next((i for i in range(first_watch, last + 1)
                  if _triggers(hourly, i, s, p["trigger_lookback"], ema_1h)), None)
    if fired is None:
        return fail("trigger", f"waiting for a 1H close beyond the last {p['trigger_lookback']} bars and the "
                               f"{v['trigger_ema']} EMA")
    if fired != last:
        return fail("trigger", f"already triggered at {hourly[fired]['ts'][:16]}")

    atr_1h = (atr_series(hourly, p["atr_period"]) or [None])[-1]
    atr_d = (atr_series(daily, p["atr_period"]) or [None])[-1]
    if not atr_1h or not atr_d:
        return fail("construction", "ATR not ready")
    move = [b for b in hourly if b["ts"][:10] >= sig["day"]]
    extreme = min(b["low"] for b in move) if s > 0 else max(b["high"] for b in move)
    entry = hourly[-1]["close"]
    stop = extreme - s * p["stop_buffer_atr"] * atr_1h
    if s * (entry - stop) < p["min_stop_atr"] * atr_1h:
        stop = entry - s * p["min_stop_atr"] * atr_1h
    risk = s * (entry - stop)
    if risk > p["max_stop_daily_atr"] * atr_d + 1e-9:
        return fail("construction", f"stop too wide ({risk / atr_d:.1f} daily ATR > {p['max_stop_daily_atr']:g})")
    mean = ema([b["close"] for b in daily], v["target_ema"])[-1]
    if mean is None:
        return fail("construction", "daily mean not ready")
    room = s * (mean - entry) / risk
    if room < p["min_rr"]:
        return fail("construction", f"daily {v['target_ema']} EMA only {room:.1f}R away (minimum {p['min_rr']:g}R)")
    rr = min(room, p["max_rr"])
    target = entry + s * rr * risk
    row["stages"].append(stage("construction", "pass", entry=round(entry, 2), stop=round(stop, 2),
                               target=round(target, 2), rr=round(rr, 2)))

    # Score (ranking only; the book is shadow): how deep the extreme was, room to the mean, trigger bar.
    edge = v["oversold"] if s > 0 else 100 - v["overbought"]
    depth = (v["oversold"] - sig["rsi"]) if s > 0 else (sig["rsi"] - v["overbought"])
    factors = {"rsi_depth": round(40 * min(1.0, 0.5 + depth / max(edge, 1e-9)), 1),
               "room_to_mean": round(30 * min(rr, p["max_rr"]) / p["max_rr"], 1),
               "trigger_close": round(30 * _close_pos(hourly[-1], s), 1)}
    score = round(sum(factors.values()))
    min_shortlist = get_config().global_.scoring.min_shortlist_score
    row["stages"].append(stage("scoring", "pass" if score >= min_shortlist else "below_threshold", score=score))
    row.update({
        "valid": True, "trackable": True, "reject_reason": None, "entry": round(entry, 2),
        "stop": round(stop, 2), "target": round(target, 2), "risk_per_unit": round(risk, 2), "rr": round(rr, 2),
        "atr": round(atr_1h, 4), "stop_atr": round(risk / atr_1h, 2), "score": score, "factors": factors,
        "signal_close": round(entry, 2), "next_level": round(mean, 2), "vol_ratio": None, "htf_trend": None,
        "risk_mult": 1.0, "soft_checks": {},
        "pattern": {"kind": "rsi_fade", "rsi_period": v["rsi_period"], "rsi": sig["rsi"],
                    "signal_day": sig["day"], "extreme": round(extreme, 2), "mean": round(mean, 2),
                    "daily_atr": round(atr_d, 4)},
    })
    return row


def candidates(hourly: Sequence[dict], daily: Sequence[dict], p: dict, *, directions=("long", "short"),
               regime: str | None = None) -> list[dict]:
    """Every enabled variant × direction at the last 1H bar (hourly futures / MCX scan, MCX replay).
    Rows for "no daily extreme" (most instruments on most days) are left out."""
    rows = [build(hourly, daily, setup, d, p, regime) for setup in p["variants"] for d in directions]
    return [r for r in rows if not r.get("quiet")]
