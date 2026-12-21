"""NIFTY option buying v2: 5-minute VWAP / EMA20 pullback continuation (asked 21 Dec 2026) — shadow.

Pure rules, shared by the live scan (``nifty_options.run_scan``), the backtest
(``backtest/option_pullback.py``) and the tests. Signals are read on the NIFTY
index's 5-minute bars; the VWAP and the volume come from the NIFTY **futures**
5-minute bars of the same session (the index has no volume). Settings:
``instruments.nifty_options.pullback``.

Books (one journal setup each, one position at a time per book):

====  ==============================  ======  ==============
book  pullback to                      volume  15m regime
====  ==============================  ======  ==============
A     session VWAP                     off     EMA20/50
B     5-minute EMA20                   off     EMA20/50
C     session VWAP                     on      off (VWAP side)
D     session VWAP                     on      EMA20/50
====  ==============================  ======  ==============

Each book also runs with a time stop (``opt_pb_<x>_ts``) when ``time_stop_books`` is on.

Long (buy the call); shorts are the mirror image:

1. regime (A, B, D): completed 15-minute bars, EMA20 > EMA50, EMA20 rising over
   ``ema_rising_bars`` bars, and not choppy — the 5-minute close crossed VWAP fewer than
   ``chop_crosses`` times in the last ``chop_window`` bars and |EMA20 − EMA50| ≥
   ``min_ema_gap_atr`` × 15-minute ATR14;
2. the signal close is above VWAP (every book);
3. pullback: within the ``pullback_bars`` bars before the signal bar a low came within
   ``touch_atr`` × ATR14(5m) of the anchor (VWAP, or EMA20 for B);
4. structure held: no close in the pullback window below the last higher low — the
   latest confirmed pivot low (``pivot_left`` / ``pivot_right``) above the one before it,
   confirmed before the window starts;
5. trigger: a bullish bar closing above the previous bar's high;
6. volume (C, D): the futures bar's volume ≥ ``vol_mult`` × the median volume of the same
   5-minute slot over the last ``vol_days`` sessions (at least ``vol_min_days``).

Stop beyond the pullback's extreme ± ``stop_buffer_atr`` ATR (``min_stop_atr``–``max_stop_atr``
ATR); index target ``target_r`` R. The option result (premium R, the real measure) comes
from ``options/option_buy.py``.

VWAP vs the index: the futures trade at a basis to the index, so the futures VWAP is moved
into index points with the bar's own basis (``vwap − (futures close − index close)``). When a
bar has no futures bar, the time-weighted session average of the index is used and the
record says ``vwap_source: twap`` (books C and D need the futures volume, so they give no
signal then).
"""

from __future__ import annotations

from datetime import datetime, time, timedelta
from statistics import median
from typing import Sequence

from backend.signals.indicators import atr as atr_series
from backend.signals.indicators import ema
from backend.signals.setups import stage

BAR = timedelta(minutes=5)

VARIANTS = {
    "a": {"anchor": "vwap", "volume": False, "regime": True},
    "b": {"anchor": "ema", "volume": False, "regime": True},
    "c": {"anchor": "vwap", "volume": True, "regime": False},
    "d": {"anchor": "vwap", "volume": True, "regime": True},
}

DEFAULTS = {
    "enabled": True,
    "variants": ["a", "b", "c", "d"],
    "time_stop_books": True,          # every book also runs with the time stop (setup name + "_ts")
    "first_signal": "09:30", "last_signal": "14:15",   # signal bar end
    "ema_fast_15m": 20, "ema_slow_15m": 50, "ema_rising_bars": 3,
    "chop_crosses": 4, "chop_window": 12, "min_ema_gap_atr": 0.15,
    "pivot_left": 2, "pivot_right": 2,
    "pullback_bars": 6, "touch_atr": 0.25, "ema_5m": 20,
    "vol_mult": 1.2, "vol_days": 20, "vol_min_days": 10,
    "stop_buffer_atr": 0.1, "min_stop_atr": 0.4, "max_stop_atr": 1.5, "target_r": 2.0,
    # option and exits (options/option_buy.py)
    "min_days_to_expiry": 2, "strike_offset": 0,   # 0 = ATM, 1 = one strike in the money
    "max_premium_loss_pct": 35.0, "risk_pct": 0.5,
    "partial_at_r": 1.0, "partial_fraction": 0.5, "partial_min_lots": 2,
    "breakeven_at_r": 1.0, "trail_atr": 1.5, "final_target_r": 2.0, "keep_trailing": False,
    "ema_exit": True, "time_stop_bars": 6, "time_stop_min_r": 0.5, "exit_time": "15:15",
    "max_trades_day": 2, "max_losses_in_row": 2, "daily_stop_r": 2.0,
    "slippage_points": None,          # None: the research cost model's NIFTY slippage
}


