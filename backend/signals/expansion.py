"""Expansion breakout for unstable MCX markets (asked 18 Dec 2026, live).

On 18 Dec three of the five MCX minis were UNSTABLE on their 4H regime, and there every other live
setup is blocked. This setup is meant for that market: price coils for a few hours, then breaks out
of the box with volume.

On completed 1H bars of the (stitched) MCX contract, for each direction:

1. **Regime.** The commodity's own regime (the scan's: 4H on MCX) must be in ``regimes``
   (``UNSTABLE``).
2. **Coil.** The ``box_bars`` (4) bars before the signal bar span at most ``box_max_atr`` × the 1H ATR
   as it stood before the coil (an ATR that includes the coil would let wide bars pass as tight).
3. **Breakout.** The signal bar closes beyond the high (low for shorts) of the previous
   ``breakout_lookback`` (10) bars and, to avoid chasing, at most ``max_extension_atr`` ATR beyond
   the coil.
4. **Volume.** The signal bar's volume is at least ``volume_mult`` × the volume of the same hour on
   the previous ``volume_lookback`` sessions (``setups.volume_ratio``: MCX's evening hours trade far
   more than its mornings, so a plain 20-bar median would mostly flag evening bars).
5. **Close.** The close is in the outer ``close_position`` of the bar's range (top quarter for longs).
6. **Levels.** Entry: the scan's limit at the signal close for the next bars (a pullback to the close
   fills, a runaway move doesn't). Stop beyond the coil ± ``stop_buffer_atr`` ATR, at least
   ``min_stop_atr``, rejected wider than ``max_stop_atr``. Target ``target_r`` R. Then the MCX exit
   (breakeven at 1R, trail, 3-day time stop) and the scan's sizing, daily context and blocks.

Pure: no database, no clock. ``candidates()`` returns rows shaped like ``setups.evaluate()``; rows
with no breakout on this bar are left out.
"""

from __future__ import annotations

from typing import Sequence

from backend.decision.config import get_config
from backend.signals.indicators import atr as atr_series
from backend.signals.setups import stage, volume_ratio

SETUP = "expansion_breakout"
DEFAULTS = {
    "regimes": ["UNSTABLE"], "box_bars": 4, "box_max_atr": 2.0, "breakout_lookback": 10,
    "max_extension_atr": 1.0, "volume_mult": 1.5, "volume_lookback": 20, "close_position": 0.75,
    "atr_period": 14, "stop_buffer_atr": 0.25, "min_stop_atr": 1.0, "max_stop_atr": 3.0,
    "target_r": 2.0, "max_hold_trading_days": 3,
}


def params(block: dict | None) -> dict:
    p = {**DEFAULTS, **{k: v for k, v in (block or {}).items() if k in DEFAULTS}}
    if int(p["box_bars"]) < 2 or int(p["breakout_lookback"]) < int(p["box_bars"]):
        raise ValueError("expansion_breakout: box_bars must be ≥ 2 and ≤ breakout_lookback")
    if not 0.5 <= float(p["close_position"]) < 1:
        raise ValueError("expansion_breakout.close_position must be in [0.5, 1)")
    if not 0 < p["min_stop_atr"] <= p["max_stop_atr"]:
        raise ValueError("expansion_breakout: min_stop_atr must be positive and ≤ max_stop_atr")
    return p


def config_for(instrument_extra: dict | None) -> dict | None:
    """``instruments.mcx.expansion_breakout`` when enabled, else None."""
    block = (instrument_extra or {}).get("expansion_breakout")
    return params(block) if block and block.get("enabled") else None


def _close_pos(bar: dict, s: int) -> float:
    rng = bar["high"] - bar["low"]
    if rng <= 0:
        return 0.5
    pos = (bar["close"] - bar["low"]) / rng
    return pos if s > 0 else 1 - pos


