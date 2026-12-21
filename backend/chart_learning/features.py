"""What a chart showed at one bar: computed from that bar and the ones before it, never later ones.

``compute(bars, htf, daily)`` returns per-bar raw values once for a whole series; ``at(raw, i, direction)``
turns them into features read in the trade's direction (for a short, "above the 20 EMA" means below it),
so longs and shorts are learned the same way.
"""
from __future__ import annotations

import bisect
from typing import Sequence

from backend.signals.indicators import atr as atr_series, ema, rsi as rsi_series

WARMUP = 60
LOOKBACK = 20

# key → plain words (the rule is shown in these words)
LABELS = {
    "ema20_dist": "distance from the 20 EMA, in ATR (+ = on the trade's side)",
    "ema50_dist": "distance from the 50 EMA, in ATR",
    "ema20_slope": "20 EMA slope over 5 bars, in ATR (+ = in the trade's direction)",
    "rsi": "RSI(14) read in the trade's direction (a short's 30 shows as 70)",
    "range_pos": "where the close sits in the last 20 bars' range (1 = at the trade's end)",
    "breakout_dist": "close beyond the last 20 bars' high/low, in ATR (+ = broke out)",
    "move_5": "move over the last 5 bars, in ATR (+ = with the trade)",
    "move_20": "move over the last 20 bars, in ATR",
    "close_pos": "where the bar closed in its own range (1 = at the trade's end)",
    "body": "the bar's body, in ATR (+ = a candle in the trade's direction)",
    "vol_ratio": "volume vs the same hour's (day's) average",
    "atr_pct": "ATR as % of price (how volatile)",
    "htf_trend": "higher-timeframe trend (+1 with the trade, 0 mixed, −1 against)",
    "daily_trend": "daily trend (+1 with the trade, 0 mixed, −1 against)",
}
KEYS = tuple(LABELS)


def _trend_signs(bars: Sequence[dict]) -> list[int | None]:
    closes = [b["close"] for b in bars]
    e20, e50 = ema(closes, 20), ema(closes, 50)
    out: list[int | None] = []
    for c, a, b in zip(closes, e20, e50):
        if a is None or b is None:
            out.append(None)
        elif c > b and a > b:
            out.append(1)
        elif c < b and a < b:
            out.append(-1)
        else:
            out.append(0)
    return out


def _volume_ratios(bars: Sequence[dict], intraday: bool, lookback: int = LOOKBACK) -> list[float | None]:
    """Same time-of-day slot for intraday bars (the opening hour is always busy), else the previous bars."""
    out: list[float | None] = []
    slots: dict[str, list[float]] = {}
    for i, b in enumerate(bars):
        vol = float(b.get("volume") or 0)
        if intraday:
            slot = b["ts"][11:16]
            ref = slots.setdefault(slot, [])
            use = ref[-lookback:] if len(ref) >= 5 else [float(x.get("volume") or 0) for x in bars[max(0, i - lookback):i]]
            ref.append(vol)
        else:
            use = [float(x.get("volume") or 0) for x in bars[max(0, i - lookback):i]]
        avg = sum(use) / len(use) if use else 0.0
        out.append(vol / avg if avg > 0 and vol > 0 else None)
    return out


def _aligned(bars: Sequence[dict], other: Sequence[dict] | None, signs: list[int | None] | None,
             daily: bool) -> list[int | None]:
    """For each bar, the trend sign of the last ``other`` bar completed before it: for a daily series
    the day before; otherwise the bar before the one that contains it (never one still forming)."""
    if not other or signs is None:
        return [None] * len(bars)
    if daily:
        days = [b["ts"][:10] for b in other]
        out = []
        for b in bars:
            j = bisect.bisect_left(days, b["ts"][:10]) - 1
            out.append(signs[j] if j >= 0 else None)
        return out
    ts = [b["ts"] for b in other]
    out = []
    for b in bars:
        j = bisect.bisect_right(ts, b["ts"]) - 2
        out.append(signs[j] if j >= 0 else None)
    return out


def compute(bars: Sequence[dict], htf: Sequence[dict] | None, daily: Sequence[dict] | None,
            htf_is_daily: bool = False) -> dict:
    """Raw per-bar arrays for one series. ``htf_is_daily``: the higher timeframe is the daily series
    (4H charts), read as the day before; 4H and weekly ones are read as the bar before the one forming."""
    closes = [b["close"] for b in bars]
    intraday = any(a["ts"][:10] == b["ts"][:10] for a, b in zip(bars[:20], bars[1:21]))
    hi = [None] * len(bars)
    lo = [None] * len(bars)
    for i in range(LOOKBACK, len(bars)):
        window = bars[i - LOOKBACK:i]
        hi[i] = max(b["high"] for b in window)
        lo[i] = min(b["low"] for b in window)
    return {
        "bars": list(bars), "e20": ema(closes, 20), "e50": ema(closes, 50), "atr": atr_series(bars, 14),
        "rsi": rsi_series(closes, 14), "hi20": hi, "lo20": lo, "vol": _volume_ratios(bars, intraday),
        "htf": _aligned(bars, htf, _trend_signs(htf) if htf else None, htf_is_daily),
        "daily": _aligned(bars, daily, _trend_signs(daily) if daily else None, True) if daily else [None] * len(bars),
        "intraday": intraday,
    }


def at(raw: dict, i: int, direction: str) -> dict | None:
    """Features of bar ``i`` read in ``direction``; None during the warm-up or with missing data."""
    if i < WARMUP or i >= len(raw["bars"]):
        return None
    b = raw["bars"][i]
    a, e20, e50, r = raw["atr"][i], raw["e20"][i], raw["e50"][i], raw["rsi"][i]
    hi, lo, e20_5 = raw["hi20"][i], raw["lo20"][i], raw["e20"][i - 5]
    if None in (a, e20, e50, r, hi, lo, e20_5) or not a or a <= 0 or hi <= lo:
        return None
    d = 1 if direction == "long" else -1
    c = b["close"]
    c5, c20 = raw["bars"][i - 5]["close"], raw["bars"][i - LOOKBACK]["close"]
    span = b["high"] - b["low"]
    pos = (c - lo) / (hi - lo)
    close_pos = (c - b["low"]) / span if span > 0 else 0.5
    out = {
        "ema20_dist": d * (c - e20) / a,
        "ema50_dist": d * (c - e50) / a,
        "ema20_slope": d * (e20 - e20_5) / a,
        "rsi": r if d > 0 else 100 - r,
        "range_pos": pos if d > 0 else 1 - pos,
        "breakout_dist": (c - hi) / a if d > 0 else (lo - c) / a,
        "move_5": d * (c - c5) / a,
        "move_20": d * (c - c20) / a,
        "close_pos": close_pos if d > 0 else 1 - close_pos,
        "body": d * (c - b["open"]) / a,
        "vol_ratio": raw["vol"][i],
        "atr_pct": 100 * a / c if c else None,
        "htf_trend": None if raw["htf"][i] is None else d * raw["htf"][i],
        "daily_trend": None if raw["daily"][i] is None else d * raw["daily"][i],
    }
    return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in out.items()}