def books(cfg: dict) -> list[str]:
    """Journal setup names of the configured books, e.g. opt_pb_a, opt_pb_a_ts."""
    out = []
    for v in cfg["variants"]:
        out.append(f"opt_pb_{v}")
        if cfg.get("time_stop_books"):
            out.append(f"opt_pb_{v}_ts")
    return out


def book_spec(setup: str) -> tuple[str, bool]:
    """'opt_pb_c_ts' → ('c', True)."""
    parts = setup.split("_")
    return parts[2], setup.endswith("_ts")


def hm(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


def bar_end(bar: dict) -> datetime:
    return datetime.fromisoformat(bar["ts"]) + BAR


# --- building blocks (pure) ----------------------------------------------------------------

def pivots(bars: Sequence[dict], left: int, right: int, confirmed_by: int) -> tuple[list, list]:
    """Pivot lows and highs ``[(i, price)]`` whose right-hand bars have all closed by bar
    ``confirmed_by`` (so no later data is used). A pivot low's low is below the lows of the
    ``left`` bars before it and the ``right`` bars after it (strictly); highs mirrored."""
    lows, highs = [], []
    for i in range(left, min(len(bars), confirmed_by + 1 - right)):
        lo, hi = bars[i]["low"], bars[i]["high"]
        around = list(bars[i - left:i]) + list(bars[i + 1:i + 1 + right])
        if all(lo < b["low"] for b in around):
            lows.append((i, lo))
        if all(hi > b["high"] for b in around):
            highs.append((i, hi))
    return lows, highs


def structure_level(bars: Sequence[dict], s: int, left: int, right: int, confirmed_by: int) -> float | None:
    """The last higher low (long) / lower high (short) confirmed by ``confirmed_by``, or None."""
    lows, highs = pivots(bars, left, right, confirmed_by)
    pts = lows if s > 0 else highs
    if len(pts) < 2:
        return None
    (_, prev), (_, last) = pts[-2], pts[-1]
    if s > 0 and last > prev:
        return last
    if s < 0 and last < prev:
        return last
    return None


def session_vwap(idx_day: Sequence[dict], fut_by_ts: dict[str, dict]) -> tuple[list[float], str]:
    """VWAP after each index bar of the session, in index points, and its source.
    ``futures`` when every bar so far has a futures bar with volume, else the index TWAP."""
    out, pv, vol, tw = [], 0.0, 0.0, 0.0
    source = "futures"
    for n, b in enumerate(idx_day, 1):
        tw += (b["high"] + b["low"] + b["close"]) / 3
        f = fut_by_ts.get(b["ts"])
        if f is not None and (f.get("volume") or 0) > 0 and source == "futures":
            pv += (f["high"] + f["low"] + f["close"]) / 3 * f["volume"]
            vol += f["volume"]
            basis = f["close"] - b["close"]
            out.append(pv / vol - basis)
        else:
            source = "twap"
            out.append(tw / n)
    if source == "twap":   # one missing bar → the whole session on the index average
        out, tw = [], 0.0
        for n, b in enumerate(idx_day, 1):
            tw += (b["high"] + b["low"] + b["close"]) / 3
            out.append(tw / n)
    return out, source


def slot_volume_ratio(fut_history: dict[str, dict[str, float]], day: str, slot: str, volume: float,
                      days: int, min_days: int) -> tuple[float | None, int]:
    """Volume ÷ the median volume of the same 5-minute slot over the last ``days`` sessions
    before ``day``. ``fut_history`` = {day: {"HH:MM": volume}}. (None, n) without enough days."""
    prior = sorted(d for d in fut_history if d < day)[-days:]
    vols = [fut_history[d][slot] for d in prior if fut_history[d].get(slot)]
    if len(vols) < min_days:
        return None, len(vols)
    base = median(vols)
    return (round(volume / base, 2) if base > 0 else None), len(vols)


def bars_15m(bars: Sequence[dict], until: datetime) -> list[dict]:
    """Completed 15-minute bars (09:15-anchored) ending by ``until`` — the old book's resampler."""
    from backend.signals.nifty_options import bars_15m as _b15
    return _b15(bars, until)


def regime_15m(b15: Sequence[dict], cfg: dict) -> tuple[int, str]:
    """+1 / −1 from completed 15-minute bars, or (0, why)."""
    if len(b15) < cfg["ema_slow_15m"] + cfg["ema_rising_bars"] + 1:
        return 0, "15-minute EMAs not ready"
    closes = [b["close"] for b in b15]
    fast, slow = ema(closes, cfg["ema_fast_15m"]), ema(closes, cfg["ema_slow_15m"])
    k = cfg["ema_rising_bars"]
    if fast[-1] is None or slow[-1] is None or fast[-1 - k] is None:
        return 0, "15-minute EMAs not ready"
    a = atr_series(list(b15), 14)[-1]
    if a and abs(fast[-1] - slow[-1]) < cfg["min_ema_gap_atr"] * a:
        return 0, "15-minute EMAs flat (choppy)"
    if fast[-1] > slow[-1] and fast[-1] > fast[-1 - k]:
        return 1, ""
    if fast[-1] < slow[-1] and fast[-1] < fast[-1 - k]:
        return -1, ""
    return 0, "15-minute EMA20 not trending with EMA50"


def vwap_crosses(closes: Sequence[float], vwaps: Sequence[float]) -> int:
    sides = [1 if c > v else -1 if c < v else 0 for c, v in zip(closes, vwaps)]
    sides = [x for x in sides if x]
    return sum(1 for a, b in zip(sides, sides[1:]) if a != b)


# --- the setup -------------------------------------------------------------------------------

def check(bars: Sequence[dict], day_start: int, vwap: Sequence[float], variant: str, cfg: dict,
          vol_ratio: float | None, vol_days: int, atr_values: Sequence | None = None,
          ema5: Sequence | None = None, regime: tuple[int, str] | None = None) -> dict:
    """One book on the last bar of ``bars`` (5-minute index bars with warm-up history;
    ``day_start`` = index of today's first bar; ``vwap`` = today's VWAP per bar). Returns a
    candidate row like ``nifty_options.candidates()`` (``valid`` / ``reject_reason``)."""
    spec = VARIANTS[variant]
    i = len(bars) - 1
    last = bars[i]
    j = i - day_start                     # position of the signal bar inside today's bars
    a = (atr_values[i] if atr_values is not None else atr_series(list(bars), 14)[-1])
    base = {"signal_ts": last["ts"], "signal_end": bar_end(last).isoformat(timespec="minutes"),
            "variant": variant}
    if not a:
        return {**base, "valid": False, "trackable": False, "reject_reason": "no ATR"}
    w = cfg["pullback_bars"]
    if j < w + 1:
        return {**base, "valid": False, "trackable": False, "reject_reason": "not enough bars today"}
    closes = [b["close"] for b in bars]
    e5 = ema5 if ema5 is not None else ema(closes, cfg["ema_5m"])
    rows = []
    for s in (1, -1):
        why = None
        if spec["regime"]:
            r, rwhy = regime if regime is not None else regime_15m(bars_15m(bars, bar_end(last)), cfg)
            if r != s:
                why = rwhy or "15-minute regime against"
            else:
                n = cfg["chop_window"]
                lo = max(0, j - n + 1)
                if vwap_crosses(closes[day_start + lo:i + 1], vwap[lo:j + 1]) >= cfg["chop_crosses"]:
                    why = "choppy: price keeps crossing VWAP"
        if why is None and s * (last["close"] - vwap[j]) <= 0:
            why = "close on the wrong side of VWAP"
        w0 = i - w                            # pullback window: the w bars before the signal bar
        if why is None:
            touched = False
            for k in range(w0, i):
                anchor = vwap[k - day_start] if spec["anchor"] == "vwap" else e5[k]
                if anchor is None:
                    continue
                if s > 0 and bars[k]["low"] <= anchor + cfg["touch_atr"] * a:
                    touched = True
                if s < 0 and bars[k]["high"] >= anchor - cfg["touch_atr"] * a:
                    touched = True
            if not touched:
                why = f"no pullback to {'VWAP' if spec['anchor'] == 'vwap' else 'EMA20'}"
        if why is None:
            level = structure_level(bars, s, cfg["pivot_left"], cfg["pivot_right"], w0 - 1)
            if level is None:
                why = "no higher low" if s > 0 else "no lower high"
            elif any(s * (bars[k]["close"] - level) < 0 for k in range(w0, i + 1)):
                why = "pullback closed through the last " + ("higher low" if s > 0 else "lower high")
        if why is None:
            prev = bars[i - 1]
            if not (s * (last["close"] - last["open"]) > 0 and s * (last["close"] - (prev["high"] if s > 0 else prev["low"])) > 0):
                why = "no close beyond the previous bar's " + ("high" if s > 0 else "low")
        if why is None and spec["volume"]:
            if vol_ratio is None:
                why = f"futures volume baseline: {vol_days} days" if vol_days else "no futures volume"
            elif vol_ratio < cfg["vol_mult"]:
                why = f"futures volume {vol_ratio:g}x the same slot (need {cfg['vol_mult']:g}x)"
        rows.append((s, why))
    hits = [s for s, why in rows if why is None]
    if not hits:
        return {**base, "valid": False, "trackable": False,
                "reject_reason": "; ".join(f"{'long' if s > 0 else 'short'}: {why}" for s, why in rows)}
    s = hits[0]
    w0 = i - w
    extreme = min(b["low"] for b in bars[w0:i + 1]) if s > 0 else max(b["high"] for b in bars[w0:i + 1])
    entry = last["close"]
    stop = extreme - s * cfg["stop_buffer_atr"] * a
    risk = abs(entry - stop)
    if risk > cfg["max_stop_atr"] * a:
        return {**base, "direction": "long" if s > 0 else "short", "valid": False, "trackable": False,
                "reject_reason": f"stop {risk / a:.1f} ATR away (max {cfg['max_stop_atr']:g})"}
    if risk < cfg["min_stop_atr"] * a:
        risk = cfg["min_stop_atr"] * a
        stop = entry - s * risk
    target = entry + s * cfg["target_r"] * risk
    direction = "long" if s > 0 else "short"
    return {**base, "direction": direction, "valid": True, "trackable": True, "reject_reason": None,
            "entry": round(entry, 2), "stop": round(stop, 2), "target": round(target, 2),
            "risk_per_unit": round(risk, 2), "rr": cfg["target_r"], "atr": round(a, 4),
            "score": 60.0, "factors": {"variant": variant}, "vol_ratio": vol_ratio,
            "stages": [stage("setup", "pass", setup=f"pullback {variant}"),
                       stage("construction", "pass", entry=round(entry, 2), stop=round(stop, 2),
                             target=round(target, 2))]}


def candidates(bars: Sequence[dict], fut_by_ts: dict[str, dict], fut_history: dict[str, dict[str, float]],
               cfg: dict, atr_values: Sequence | None = None, ema5: Sequence | None = None) -> list[dict]:
    """Every configured book on the last bar of ``bars``. ``fut_by_ts``: today's futures
    5-minute bars by start time; ``fut_history``: {day: {slot: volume}} of earlier sessions."""
    last = bars[-1]
    day = last["ts"][:10]
    day_start = next(k for k in range(len(bars)) if bars[k]["ts"][:10] == day)
    vwap, source = session_vwap(bars[day_start:], fut_by_ts)
    f = fut_by_ts.get(last["ts"])
    vol_ratio, vol_days = (None, 0)
    if f is not None and source == "futures":
        vol_ratio, vol_days = slot_volume_ratio(fut_history, day, last["ts"][11:16], f.get("volume") or 0,
                                                cfg["vol_days"], cfg["vol_min_days"])
    regime = regime_15m(bars_15m(bars, bar_end(last)), cfg)
    if atr_values is None:
        atr_values = atr_series(list(bars), 14)
    if ema5 is None:
        ema5 = ema([b["close"] for b in bars], cfg["ema_5m"])
    out = []
    for setup in books(cfg):
        variant, timed = book_spec(setup)
        if VARIANTS[variant]["volume"] and source != "futures":
            out.append({"setup": setup, "signal_ts": last["ts"], "valid": False, "trackable": False,
                        "reject_reason": "no futures bars today (volume and VWAP need them)"})
            continue
        row = check(bars, day_start, vwap, variant, cfg, vol_ratio, vol_days, atr_values, ema5, regime)
        row.update(setup=setup, time_stop=timed, vwap_source=source)
        out.append(row)
    return out