def build(hourly: Sequence[dict], direction: str, p: dict, *, own_regime: str | None,
          regime: str | None = None) -> dict:
    """One direction at the last completed 1H bar → a row like ``setups.evaluate()``.
    Rows with no breakout on this bar are marked ``quiet``."""
    s = 1 if direction == "long" else -1
    row = {"setup": SETUP, "direction": direction, "valid": False, "trackable": False,
           "regime": regime or own_regime, "stages": [], "rule_version": get_config().rule_version,
           "max_hold_trading_days": p["max_hold_trading_days"]}

    def fail(step: str, why: str, quiet: bool = False) -> dict:
        row["reject_reason"] = why
        row["stages"].append(stage(step, "fail", why))
        if quiet:
            row["quiet"] = True
        return row

    look, box_n = int(p["breakout_lookback"]), int(p["box_bars"])
    need = max(look, int(p["atr_period"]) + box_n) + 2
    if len(hourly) < need:
        return fail("setup", f"only {len(hourly)} 1H bars (need {need})", quiet=True)
    if own_regime not in p["regimes"]:
        return fail("regime", f"own regime {own_regime or 'unknown'}: expansion breakouts only in "
                              f"{', '.join(p['regimes'])}", quiet=True)
    last = len(hourly) - 1
    bar = hourly[last]
    atrs = atr_series(hourly, int(p["atr_period"]))
    atr = atrs[last - 1]                       # ATR known before the signal bar (stop, extension)
    atr_before = atrs[last - box_n - 1]        # before the coil (its width)
    if not atr or not atr_before:
        return fail("setup", "ATR not ready", quiet=True)
    prior = hourly[last - look:last]
    level = max(b["high"] for b in prior) if s > 0 else min(b["low"] for b in prior)
    if s * (bar["close"] - level) <= 0:
        return fail("setup", f"no close beyond the {look}-bar {'high' if s > 0 else 'low'}", quiet=True)
    row["stages"].append(stage("regime", "pass", f"own regime {own_regime}"))

    box = hourly[last - box_n:last]
    box_hi, box_lo = max(b["high"] for b in box), min(b["low"] for b in box)
    width = (box_hi - box_lo) / atr_before
    if width > p["box_max_atr"]:
        return fail("setup", f"no coil: the last {box_n} bars span {width:.1f} ATR (maximum {p['box_max_atr']:g})")
    edge = box_hi if s > 0 else box_lo
    extension = s * (bar["close"] - edge) / atr
    if extension > p["max_extension_atr"]:
        return fail("setup", f"close {extension:.1f} ATR beyond the coil (maximum {p['max_extension_atr']:g}): chasing")
    pos = _close_pos(bar, s)
    if pos < p["close_position"]:
        return fail("setup", f"close in the {'top' if s > 0 else 'bottom'} {100 * (1 - pos):.0f}% of the bar "
                             f"(needs the outer {100 * (1 - p['close_position']):.0f}%)")
    row["stages"].append(stage("setup", "pass", f"{box_n}-bar coil {width:.1f} ATR wide, close beyond the "
                                                f"{look}-bar {'high' if s > 0 else 'low'}"))
    vol = volume_ratio(hourly, int(p["volume_lookback"]), True)
    if vol < p["volume_mult"]:
        return fail("volume", f"breakout volume {vol:.1f}x the same hour (need {p['volume_mult']:g}x)")
    row["stages"].append(stage("volume", "pass", f"breakout volume {vol:.1f}x"))

    entry = bar["close"]
    stop = (box_lo if s > 0 else box_hi) - s * p["stop_buffer_atr"] * atr
    if s * (entry - stop) < p["min_stop_atr"] * atr:
        stop = entry - s * p["min_stop_atr"] * atr
    risk = s * (entry - stop)
    if risk > p["max_stop_atr"] * atr + 1e-9:
        return fail("construction", f"stop too wide ({risk / atr:.1f} ATR > {p['max_stop_atr']:g})")
    target = entry + s * p["target_r"] * risk
    row["stages"].append(stage("construction", "pass", entry=round(entry, 2), stop=round(stop, 2),
                               target=round(target, 2), rr=p["target_r"]))

    # Score (ranking and the shortlist minimum, like every live setup).
    factors = {"volume": round(30 * min(1.0, vol / (2 * p["volume_mult"])), 1),
               "close": round(20 * min(1.0, (pos - 0.5) / 0.5), 1),
               "coil": round(25 * max(0.0, 1 - width / (p["box_max_atr"] * 1.5)), 1),
               "not_extended": round(25 * max(0.0, 1 - extension / max(p["max_extension_atr"], 1e-9)), 1)}
    score = round(sum(factors.values()))
    min_shortlist = get_config().global_.scoring.min_shortlist_score
    row["stages"].append(stage("scoring", "pass" if score >= min_shortlist else "below_threshold", score=score))
    row.update({
        "valid": True, "trackable": True, "reject_reason": None, "entry": round(entry, 2),
        "stop": round(stop, 2), "target": round(target, 2), "risk_per_unit": round(risk, 2),
        "rr": float(p["target_r"]), "atr": round(atr, 4), "stop_atr": round(risk / atr, 2),
        "score": score, "factors": factors, "signal_close": round(entry, 2), "next_level": None,
        "vol_ratio": round(vol, 2), "htf_trend": None, "risk_mult": 1.0, "soft_checks": {},
        "pattern": {"kind": SETUP, "box_high": round(box_hi, 2), "box_low": round(box_lo, 2),
                    "box_atr": round(width, 2), "breakout_level": round(level, 2),
                    "extension_atr": round(extension, 2), "close_position": round(pos, 2)},
    })
    return row


def candidates(hourly: Sequence[dict], p: dict, *, directions=("long", "short"),
               own_regime: str | None = None, regime: str | None = None) -> list[dict]:
    """Both directions at the last 1H bar (MCX hourly scan, MCX replay). Quiet rows are left out."""
    rows = [build(hourly, d, p, own_regime=own_regime, regime=regime) for d in directions]
    return [r for r in rows if not r.get("quiet")]
