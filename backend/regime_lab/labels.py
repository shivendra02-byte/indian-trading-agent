"""Regime labels of one moment, from bars that had already closed then. Pure functions.

``snapshot()`` reuses the live classifiers (``signals.regime``, ``signals.volatility``,
``options.spread_v2``), so the report can't drift away from what the app does.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta
from typing import Sequence

from backend.signals import volatility
from backend.signals.indicators import adx, atr, ema, realized_vol
from backend.signals.regime import _family, current_regime, direction, label_series, regime_cfg
from tradingagents.utils.market_calendar import MCX, session_windows

NEVER = 1e9                                        # a High Vol ratio no market reaches
HYSTERESIS = {"confirm_days": 2, "adx_trend_exit": 22.0}      # config/experiments/regime_hysteresis.yaml
MIN_SLOPE = {"ema_slope_min_atr": 0.1}                        # config/experiments/regime_min_slope.yaml
NEW_BARS = 2                                       # a label held this many bars or fewer is "new"
RANGE_BARS = 20


def bar_close(ts: str, minutes: int, exchange: str) -> datetime:
    """When a bar that starts at ``ts`` is complete (capped at the session close)."""
    start = datetime.fromisoformat(ts)
    windows = session_windows(exchange, start.date())
    if start.time() == time(0, 0) or minutes >= 1440:
        return datetime.combine(start.date(), windows[-1][1] if windows else time(23, 59, 59))
    end = start + timedelta(minutes=minutes)
    for open_t, close_t in windows:
        if open_t <= start.time() < close_t:
            return min(end, datetime.combine(start.date(), close_t))
    return end


def closed(bars: Sequence[dict], minutes: int, exchange: str, at: datetime) -> list[dict]:
    """Only the bars complete at ``at``. Bars are in time order, so only the tail needs checking."""
    out = list(bars)
    while out and bar_close(out[-1]["ts"], minutes, exchange) > at:
        out.pop()
    return out


def closed_4h(hourly: Sequence[dict], at: datetime) -> list[dict]:
    from backend.signals.mcx_engine import completed
    return completed(closed(hourly, 60, MCX, at), 4)


def era_regime(bars: Sequence[dict], era: dict, four_hour: bool = False, high_vol_trend: bool = False) -> dict:
    """The label under a past era's own settings."""
    over = {"adx_moderate_min": None, **era["regime"], **((era.get("regime_4h") or {}) if four_hour else {})}
    return current_regime(bars, high_vol_trend=high_vol_trend, cfg=regime_cfg(over), unit="4H" if four_hour else "daily")


def _r(v, n=3):
    return None if v is None else round(v, n)


def snapshot(bars: Sequence[dict], four_hour: bool = False, high_vol_trend: bool = False, over_4h: dict | None = None) -> dict | None:
    """Every label and raw number of the last bar under today's rules, or None without bars."""
    bars = list(bars)
    if not bars:
        return None
    base = dict(over_4h or {}) if four_hour else {}
    unit = "4H" if four_hour else "daily"
    window = bars if four_hour else bars[-300:]                # what the live scans read

    def regime(**extra) -> str:
        return current_regime(window, high_vol_trend=high_vol_trend,
                              cfg=regime_cfg({**base, **extra} or None), unit=unit)["regime"]

    cfg = regime_cfg(base or None)
    now = regime()
    trend = regime(high_vol_ratio=NEVER)
    labels = label_series(window, cfg=cfg)
    fam = [_family(l) for l in labels if l is not None]
    held = 0
    for f in reversed(fam):
        if f != fam[-1]:
            break
        held += 1
    before = fam[-held - 1] if fam and len(fam) > held else None
    closes = [b["close"] for b in window]
    e20, e50 = ema(closes, 20)[-1], ema(closes, 50)
    a = atr(window, 14)[-1]
    k = cfg.ema_slope_bars
    rv = realized_vol(closes, 20)
    base_rv = [v for v in rv[-120:] if v is not None]
    vol = volatility.current(bars)
    last = window[-RANGE_BARS:]
    status = None
    if fam:
        status = "unstable" if now == "UNSTABLE" else "new" if held <= NEW_BARS else "stable"
    return {
        "bar": bars[-1]["ts"], "regime": now, "trend": trend, "vol_state": vol["state"] if vol else None,
        "hysteresis": None if four_hour else regime(**HYSTERESIS), "min_slope": regime(**MIN_SLOPE),
        "status": status, "bars_held": held or None, "previous": before,
        "adx": _r(adx(window, 14)[-1], 1),
        "ema_gap_atr": _r((e20 - e50[-1]) / a) if a and e20 is not None and e50[-1] is not None else None,
        "ema50_slope_atr": _r((e50[-1] - e50[-1 - k]) / a) if a and len(e50) > k and e50[-1] is not None and e50[-1 - k] is not None else None,
        "range_ratio": _r((max(b["high"] for b in last) - min(b["low"] for b in last)) / a) if a and len(last) == RANGE_BARS else None,
        "vol_ratio": _r(rv[-1] / (sum(base_rv) / len(base_rv))) if base_rv and rv[-1] else None,
    }


def label_2h(hourly: Sequence[dict], at: datetime) -> str | None:
    """The 2H label of the shadow spread book from an index's 1H bars."""
    from backend.options import spread_v2
    cfg = spread_v2.settings()
    h2 = spread_v2.completed(spread_v2.resample_2h(spread_v2.completed(hourly, "1h", at)), "2h", at)
    if len(h2) < cfg["regime"]["ema_slow"] + cfg["regime"]["slope_bars"] + 1:
        return None
    return spread_v2.regime_now(h2, cfg, "2h")


def legacy(closes: Sequence[float]) -> str | None:
    """The older 50/200-day NIFTY classifier (``backend/market_regime.py``) on stored daily closes. It reads
    Yahoo prices live, so its dashboard label can differ slightly."""
    import numpy as np
    from backend.market_regime import HIGH_VOL_MULTIPLIER, _annualized_vol
    if len(closes) < 200:
        return None
    c = np.asarray(closes, dtype=float)
    s50, s200 = float(np.mean(c[-50:])), float(np.mean(c[-200:]))
    now = _annualized_vol(c, window=20)
    past = [_annualized_vol(c[:-i], window=20) for i in range(120, 20, -5) if i + 20 < len(c)]
    past = [v for v in past if v > 0]
    base = float(np.mean(past)) if past else now
    if base > 0 and now > base * HIGH_VOL_MULTIPLIER:
        return "HIGH_VOL"
    return "BULL" if c[-1] > s50 > s200 else "BEAR" if c[-1] < s50 < s200 else "SIDEWAYS"


def side(label: str | None) -> str | None:
    """Any detector's label as up / down / range / none, so different detectors can be compared."""
    if label is None:
        return None
    if direction(label):
        return direction(label)
    return {"TREND_UP": "up", "TREND_DOWN": "down", "BULL": "up", "BEAR": "down", "SIDEWAYS": "range", "RANGE": "range"}.get(label, "none")
