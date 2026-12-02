"""MCX regime and daily-context rules shared by the live hourly scan and the replay (1 Dec 2026).

Holding MCX trades for a few hours to 3 days, the daily regime (EMA20/50 + ADX on daily bars)
is too slow to set the direction: on 1 Dec 2026 crude rose 4 % while its daily regime still
read STRONG_DOWN. ``instruments.mcx`` can now choose:

* ``regime_timeframe: day`` (live) — the commodity's own daily regime, as before.
* ``regime_timeframe: 4h`` — the same classifier (``signals.regime``) on **completed** 4H bars
  of the stitched 1H series, with its own thresholds in ``regime_4h`` (bar counts are 4H bars,
  ``confirm_days`` = 4H bars a new label must hold). The permission matrix, range trades in
  SIDEWAYS and the HIGH_VOL rules then work unchanged.

``daily_context`` (only used with the 4H regime) keeps the daily chart as background instead of
a gate: a trade against a STRONG daily trend with daily ADX ≥ ``strong_adx`` is not taken
(still journaled as a soft reject, so it is shadow-tracked); any other daily trend against the
trade sets ``context_risk_mult`` (default 0.5): the scan sizes it as if one lot risked twice as
much, so the 1 % budget and the MCX one-lot caps are halved for it; with or no daily trend → full size.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta

from backend.marketdata.candles import resample_hours
from backend.signals.indicators import adx
from backend.signals.regime import current_regime, direction, regime_cfg
from backend.signals.setups import stage
from tradingagents.utils.market_calendar import MCX, session_windows

DEFAULT_4H = {   # 4 MCX 4H bars a day: 100 bars ≈ 25 sessions
    "min_daily_bars": 100, "ema_slope_bars": 6, "instability_window": 12, "instability_changes": 4,
    "confirm_days": 2,
}


def settings(extra: dict | None) -> dict:
    extra = extra or {}
    dc = extra.get("daily_context") or {}
    return {
        "timeframe": str(extra.get("regime_timeframe") or "day"),
        "regime_4h": {**DEFAULT_4H, **(extra.get("regime_4h") or {})},
        "high_vol_trend": bool(extra.get("regime_high_vol_trend", False)),
        "daily_context": {"enabled": bool(dc.get("enabled", False)), "strong_adx": float(dc.get("strong_adx", 30)),
                          "against_risk_mult": float(dc.get("against_risk_mult", 0.5))},
    }


def _session_close(day) -> time:
    windows = session_windows(MCX, day)
    return max((w[1] for w in windows), default=time(23, 55))


def completed(hourly: list[dict], hours: int, exchange: str = MCX) -> list[dict]:
    """Session-anchored ``hours``-hour bars from completed 1H bars, without a last bar that is
    still forming (its last hour ends before the bar's own end or the session close)."""
    out = resample_hours(hourly, exchange, hours)
    if not out or not hourly:
        return out
    last_start = datetime.fromisoformat(out[-1]["ts"])
    close = datetime.combine(last_start.date(), _session_close(last_start.date()))
    bar_end = min(last_start + timedelta(hours=hours), close)
    last_hour = datetime.fromisoformat(hourly[-1]["ts"])
    hour_end = min(last_hour + timedelta(hours=1), close)
    return out if hour_end >= bar_end else out[:-1]


def regime_for(st: dict, daily: list[dict], hourly: list[dict]) -> dict:
    """{"regime", "trend"?, "timeframe", "daily": daily regime} for the scan's permission checks."""
    daily_reg = current_regime(daily, high_vol_trend=st["high_vol_trend"]) if daily else \
        {"regime": "UNSTABLE", "reason": "no daily bars"}
    if st["timeframe"] != "4h":
        return {**daily_reg, "timeframe": "day", "daily": daily_reg}
    h4 = completed(hourly, 4)
    reg = current_regime(h4, high_vol_trend=st["high_vol_trend"], cfg=regime_cfg(st["regime_4h"]), unit="4H")
    return {**reg, "timeframe": "4h", "daily": daily_reg}


def _daily_dir(daily_reg: dict) -> str | None:
    return daily_reg.get("trend") if daily_reg.get("regime") == "HIGH_VOL" else direction(daily_reg.get("regime"))


def apply_daily_context(cands: list[dict], st: dict, regime: dict, daily: list[dict]) -> None:
    """Daily chart as background for a 4H-regime scan (see the module docstring). In place."""
    dc = st["daily_context"]
    if regime.get("timeframe") != "4h" or not dc["enabled"]:
        return
    daily_reg = regime.get("daily") or {}
    ddir = _daily_dir(daily_reg)
    a = adx(daily, 14)[-1] if daily else None
    for c in cands:
        if not c.get("direction"):
            continue
        against = ddir is not None and ((c["direction"] == "long") != (ddir == "up"))
        if not against:
            c["daily_context"] = f"with the daily trend ({daily_reg.get('regime')})" if ddir else \
                f"no daily trend ({daily_reg.get('regime')})"
            continue
        strong = str(daily_reg.get("regime", "")).startswith("STRONG") and a is not None and a >= dc["strong_adx"]
        label = f"daily {daily_reg.get('regime')}" + (f", ADX {a:.0f}" if a is not None else "")
        if strong:
            c["daily_context"] = f"against a strong daily trend ({label})"
            if c.get("valid"):
                c.update(valid=False, reject_reason=f"daily trend strongly against the trade ({label})")
                c.setdefault("stages", []).append(stage("context", "soft_fail", c["reject_reason"]))
        else:
            c["context_risk_mult"] = dc["against_risk_mult"]
            c["daily_context"] = f"against the daily trend ({label}): risk × {dc['against_risk_mult']:g}"
