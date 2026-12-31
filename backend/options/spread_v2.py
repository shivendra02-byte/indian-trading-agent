"""Shadow multi-timeframe option spreads, v2 (agreed 4 Dec 2026). NIFTY and SENSEX weekly options.

Two variants run side by side, each its own book (``instruments.option_spreads.v2.variants``):

* ``2h`` — **2H regime → 1H confirmation → 15m entry**
* ``1h`` — **1H regime (2-bar buffer) → 15m confirmation → 5m entry**

Regime (on completed bars of the regime timeframe, ``regime_labels()``): EMA20 vs EMA50 with the
EMA50 slope, ADX and the ATR percentile (and ATR ≥ 1.3× its median) give TREND_UP / TREND_DOWN / RANGE / VOLATILE, or
TRANSITION in between. The label must hold ``confirm_bars`` bars. 2H bars are session-anchored at
09:15 and the 15:15–15:30 stub is folded into the last bar (09:15, 11:15, 13:15–15:30).

* Trend: the confirmation timeframe must agree (close beyond EMA20, EMA20 sloping the trade's way,
  RSI on the trade's side of 50, rising swing lows / falling swing highs); the entry timeframe needs
  a touch of its EMA20 within ``pullback_bars`` (closes held beyond EMA50) and then the first close
  beyond the last ``trigger_lookback`` bars. Invalidation = the last confirmed swing on the regime
  timeframe (checked on each 1H close).
* RANGE: iron condor on a range rejection on the confirmation timeframe (``spread_mtf.range_rejection``);
  both short strikes must sit outside that range.
* VOLATILE / TRANSITION: nothing.

Construction: expiry by trading days to expiry (``min_dte``–``max_dte``, holidays skipped) — credit
spreads and condors take the furthest eligible weekly (more overnight sessions, where option
sellers are paid), debit spreads the nearest; short legs by delta, wings as a % of spot rounded to
the strike step; credit vs debit from the ATM IV percentile (India VIX while there is too little
IV history); bid-ask check per leg; 1R = the loss at the stop ≤ 1% of capital and the worst case ≤
``max_loss_pct``; lot size from the instrument master (SENSEX 20 → 25 from the January 2027 expiries).

Exits on each 1H close: take profit / stop on live mids, the invalidation level, the regime turning
against the trade (``regime_flip_exit``), or the 15:15 1H close on the day before expiry.

Shadow: own table ``option_spreads_shadow`` — never alerted, never counted in ``max_open``, the
live AI budget or Today's P&L. Up to ``ai_reviews_per_day`` AI reviews a day of its own (no
Telegram); the verdict is stored with the trade so approved vs rejected can be compared later.
``backtest()`` replays both variants on stored bars and end-of-day chains with an overnight-gap
model for credit spreads.

**4 Dec 2026 additions (shadow):**

* ``2h_daily`` (and ``1h_daily``) = the variant plus a daily-regime veto (``daily_veto``): no iron
  condor while the index's daily engine regime is HIGH_VOL / UNSTABLE, and a trend spread only when
  the daily trend points the same way (STRONG/MODERATE). On 4 Dec 10:00 the 1h book opened a NIFTY
  condor on a 1H RANGE label the morning after a range breakdown (daily HIGH_VOL).
* ``v3`` = ``2h_daily`` plus filters from option-return research (block ``instruments.option_spreads.v3``):
  premium (ATM IV ≥ ``min_iv_rv_ratio`` × realised volatility — Goyal & Saretto 2009), term structure
  (skip when the near expiry's ATM IV is above the next month's — VIX term-structure timing), late
  entries (bars ending ``entry_window``, so the position is held overnight where sellers are paid —
  Muravyev & Ni 2020; Bhat, Pandey & Rao 2024 for NIFTY; weekend/holiday entries flagged — Jones &
  Shemesh 2018), skew (steep put skew in a range → bull put spread instead of a condor — Bollen &
  Whaley 2004, Bondarenko 2014) and size by premium (half size below ``full_size_ratio``).
  ``v3_<filter>`` (``premium``, ``term``, ``late``, ``skew``, ``size``) = only that filter, for the
  backtest's ablation table.
* Aligned with the live rules: minimum credit 15% for bull put / bear call, stop 1.5× the credit.
"""

from __future__ import annotations

import bisect
import json
import logging
import os
import threading
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from typing import Callable, Sequence

from backend.db import get_db
from backend.signals.indicators import adx, atr, ema, rsi, swing_points

log = logging.getLogger(__name__)

NSE_OPEN, NSE_CLOSE = time(9, 15), time(15, 30)
TIMEFRAMES = {"2h": {"regime": "2h", "confirm": "1h", "entry": "15m"},
              "1h": {"regime": "1h", "confirm": "15m", "entry": "5m"},
              # 22 Dec 2026: the mean-reversion books read 1H bars only (stretch + close back inside)
              "mr": {"regime": "1h", "confirm": "1h", "entry": "1h"}}
MR_VARIANTS = ("mr_a", "mr_b")
MINUTES = {"2h": 120, "1h": 60, "15m": 15, "5m": 5}
TREND = ("TREND_UP", "TREND_DOWN")
V3_FILTERS = ("premium", "term", "late", "skew", "size")



def choose_strategy(direction: str, iv_pct: float | None, vix: float | None, cfg: dict) -> str:
    """Credit spread in the trend's direction, or its debit version when IV is cheap (``by_iv``) —
    except a debit spread listed in ``no_debit`` (4 Dec 2026: bull calls lost in every v2 book),
    which falls back to the credit spread (and its minimum credit)."""
    from backend.options import spreads as live
    credit = "bull_put" if direction == "up" else "bear_call"
    strategy = live.by_iv(credit, iv_pct, vix, cfg)
    return credit if strategy in (cfg.get("no_debit") or []) else strategy


def spec(variant: str) -> dict:
    """{'base': '2h'|'1h', 'daily_veto': bool, 'v3': {filter: on}} of a variant name, or {} if unknown."""
    if variant in TIMEFRAMES:
        return {"base": variant, "daily_veto": False, "v3": {}}
    if variant in MR_VARIANTS:   # 22 Dec 2026: mean reversion (mr_b adds the Bollinger %B check)
        return {"base": "mr", "daily_veto": False, "v3": {}, "pct_b": variant == "mr_b"}
    if variant in ("2h_daily", "1h_daily"):
        return {"base": variant[:2], "daily_veto": True, "v3": {}}
    if variant == "v3":   # the filters of the v3 book come from instruments.option_spreads.v3.filters
        return {"base": "2h", "daily_veto": True, "v3": {"from_config": True}}
    if variant.startswith("v3_") and variant[3:] in V3_FILTERS:
        return {"base": "2h", "daily_veto": True, "v3": {variant[3:]: True}}
    return {}


def filters_on(variant: str, cfg: dict) -> dict:
    """{filter: True} for the v3 filters a variant uses (the "v3" book: ``v3.filters`` in the YAML)."""
    on = spec(variant).get("v3") or {}
    if on.get("from_config"):
        return {f: True for f in (cfg["v3"].get("filters") or []) if f in V3_FILTERS}
    return on


def is_mr(variant: str) -> bool:
    return variant in MR_VARIANTS


def base(variant: str) -> str:
    return (spec(variant) or {"base": variant})["base"]


def tfs_of(variant: str) -> dict:
    return TIMEFRAMES[base(variant)]

DEFAULTS = {
    "enabled": False, "variants": ["2h", "1h"], "symbols": ["NIFTY", "SENSEX"],
    "regime": {"ema_fast": 20, "ema_slow": 50, "slope_bars": 5, "adx_period": 14, "adx_trend": 22,
               "adx_range": 18, "atr_period": 14, "atr_pct_lookback": 120, "atr_pct_volatile": 90,
               "atr_vs_median": 1.3},
    "confirm_bars": {"2h": 1, "1h": 2}, "first_signal": "09:30", "last_signal": "14:45",
    "pullback_bars": 6, "pullback_touch_atr": 0.25, "trigger_lookback": 3, "range_bars": 30,
    "range_edge_pct": 20, "swing_bars": 2, "min_dte": 2, "max_dte": 13, "short_delta": [0.16, 0.20],
    "wing_pct": 0.75, "min_oi": 0, "min_credit_ratio": 0.15, "min_credit_ratio_single": 0.15,
    "take_profit_pct": 50, "stop_multiple": 1.5,
    "debit": {"long_delta": [0.40, 0.60], "max_debit_ratio": 0.6, "take_profit_pct": 100, "stop_pct": 50},
    "debit_below_iv_pct": 30, "debit_below_vix": 11, "iv_lookback": 252, "iv_min_history": 60,
    "max_vix": 24, "max_loss_pct": 3.0, "event_size_mult": 0.5, "max_leg_spread_pct": 5.0,
    "min_leg_spread_points": 1.0, "strike_range_pct": 8, "regime_flip_exit": True, "ai_reviews_per_day": 2,
    # 4 Dec 2026: the daily-regime veto of the *_daily / v3 books
    "daily_veto": {"block_condor_in": ["HIGH_VOL", "UNSTABLE"], "trend_needs_daily": True},
}

V3_DEFAULTS = {
    "enabled": False,
    "rv_days": 15,                 # realised volatility of the index's daily closes, annualised
    "min_iv_rv_ratio": 1.2,        # premium filter: ATM IV at least this × realised volatility
    "min_iv_rv_points": None,      # ...and/or at least this many vol points above it (None = off)
    "full_size_ratio": 1.4,        # size by premium: full size at/above this IV/RV ratio, half below
    "max_term_inversion": 1.0,     # term structure: skip when near ATM IV > next month's × this
    "term_min_days": 20,           # "next month" = the first expiry at least this many calendar days out
    "entry_window": ["14:30", "15:20"],   # entry bar must end in this window (held overnight)
    "skew_top_pct": 66.7,          # skew in its top third (percentile vs its own history) → bull put, not condor
    "skew_lookback": 252,
    "skew_min_history": 40,
    "wing_pct": None,              # None = v2's wing; set after the width comparison
    "ai_reviews_per_day": 0,       # v3 has no AI reviews of its own (rules only)
    # 4 Dec 2026 ablation: term structure removed every bear call (the best trades), late entry and skew
    # left too few trades; all five together gave 1 trade in 18 months
    "filters": ["premium", "size"],
}


MR_DEFAULTS = {
    "ema": 20,                     # stretch measured from the 1H EMA20 ...
    "atr_period": 14,              # ... in 1H ATR(14)
    "stretch_atr": 1.5,            # previous 1H close at least 1.5 ATR beyond EMA20 = stretched
    "bb_period": 20, "bb_std": 2.0,   # mr_b: Bollinger %B of the stretched bar
    "pct_b_high": 0.95, "pct_b_low": 0.05,
    "min_bars": 60,                # completed 1H bars needed
    "min_credit_ratio_single": 0.12,   # as the live spreads (v2's trend books keep 15%)
    "regime_flip_exit": False,     # counter-trend by design: no exit on the 1H regime
    "ai_reviews_per_day": 0,       # rules only
}


def settings() -> dict:
    """The v2 block merged over the defaults, plus what it shares with the live spreads
    (capital, risk per trade, lot sizes, regime source, research costs)."""
    from backend.options import spreads
    live = spreads.settings()
    raw = dict(live.get("v2") or {})
    cfg = {**DEFAULTS, **raw}
    cfg["regime"] = {**DEFAULTS["regime"], **(raw.get("regime") or {})}
    cfg["debit"] = {**DEFAULTS["debit"], **(raw.get("debit") or {})}
    cfg["confirm_bars"] = {**DEFAULTS["confirm_bars"], **(raw.get("confirm_bars") or {})}
    cfg["daily_veto"] = {**DEFAULTS["daily_veto"], **(raw.get("daily_veto") or {})}
    cfg["v3"] = {**V3_DEFAULTS, **(live.get("v3") or {})}
    cfg["mean_reversion"] = {**MR_DEFAULTS, **(raw.get("mean_reversion") or {})}
    cfg["variants"] = [v for v in cfg["variants"] if spec(v)]
    if cfg["v3"]["enabled"] and "v3" not in cfg["variants"]:
        cfg["variants"].append("v3")
    cfg.update(capital=live["capital"], risk_per_trade_pct=live["risk_per_trade_pct"],
               regime_source=live["regime_source"], lot_sizes={s: r.get("lot_size") for s, r in live["symbols"].items()})
    # spreads.legs_liquid / live_chain read these from cfg["intraday"]
    cfg["intraday"] = {k: cfg[k] for k in ("max_leg_spread_pct", "min_leg_spread_points", "strike_range_pct")}
    if not live["enabled"]:
        cfg["enabled"] = False
    return cfg


def enabled() -> bool:
    try:
        return bool(settings()["enabled"])
    except Exception:
        return False


def needs_5m() -> bool:
    try:
        cfg = settings()
        return cfg["enabled"] and any(base(v) == "1h" for v in cfg["variants"])
    except Exception:
        return False


def trend_sources() -> list[str]:
    cfg = settings()
    return sorted({cfg["regime_source"].get(s, s) for s in cfg["symbols"]})


# --- bars ------------------------------------------------------------------------------------------

def bar_end(bar: dict, tf: str) -> datetime:
    start = datetime.fromisoformat(bar["ts"])
    close = datetime.combine(start.date(), NSE_CLOSE)
    if tf == "2h" and start.time() >= time(13, 15):
        return close                         # 13:15–15:30 (the 15:15 stub folded in)
    return min(start + timedelta(minutes=MINUTES[tf]), close)


def completed(bars: Sequence[dict], tf: str, now: datetime) -> list[dict]:
    return [b for b in bars if bar_end(b, tf) <= now]


def resample_2h(h1: Sequence[dict]) -> list[dict]:
    """1H bars → 2H bars at 09:15 / 11:15 / 13:15; the 15:15 bar joins the 13:15 bar."""
    out: list[dict] = []
    key = None
    for b in h1:
        t = datetime.fromisoformat(b["ts"])
        mins = (t.hour * 60 + t.minute) - (9 * 60 + 15)
        if mins < 0:
            continue
        idx = min(2, mins // 120)
        k = (t.date(), idx)
        if k != key:
            start = datetime.combine(t.date(), NSE_OPEN) + timedelta(minutes=120 * idx)
            out.append({"ts": start.isoformat(timespec="seconds"), "open": b["open"], "high": b["high"],
                        "low": b["low"], "close": b["close"], "volume": b.get("volume") or 0})
            key = k
        else:
            cur = out[-1]
            cur["high"] = max(cur["high"], b["high"])
            cur["low"] = min(cur["low"], b["low"])
            cur["close"] = b["close"]
            cur["volume"] += b.get("volume") or 0
    return out


def frames(h1: Sequence[dict], m15: Sequence[dict], m5: Sequence[dict], variant: str) -> dict:
    """Regime / confirmation / entry series of a variant (not yet cut to completed bars)."""
    series = {"2h": resample_2h(h1), "1h": list(h1), "15m": list(m15), "5m": list(m5)}
    return {role: series[tf] for role, tf in tfs_of(variant).items()}


# --- regime ----------------------------------------------------------------------------------------

def regime_labels(bars: Sequence[dict], rc: dict) -> list[str | None]:
    """Point-in-time label of every bar (indicators only look back)."""
    n = len(bars)
    out: list[str | None] = [None] * n
    if n < rc["ema_slow"] + rc["slope_bars"] + 1:
        return out
    closes = [b["close"] for b in bars]
    ef, es = ema(closes, rc["ema_fast"]), ema(closes, rc["ema_slow"])
    ax, at = adx(bars, rc["adx_period"]), atr(bars, rc["atr_period"])
    look = rc["atr_pct_lookback"]
    for i in range(n):
        if ef[i] is None or es[i] is None or ax[i] is None or at[i] is None or i < rc["slope_bars"] \
                or es[i - rc["slope_bars"]] is None:
            continue
        past = [a for a in at[max(0, i - look):i] if a is not None]
        median = sorted(past)[len(past) // 2] if past else None
        if (len(past) >= 20 and 100 * sum(1 for a in past if a < at[i]) / len(past) >= rc["atr_pct_volatile"]
                and at[i] >= rc.get("atr_vs_median", 1.0) * median):
            out[i] = "VOLATILE"
            continue
        slope = es[i] - es[i - rc["slope_bars"]]
        if ax[i] >= rc["adx_trend"] and closes[i] > ef[i] > es[i] and slope > 0:
            out[i] = "TREND_UP"
        elif ax[i] >= rc["adx_trend"] and closes[i] < ef[i] < es[i] and slope < 0:
            out[i] = "TREND_DOWN"
        elif ax[i] < rc["adx_range"]:
            out[i] = "RANGE"
        else:
            out[i] = "TRANSITION"
    return out


def confirmed_labels(labels: Sequence[str | None], k: int) -> list[str]:
    """A label counts once it held ``k`` bars in a row; otherwise TRANSITION."""
    out = []
    for i in range(len(labels)):
        window = labels[max(0, i - k + 1):i + 1]
        lab = labels[i]
        out.append(lab if lab and len(window) == k and all(w == lab for w in window) else "TRANSITION")
    return out


def regime_now(bars: Sequence[dict], cfg: dict, variant: str) -> str:
    if not bars:
        return "TRANSITION"
    return confirmed_labels(regime_labels(bars, cfg["regime"]), confirm_k(variant, cfg))[-1]


def confirm_k(variant: str, cfg: dict) -> int:
    return int(cfg["confirm_bars"].get(variant, cfg["confirm_bars"].get(base(variant), 1)))


def direction_of(label: str) -> str | None:
    return {"TREND_UP": "up", "TREND_DOWN": "down"}.get(label)


# --- confirmation and entry ------------------------------------------------------------------------

def _s(d: str) -> int:
    return 1 if d == "up" else -1


def confirm(bars: Sequence[dict], d: str, cfg: dict) -> tuple[bool, str]:
    rc = cfg["regime"]
    if len(bars) < rc["ema_slow"] + 5:
        return False, f"only {len(bars)} completed confirmation bars"
    closes = [b["close"] for b in bars]
    e20 = ema(closes, rc["ema_fast"])
    r = rsi(closes, 14)[-1]
    s = _s(d)
    if not s * (closes[-1] - e20[-1]) > 0:
        return False, f"close {closes[-1]:.0f} on the wrong side of EMA{rc['ema_fast']} {e20[-1]:.0f}"
    if e20[-4] is None or not s * (e20[-1] - e20[-4]) > 0:
        return False, f"EMA{rc['ema_fast']} not sloping {'up' if s > 0 else 'down'}"
    if r is None or not s * (r - 50) > 0:
        return False, f"RSI {r or 0:.0f} on the wrong side of 50"
    highs, lows = swing_points(bars, cfg["swing_bars"])
    pts = lows if s > 0 else highs
    if len(pts) >= 2 and s * (pts[-1][1] - pts[-2][1]) <= 0:
        return False, f"no {'higher lows' if s > 0 else 'lower highs'} ({pts[-2][1]:.0f} → {pts[-1][1]:.0f})"
    return True, "confirmation agrees"


def entry_trigger(bars: Sequence[dict], d: str, cfg: dict) -> tuple[dict | None, str]:
    rc, n, k = cfg["regime"], cfg["pullback_bars"], cfg["trigger_lookback"]
    if len(bars) < rc["ema_slow"] + n + 2:
        return None, f"only {len(bars)} completed entry bars"
    s = _s(d)
    closes = [b["close"] for b in bars]
    e20, e50, a = ema(closes, rc["ema_fast"]), ema(closes, rc["ema_slow"]), atr(bars, 14)

    def fires(i: int) -> bool:
        prior = bars[i - k:i]
        edge = max(b["high"] for b in prior) if s > 0 else min(b["low"] for b in prior)
        bar = bars[i]
        return (s * (bar["close"] - edge) > 0 and s * (bar["close"] - bar["open"]) > 0
                and e20[i] is not None and s * (bar["close"] - e20[i]) > 0)

    last = len(bars) - 1
    window = range(last - n, last)
    if not all(e50[i] is not None and s * (closes[i] - e50[i]) > 0 for i in window):
        return None, f"entry closes not held beyond EMA{rc['ema_slow']}"
    touched = [i for i in window if a[i] is not None and e20[i] is not None and
               (bars[i]["low"] <= e20[i] + cfg["pullback_touch_atr"] * a[i] if s > 0
                else bars[i]["high"] >= e20[i] - cfg["pullback_touch_atr"] * a[i])]
    if not touched:
        return None, f"no pullback to EMA{rc['ema_fast']} in the last {n} entry bars"
    if not fires(last):
        return None, "waiting for the entry trigger"
    if fires(last - 1):
        return None, "trigger already fired on the previous bar"
    extreme = min(b["low"] for b in bars[touched[0]:]) if s > 0 else max(b["high"] for b in bars[touched[0]:])
    return {"kind": "pullback", "pullback_extreme": round(extreme, 2)}, f"close {closes[-1]:.0f} beyond the last {k} bars"


def invalid_level(regime_bars: Sequence[dict], d: str, cfg: dict) -> float:
    """The last confirmed swing on the regime timeframe on the other side (a swing low for longs)."""
    highs, lows = swing_points(regime_bars, cfg["swing_bars"])
    s = _s(d)
    last = regime_bars[-1]["close"]
    pts = [p for p in (lows if s > 0 else highs) if s * (last - p[1]) > 0]
    if pts:
        return round(pts[-1][1], 2)
    tail = regime_bars[-10:]
    return round(min(b["low"] for b in tail) if s > 0 else max(b["high"] for b in tail), 2)


def evaluate(variant: str, label: str, regime_bars: Sequence[dict], confirm_bars: Sequence[dict],
             entry_bars: Sequence[dict], now: datetime, cfg: dict) -> dict:
    """Completed bars in, the alignment of each timeframe and — when everything agrees — a signal."""
    from backend.options.spread_mtf import range_rejection
    tfs = tfs_of(variant)
    out = {"variant": variant, "regime": label, "confirm": None, "entry": None, "signal": None,
           "at": now.isoformat(timespec="minutes")}
    first, last = time.fromisoformat(cfg["first_signal"]), time.fromisoformat(cfg["last_signal"])

    def in_window(bars: Sequence[dict], tf: str) -> bool:
        if not bars:
            return False
        end = bar_end(bars[-1], tf)
        return end.date() == now.date() and first <= end.time() <= last

    if label == "RANGE":
        setup, why = range_rejection(confirm_bars, {"range_bars": cfg["range_bars"], "range_edge_pct": cfg["range_edge_pct"]})
        out["confirm"] = {"ok": bool(setup), "note": why}
        out["entry"] = {"ok": None, "note": f"condor enters on the {tfs['confirm']} close"}
        if setup and in_window(confirm_bars, tfs["confirm"]):
            out["signal"] = {"direction": "range", **setup, "signal_ts": confirm_bars[-1]["ts"],
                             "trigger_close": confirm_bars[-1]["close"]}
        else:
            out["reason"] = (f"outside the entry window ({cfg['first_signal']}–{cfg['last_signal']} bar end)"
                             if setup else why)
        return out
    d = direction_of(label)
    if not d:
        out["reason"] = f"no spread in a {label} regime"
        return out
    ok, why = confirm(confirm_bars, d, cfg)
    out["confirm"] = {"ok": ok, "note": why}
    setup, why_e = entry_trigger(entry_bars, d, cfg)
    out["entry"] = {"ok": bool(setup), "note": why_e}
    if not ok:
        out["reason"] = f"{tfs['confirm']}: {why}"
    elif not setup:
        out["reason"] = f"{tfs['entry']}: {why_e}"
    elif not in_window(entry_bars, tfs["entry"]):
        out["reason"] = f"outside the entry window ({cfg['first_signal']}–{cfg['last_signal']} bar end)"
    else:
        out["signal"] = {"direction": d, **setup, "invalid": invalid_level(regime_bars, d, cfg),
                         "signal_ts": entry_bars[-1]["ts"], "trigger_close": entry_bars[-1]["close"]}
    return out


def pct_b(closes: Sequence[float], period: int, k: float) -> float | None:
    """Bollinger %B of the last close: 0 = lower band, 1 = upper band."""
    import statistics
    if len(closes) < period:
        return None
    win = closes[-period:]
    mid, sd = sum(win) / period, statistics.pstdev(win)
    if sd <= 0:
        return None
    return (closes[-1] - (mid - k * sd)) / (2 * k * sd)


def mr_evaluate(variant: str, bars: Sequence[dict], now: datetime, cfg: dict) -> dict:
    """Mean reversion on completed 1H bars (22 Dec 2026, shadow): the previous 1H close was at least
    ``stretch_atr`` ATR beyond EMA20, and the last 1H bar closes back inside that band with a candle
    against the stretch → bear call after an upside stretch, bull put after a downside one. mr_b also
    needs the stretched bar's Bollinger %B ≥ 0.95 (≤ 0.05 for a downside stretch). Invalid = a 1H close
    beyond the stretch extreme. No regime, confirmation or daily filter: that is what is being tested."""
    mc = cfg["mean_reversion"]
    label = regime_labels(bars, cfg["regime"])[-1] if bars else None
    out = {"variant": variant, "regime": label or "—", "confirm": None, "entry": None, "signal": None,
           "at": now.isoformat(timespec="minutes")}
    if len(bars) < mc["min_bars"]:
        out["reason"] = f"only {len(bars)} completed 1H bars"
        return out
    closes = [b["close"] for b in bars]
    e, a = ema(closes, mc["ema"]), atr(bars, mc["atr_period"])
    if e[-2] is None or a[-2] is None or e[-1] is None or a[-1] is None or a[-2] <= 0:
        out["reason"] = "indicators not ready"
        return out
    k = float(mc["stretch_atr"])
    dist_prev = (closes[-2] - e[-2]) / a[-2]
    if abs(dist_prev) < k:
        out["confirm"] = {"ok": False, "note": f"previous close {dist_prev:+.1f} ATR from EMA{mc['ema']} (need ±{k:g})"}
        out["reason"] = f"no stretch ({dist_prev:+.1f} ATR)"
        return out
    up_stretch = dist_prev > 0
    d = "down" if up_stretch else "up"   # the trade's direction: fade the stretch
    note = f"stretched {dist_prev:+.1f} ATR from EMA{mc['ema']}"
    if spec(variant).get("pct_b"):
        pb = pct_b(closes[:-1], int(mc["bb_period"]), float(mc["bb_std"]))
        need = (pb is not None and pb >= mc["pct_b_high"]) if up_stretch else (pb is not None and pb <= mc["pct_b_low"])
        note += f", %B {pb:.2f}" if pb is not None else ", %B unknown"
        if not need:
            out["confirm"] = {"ok": False, "note": note}
            out["reason"] = f"%B not extreme ({pb:.2f})" if pb is not None else "%B unknown"
            return out
    out["confirm"] = {"ok": True, "note": note}
    last = bars[-1]
    dist = (last["close"] - e[-1]) / a[-1]
    back_inside = abs(dist) < k
    against = last["close"] < last["open"] if up_stretch else last["close"] > last["open"]
    if not (back_inside and against):
        why = (f"last close {dist:+.1f} ATR, still outside" if not back_inside
               else "candle not against the stretch")
        out["entry"] = {"ok": False, "note": why}
        out["reason"] = f"1h: {why}"
        return out
    out["entry"] = {"ok": True, "note": f"closed back inside ({dist:+.1f} ATR)"}
    end = bar_end(last, "1h")
    first, last_t = time.fromisoformat(cfg["first_signal"]), time.fromisoformat(cfg["last_signal"])
    if not (end.date() == now.date() and first <= end.time() <= last_t):
        out["reason"] = f"outside the entry window ({cfg['first_signal']}–{cfg['last_signal']} bar end)"
        return out
    run = len(bars) - 2    # first bar of the stretched run (consecutive closes beyond the band)
    while run - 1 >= 0 and e[run - 1] is not None and a[run - 1] and \
            ((closes[run - 1] - e[run - 1]) / a[run - 1] >= k if up_stretch else (closes[run - 1] - e[run - 1]) / a[run - 1] <= -k):
        run -= 1
    seg = bars[run:]
    invalid = max(b["high"] for b in seg) if up_stretch else min(b["low"] for b in seg)
    out["signal"] = {"direction": d, "kind": "mean_reversion", "invalid": round(invalid, 2),
                     "signal_ts": last["ts"], "trigger_close": last["close"],
                     "stretch_atr": round(dist_prev, 2)}
    return out


def regime_flipped(label: str, direction: str) -> bool:
    """Exit rule: a trend trade closes when the regime turns to the other trend or VOLATILE; a
    condor when any trend or VOLATILE appears. TRANSITION never closes (avoids whipsaw)."""
    if direction == "range":
        return label in TREND + ("VOLATILE",)
    other = "TREND_DOWN" if direction == "up" else "TREND_UP"
    return label in (other, "VOLATILE")


# --- daily veto and v3 filters (4 Dec 2026) --------------------------------------------------------

def daily_veto_reason(daily_regime: str | None, direction: str, cfg: dict) -> str | None:
    """Why the daily engine regime vetoes the signal (``daily_veto``), or None."""
    from backend.signals.regime import direction as regime_direction
    dv = cfg["daily_veto"]
    if direction == "range":
        if daily_regime in (dv.get("block_condor_in") or []):
            return f"daily {daily_regime}: no iron condor"
        return None
    if dv.get("trend_needs_daily", True) and regime_direction(daily_regime) != direction:
        return f"daily {daily_regime or 'unknown'} does not agree with a {direction} trade"
    return None


def variant_cfg(variant: str, cfg: dict) -> dict:
    """The variant's own settings: v3's late entry window, v3's wing."""
    sp = spec(variant)
    out = cfg
    if is_mr(variant):
        out = {**out, "min_credit_ratio_single": float(cfg["mean_reversion"]["min_credit_ratio_single"])}
    if filters_on(variant, cfg).get("late"):
        first, last = cfg["v3"]["entry_window"]
        out = {**out, "first_signal": first, "last_signal": last}
    if sp.get("v3") and cfg["v3"].get("wing_pct"):
        out = {**out, "wing_pct": float(cfg["v3"]["wing_pct"])}
    return out


def realised_vol(daily: Sequence[dict], n: int) -> float | None:
    """Annualised standard deviation of the last ``n`` daily log returns."""
    import math
    closes = [b["close"] for b in daily[-(n + 1):] if b.get("close")]
    if len(closes) < n + 1:
        return None
    r = [math.log(b / a) for a, b in zip(closes, closes[1:]) if a > 0 and b > 0]
    if len(r) < 2:
        return None
    m = sum(r) / len(r)
    return (sum((x - m) ** 2 for x in r) / (len(r) - 1)) ** 0.5 * math.sqrt(252)


def premium_check(iv: float | None, rv: float | None, v3: dict) -> tuple[bool, str, float | None]:
    """Options must be priced above the movement actually seen (implied vs realised volatility)."""
    if not iv or not rv:
        return False, "IV or realised volatility unknown", None
    ratio = iv / rv
    if ratio < float(v3["min_iv_rv_ratio"]):
        return False, f"IV {100 * iv:.1f} only {ratio:.2f}× realised {100 * rv:.1f} (< {v3['min_iv_rv_ratio']:g})", ratio
    pts = v3.get("min_iv_rv_points")
    if pts is not None and 100 * (iv - rv) < float(pts):
        return False, f"IV − realised = {100 * (iv - rv):.1f} vol points (< {pts:g})", ratio
    return True, f"IV {100 * iv:.1f} = {ratio:.2f}× realised {100 * rv:.1f}", ratio


def term_check(iv_near: float | None, iv_far: float | None, v3: dict) -> tuple[bool, str]:
    """Skip when the near expiry is priced above the next month (an inverted term structure)."""
    if not iv_near or not iv_far:
        return False, "term structure unknown (no next-month chain)"
    if iv_near > iv_far * float(v3["max_term_inversion"]):
        return False, f"term structure inverted (near IV {100 * iv_near:.1f} > next month {100 * iv_far:.1f})"
    return True, f"near IV {100 * iv_near:.1f} ≤ next month {100 * iv_far:.1f}"


def next_month_expiry(day: date, expiries: Sequence[str], v3: dict) -> str | None:
    far = [e for e in sorted(expiries) if (date.fromisoformat(e) - day).days >= int(v3["term_min_days"])]
    return far[0] if far else None


def skew_of(chain: Sequence[dict]) -> float | None:
    """25-delta put IV minus 25-delta call IV (vol points); positive = puts dearer."""
    def nearest(t: str):
        rows = [r for r in chain if r.get("opt_type") == t and r.get("iv") and r.get("delta") is not None]
        return min(rows, key=lambda r: abs(abs(r["delta"]) - 0.25)) if rows else None
    p, c = nearest("PE"), nearest("CE")
    if not p or not c:
        return None
    return round(100 * (float(p["iv"]) - float(c["iv"])), 2)


def percentile(value: float | None, history: Sequence[float]) -> float | None:
    if value is None or not history:
        return None
    return round(100 * sum(1 for h in history if h < value) / len(history), 1)


_SKEW_CACHE: dict = {}


def skew_history(symbol: str, day: date, cfg: dict) -> list[float]:
    """Skew of the stored end-of-day chains (the v2 expiry rule) over the last ``skew_lookback`` days."""
    from backend.options import store
    from tradingagents.utils.market_calendar import previous_trading_day
    out, d = [], day
    for _ in range(int(cfg["v3"]["skew_lookback"])):
        d = previous_trading_day(d)
        key = (symbol, d.isoformat())
        if key not in _SKEW_CACHE:
            el = eligible_expiries(d, store.expiries(symbol, d.isoformat()), cfg)
            _SKEW_CACHE[key] = skew_of(store.chain(symbol, d.isoformat(), el[-1])) if el else None
        if _SKEW_CACHE[key] is not None:
            out.append(_SKEW_CACHE[key])
    return out


def v3_checks(variant: str, cfg: dict, *, chain: list[dict], iv: float | None, daily: Sequence[dict],
              far_iv: float | None, skew_hist: Sequence[float] | None, strategy: str) -> dict:
    """Run the v3 filters a variant has on. Returns {'ok', 'reason', 'strategy', 'size_mult', 'diag'}."""
    on = filters_on(variant, cfg)
    v3 = cfg["v3"]
    out = {"ok": True, "reason": "", "strategy": strategy, "size_mult": 1.0, "diag": {}}
    if not on:
        return out
    rv = realised_vol(daily, int(v3["rv_days"]))
    ok_p, note_p, ratio = premium_check(iv, rv, v3)
    out["diag"].update(iv=round(100 * iv, 2) if iv else None, rv=round(100 * rv, 2) if rv else None,
                       iv_rv=round(ratio, 2) if ratio else None)
    from backend.options.spreads import is_debit
    credit = not is_debit(strategy)
    if on.get("premium") and credit and not ok_p:
        return {**out, "ok": False, "reason": f"premium: {note_p}"}
    if on.get("term") and credit:
        ok_t, note_t = term_check(iv, far_iv, v3)
        out["diag"].update(term_near=round(100 * iv, 2) if iv else None, term_far=round(100 * far_iv, 2) if far_iv else None)
        if not ok_t:
            return {**out, "ok": False, "reason": f"term: {note_t}"}
    if on.get("skew") and strategy == "iron_condor":
        sk = skew_of(chain)
        hist = list(skew_hist or [])
        pct = percentile(sk, hist) if len(hist) >= int(v3["skew_min_history"]) else None
        out["diag"].update(skew=sk, skew_pct=pct)
        if pct is not None and pct >= float(v3["skew_top_pct"]):
            out["strategy"] = "bull_put"
    if on.get("size") and credit and ratio is not None and ratio < float(v3["full_size_ratio"]):
        out["size_mult"] = 0.5
    return out


# --- construction ----------------------------------------------------------------------------------

def trading_days_to(day: date, expiry: str) -> int:
    from tradingagents.utils.market_calendar import is_trading_day
    end, d, n = date.fromisoformat(expiry), day + timedelta(days=1), 0
    while d <= end:
        n += is_trading_day(d)
        d += timedelta(days=1)
    return n


def eligible_expiries(day: date, expiries: Sequence[str], cfg: dict) -> list[str]:
    return [e for e in sorted(expiries) if cfg["min_dte"] <= trading_days_to(day, e) <= cfg["max_dte"]]


def pick_expiry(eligible: Sequence[str], debit: bool) -> str | None:
    """Credit spreads / condors: the furthest eligible expiry; debit spreads: the nearest."""
    if not eligible:
        return None
    return eligible[0] if debit else eligible[-1]


def strike_step(chain: Sequence[dict]) -> float:
    ks = sorted({float(r["strike"]) for r in chain})
    diffs = [b - a for a, b in zip(ks, ks[1:]) if b - a > 0]
    return min(diffs) if diffs else 50.0


def wing_points(spot: float, chain: Sequence[dict], cfg: dict) -> float:
    step = strike_step(chain)
    return max(step, round(spot * cfg["wing_pct"] / 100 / step) * step)


def strike_range(symbol: str, sig: dict, spot: float, cfg: dict, ref: float | None = None) -> dict | None:
    """The signal's range on ``symbol``'s own scale, for the condor strike check in ``build()``.

    31 Dec 2026: SENSEX is timed on NIFTY, so its range is in NIFTY points; compared as it was with SENSEX
    strikes it refused every SENSEX condor. ``ref`` = the timing index's price at the moment of ``spot``
    (default: the signal bar's close). The stored ``invalid`` stays on the timing index: exits use its closes."""
    rng = sig.get("invalid") if sig["direction"] == "range" else None
    if not rng or cfg["regime_source"].get(symbol, symbol) == symbol:
        return rng
    ratio = spot / (ref or sig["trigger_close"])
    return {k: rng[k] * ratio for k in ("above", "below")}


def build(chain: list[dict], strategy: str, spot: float, cfg: dict, rng: dict | None = None) -> tuple[dict | None, str]:
    from backend.options import spreads
    wing = wing_points(spot, chain, cfg)
    built, why = spreads.build(chain, strategy, {"wing": wing, "nearest_wing": bool(cfg.get("nearest_wing"))}, cfg)
    if not built:
        return None, why
    if strategy == "iron_condor" and rng:
        shorts = {l["type"]: l["strike"] for l in built["legs"] if l["side"] == "short"}
        if shorts.get("PE", 0) >= rng["below"] or shorts.get("CE", 1e12) <= rng["above"]:
            return None, f"short strikes {shorts.get('PE', 0):g}/{shorts.get('CE', 0):g} inside the range " \
                         f"{rng['below']:.0f}–{rng['above']:.0f}"
    return built, ""


def repair_chain(chain: Sequence[dict], r: float) -> list[dict]:
    """Backtest only (4 Dec 2026): make one day's stored end-of-day chain priced consistently.

    * a strike that traded keeps its closing price (``priced_by: trade``);
    * a strike that did not trade is priced at its settlement price (``settle``), never at an old
      last-traded price — mixing the two made a long leg dearer than its short leg ("no credit");
    * a listed strike with neither gets a Black-76 price from the implied volatility of the nearest
      priced strikes of the same type (``model``), so the delta band and the wing can be found.
    IV / delta are recomputed for every repaired row. Live spreads never use this (they use Kite quotes).
    """
    from backend.options import black76
    rows = []
    for row in chain:
        x = dict(row)
        close, settle, vol = x.get("close") or 0, x.get("settle") or 0, x.get("volume")
        if close > 0 and (vol is None or vol > 0):
            x["priced_by"] = "trade"
        elif settle > 0:
            x["close"], x["priced_by"] = settle, "settle"
        else:
            x["close"], x["settle"], x["priced_by"] = None, None, None
        rows.append(x)
    fwd = next((x["forward"] for x in rows if x.get("forward")), None)
    days = next((x["days_to_expiry"] for x in rows if x.get("days_to_expiry") is not None), None)
    if not fwd or not days or days <= 0:
        return rows
    T = days / 365.0
    for x in rows:
        if x["priced_by"] == "settle" or (x["priced_by"] == "trade" and x.get("iv") is None):
            iv = black76.implied_vol(x["close"], fwd, x["strike"], T, r, x["opt_type"])
            x["iv"] = iv
            x["delta"] = black76.greeks(fwd, x["strike"], T, r, iv, x["opt_type"])["delta"] if iv else None
    for t in ("CE", "PE"):
        known = sorted((x["strike"], x["iv"]) for x in rows if x["opt_type"] == t and x["priced_by"] and x.get("iv"))
        if not known:
            continue
        for x in rows:
            if x["opt_type"] != t or x["priced_by"]:
                continue
            k = x["strike"]
            below = [p for p in known if p[0] <= k]
            above = [p for p in known if p[0] >= k]
            if below and above and above[0][0] != below[-1][0]:
                (k0, v0), (k1, v1) = below[-1], above[0]
                iv = v0 + (v1 - v0) * (k - k0) / (k1 - k0)
            else:
                iv = (below[-1] if below else above[0])[1]
            price = black76.price(fwd, k, T, r, iv, t)
            if price <= 0.05:
                continue
            x.update(close=round(price, 2), iv=iv, priced_by="model",
                     delta=black76.greeks(fwd, k, T, r, iv, t)["delta"])
    return rows


class _RepairedStore:
    """The option store with every chain passed through ``repair_chain`` (backtests only)."""

    def __init__(self, store, r: float):
        self._store, self._r, self._cache = store, r, {}

    def chain(self, symbol: str, day: str, expiry: str) -> list[dict]:
        key = (symbol, day, expiry)
        if key not in self._cache:
            self._cache[key] = repair_chain(self._store.chain(symbol, day, expiry), self._r)
            if len(self._cache) > 400:
                self._cache.pop(next(iter(self._cache)))
        return self._cache[key]

    def __getattr__(self, name):
        return getattr(self._store, name)


def intrinsic(leg: dict, spot: float) -> float:
    return max(0.0, spot - leg["strike"]) if leg["type"] == "CE" else max(0.0, leg["strike"] - spot)


def gap_exit_value(sp: dict, spot_open: float, cfg: dict) -> float | None:
    """Overnight-gap model for credit spreads: if the index opens where the spread's intrinsic value
    is already at or past the stop, the exit is at that intrinsic value (capped at the width), not
    at the stop price. None = the gap does not reach the stop."""
    from backend.options import spreads
    if spreads.is_debit(sp["strategy"]):
        return None
    val = spreads.value(sp["legs"], {(l["strike"], l["type"]): intrinsic(l, spot_open) for l in sp["legs"]})
    stop = sp["credit"] * cfg["stop_multiple"]
    if val is None or val < stop:
        return None
    return round(min(val, sp["width"]), 2)


def size(c: dict, lot_size: int, cfg: dict) -> tuple[int, str]:
    from backend.options import spreads
    return spreads.size(c["credit"], c["width"], lot_size, cfg, c["strategy"])


# --- book --------------------------------------------------------------------------------------------

def ensure_table() -> None:
    with get_db() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS option_spreads_shadow (
            id INTEGER PRIMARY KEY AUTOINCREMENT, book TEXT NOT NULL, variant TEXT NOT NULL,
            symbol TEXT NOT NULL, signal_date TEXT NOT NULL, signal_ts TEXT NOT NULL, expiry TEXT NOT NULL,
            strategy TEXT NOT NULL, legs TEXT NOT NULL, credit REAL, width REAL, lot_size INTEGER, lots INTEGER,
            regime TEXT, direction TEXT, setup TEXT, invalid TEXT, iv_pct REAL, vix REAL, spot REAL, dte INTEGER,
            exit_by TEXT, event_note TEXT,
            decision TEXT NOT NULL DEFAULT 'shortlisted', panel_decision TEXT, panel TEXT,
            status TEXT NOT NULL DEFAULT 'open', last_value REAL, last_check_at TEXT, exit_date TEXT,
            exit_value REAL, exit_reason TEXT, pnl_points REAL, pnl_r REAL, pnl_inr REAL, alert TEXT DEFAULT 'off',
            created_at TEXT DEFAULT (datetime('now', 'localtime')),
            UNIQUE (book, symbol, signal_ts))""")
        cols = {r[1] for r in conn.execute("PRAGMA table_info(option_spreads_shadow)")}
        if "extra" not in cols:   # 4 Dec 2026: daily regime, v3 diagnostics (IV, realised vol, term, skew)
            conn.execute("ALTER TABLE option_spreads_shadow ADD COLUMN extra TEXT")


def book_name(variant: str) -> str:
    return variant if variant.startswith("v3") or is_mr(variant) else f"v2_{variant}"


def spreads(status: str | None = None, limit: int = 300) -> list[dict]:
    ensure_table()
    q, args = "SELECT * FROM option_spreads_shadow", ()
    if status:
        q, args = q + " WHERE status = ?", (status,)
    with get_db() as conn:
        rows = conn.execute(q + " ORDER BY id DESC LIMIT ?", (*args, limit)).fetchall()
    out = []
    for r in rows:
        item = dict(r)
        item["legs"] = json.loads(item["legs"])
        item["panel"] = json.loads(item["panel"]) if item["panel"] else None
        item["invalid"] = json.loads(item["invalid"]) if item.get("invalid") else None
        item["extra"] = json.loads(item["extra"]) if item.get("extra") else None
        out.append(item)
    return out


def record() -> dict:
    from backend.options.spreads import _stats
    rows = spreads("closed")
    out = {"all": _stats(rows)}
    for b in sorted({r["book"] for r in rows}):
        mine = [r for r in rows if r["book"] == b]
        out[b] = {"all": _stats(mine), "ai_approved": _stats([r for r in mine if r["decision"] == "approved"]),
                  "ai_rejected": _stats([r for r in mine if r["decision"] == "rejected_panel"]),
                  "condor": _stats([r for r in mine if r["strategy"] == "iron_condor"]),
                  "directional": _stats([r for r in mine if r["strategy"] != "iron_condor"])}
    return out


def evaluations_today(today: date) -> int:
    ensure_table()
    with get_db() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM option_spreads_shadow WHERE panel_decision IN ('approve', 'reject') "
            "AND substr(json_extract(panel, '$.evaluated_at'), 1, 10) = ?", (today.isoformat(),)).fetchone()[0]


def _update(sid: int, panel_decision: str, panel: dict, decision: str | None) -> None:
    with get_db() as conn:
        conn.execute("UPDATE option_spreads_shadow SET panel_decision=?, panel=?, decision=COALESCE(?, decision) "
                     "WHERE id=?", (panel_decision, json.dumps(panel), decision, sid))


def build_prompt(sp: dict, cfg: dict) -> str:
    from backend.options.spreads import is_debit, level_note, timing_index
    tfs = tfs_of(sp["variant"])
    plan = {k: sp.get(k) for k in ("symbol", "strategy", "expiry", "dte", "credit", "width", "lots", "lot_size",
                                   "regime", "direction", "invalid", "iv_pct", "vix", "spot", "signal_ts", "exit_by")}
    plan["legs"] = sp["legs"]
    plan["invalid_is_level_of"] = timing_index(sp["symbol"], cfg)
    if is_debit(sp["strategy"]):
        plan["debit"] = plan.pop("credit")
        d = cfg["debit"]
        exits = (f"take profit at +{d['take_profit_pct']}% of the debit, stop when it has lost {d['stop_pct']}%")
    else:
        exits = f"take profit at {cfg['take_profit_pct']}% of the credit, stop when it costs {cfg['stop_multiple']:g}× the credit"
    event = f"Event risk: {sp['event_note']} (opened at reduced size).\n" if sp.get("event_note") else ""
    return (
        "You review one index option spread for a SHADOW paper book (research only; nothing is placed or "
        "alerted). The rules already chose it; you can only approve or reject, not change it.\n"
        f"Entry: {tfs['regime']} regime = {sp['regime']}, {tfs['confirm']} confirmation and a {tfs['entry']} "
        "trigger agreed (iron condor: a range rejection). Exits on each 1H close: " + exits +
        f", or a 1H close beyond the invalidation level, or the regime turning against the trade; otherwise "
        f"the 15:15 1H close on {sp['exit_by']} (day before expiry).\n" + level_note(sp["symbol"], cfg) + event +
        f"Plan (live mids at {sp.get('signal_ts')}):\n{json.dumps(plan, indent=1)}\n"
        'Answer with JSON only: {"decision": "approve" | "reject", "confidence": 0-100, '
        '"reasons": [up to 3 short strings], "risks": [up to 2 short strings]}')


def _review_new(new: list[dict], today: date, cfg: dict, llm_call) -> list[dict]:
    """The best new candidate of the scan gets an AI review while the day's v2 budget lasts; the
    rest are tracked as not_sent. Never sends Telegram."""
    from backend.decision.config import get_config
    from backend.journal import panel as journal_panel
    from backend.options.spreads import is_debit
    if not new:
        return []
    rules_only = [c for c in new if (c["book"].startswith("v3") and not int(cfg["v3"].get("ai_reviews_per_day") or 0))
                  or (is_mr(c["variant"]) and not int(cfg["mean_reversion"].get("ai_reviews_per_day") or 0))]
    for c in rules_only:   # 4 Dec 2026: v3 is judged on its rules alone; 22 Dec 2026: the mean-reversion books too
        label = "mean reversion" if is_mr(c["variant"]) else "v3"
        _update(c["id"], "not_sent", {"evaluated_at": None, "skipped": f"{label}: rules only (no AI reviews)"}, None)
    new = [c for c in new if c not in rules_only]
    head = [{"id": c["id"], "decision": "not_sent", "reason": "rules only"} for c in rules_only]
    if not new:
        return head
    g = get_config().global_
    if llm_call is None and os.environ.get("TRADINGAGENTS_AI_PANEL", "").lower() == "off":
        return [{"id": c["id"], "decision": "shortlisted", "reason": "AI panel off (env)"} for c in new]

    def rank(c):
        r = c["credit"] / c["width"] if c.get("width") else 0
        return -(1 - r if is_debit(c["strategy"]) else r)
    new = sorted(new, key=rank)
    out = []
    for i, c in enumerate(new):
        if i > 0:
            _update(c["id"], "not_sent", {"evaluated_at": None, "skipped": "lower rank in the same scan"}, None)
            out.append({"id": c["id"], "decision": "not_sent"})
            continue
        if not g.ai_panel.enabled or evaluations_today(today) >= int(cfg["ai_reviews_per_day"]):
            why = "AI panel off" if not g.ai_panel.enabled else f"v2 AI budget used ({cfg['ai_reviews_per_day']} a day)"
            _update(c["id"], "not_sent", {"evaluated_at": None, "skipped": why}, None)
            out.append({"id": c["id"], "decision": "not_sent", "reason": why})
            continue
        # stamped on the scan's day (7 Dec 2026): the budget counts by ``today``, so a scan run for another
        # day (tests, a re-run) must not stamp the wall-clock date
        clock = datetime.now()
        now = (clock if clock.date() == today else datetime.combine(today, clock.time())).isoformat(timespec="seconds")
        try:
            text, model = (llm_call or journal_panel._default_llm_call)(build_prompt(c, cfg))
            verdict = journal_panel.parse_reply(text)
        except Exception as exc:
            _update(c["id"], "error", {"evaluated_at": now, "error": f"{type(exc).__name__}: {exc}"[:200]}, None)
            out.append({"id": c["id"], "decision": "error"})
            continue
        approved = verdict["decision"] == "approve" and verdict["confidence"] >= g.ai_panel.min_confidence
        _update(c["id"], verdict["decision"], {**verdict, "evaluated_at": now, "model": model},
                "approved" if approved else "rejected_panel")
        out.append({"id": c["id"], "decision": "approved" if approved else "rejected_panel"})
    return head + out


# --- live scan and follow ----------------------------------------------------------------------------

_last_scan: dict = {}


def source_bars(name: str, now: datetime, with_5m: bool) -> dict:
    from backend.marketdata.candles import get_candles
    from backend.marketdata.instruments import spot_instrument
    spot = spot_instrument(name)
    if not spot:
        return {"h1": [], "m15": [], "m5": []}
    tok = spot["instrument_token"]
    m15 = get_candles(tok, "15minute", limit=400)
    m5 = get_candles(tok, "5minute", limit=600) if with_5m else []
    if not m15 and m5:
        from backend.options.mtf_backtest import resample_15
        m15 = resample_15(m5)
    return {"h1": get_candles(tok, "60minute", limit=700), "m15": m15, "m5": m5}


def evaluate_now(variant: str, b: dict, now: datetime, cfg: dict) -> dict:
    if is_mr(variant):
        h1 = completed(b["h1"], "1h", now)
        ev = mr_evaluate(variant, h1, now, cfg)
        ev["last_regime_bar"] = ev["last_entry_bar"] = h1[-1]["ts"] if h1 else None
        return ev
    f = frames(b["h1"], b["m15"], b["m5"], variant)
    tfs = tfs_of(variant)
    reg = completed(f["regime"], tfs["regime"], now)
    con = completed(f["confirm"], tfs["confirm"], now)
    ent = completed(f["entry"], tfs["entry"], now)
    label = regime_now(reg, cfg, variant)
    ev = evaluate(variant, label, reg, con, ent, now, cfg)
    ev["last_regime_bar"] = reg[-1]["ts"] if reg else None
    ev["last_entry_bar"] = ent[-1]["ts"] if ent else None
    return ev


def alignment(now: datetime | None = None) -> dict:
    cfg = settings()
    now = now or datetime.now()
    out: dict = {}
    if not cfg["enabled"]:
        return {"enabled": False, "variants": {}}
    with_5m = any(base(v) == "1h" for v in cfg["variants"])
    cache = {src: source_bars(src, now, with_5m) for src in trend_sources()}
    for v in cfg["variants"]:
        out[v] = {}
        for symbol in cfg["symbols"]:
            src = cfg["regime_source"].get(symbol, symbol)
            ev = evaluate_now(v, cache[src], now, variant_cfg(v, cfg))
            ev["source"] = src
            out[v][symbol] = ev
    return {"enabled": True, "at": now.isoformat(timespec="minutes"), "variants": out}


def _lot_size(symbol: str, expiry: str, cfg: dict) -> int | None:
    from backend.marketdata.instruments import option_contracts
    for c in option_contracts(symbol, expiry):
        if c.get("lot_size"):
            return int(c["lot_size"])
    return cfg["lot_sizes"].get(symbol)


def scan(now: datetime | None = None, client=None, llm_call=None, manual: bool = False) -> dict:
    """After each completed entry bar: every (variant, index) without an open v2 spread is checked;
    a full agreement builds the spread from the live chain and records it in the shadow book."""
    from backend.marketdata.instruments import option_expiries
    from backend.options import spreads as live
    from backend.options import store
    from backend.system_state import is_paused

    ensure_table()
    cfg = settings()
    now = now or datetime.now()
    day, iso = now.date(), now.date().isoformat()
    if not cfg["enabled"]:
        return {"status": "skipped", "reason": "v2 spreads disabled in config"}
    if is_paused():
        return {"status": "skipped", "reason": "paused"}
    if manual and not live._nse_open(now):
        return {"status": "skipped", "reason": "NSE is closed — the v2 scan runs after each entry bar in market hours"}
    open_now = spreads("open")
    held = {(s["book"], s["symbol"]) for s in open_now}
    with_5m = any(base(v) == "1h" for v in cfg["variants"])
    bars = {src: source_bars(src, now, with_5m) for src in trend_sources()}
    results: dict = {}
    new: list[dict] = []
    chains: dict = {}
    regime_cache: dict = {}
    for v in cfg["variants"]:
        book = book_name(v)
        vcfg = variant_cfg(v, cfg)
        results[book] = {}
        for symbol in cfg["symbols"]:
            src = cfg["regime_source"].get(symbol, symbol)
            ev = evaluate_now(v, bars[src], now, vcfg)
            if (book, symbol) in held:
                results[book][symbol] = "spread already open"
                continue
            sig = ev.get("signal")
            if not sig:
                results[book][symbol] = ev.get("reason") or "no signal"
                continue
            daily_regime = None
            if spec(v).get("daily_veto"):
                daily_regime = live._regime_on(symbol, iso, cfg, regime_cache)
                veto = daily_veto_reason(daily_regime, sig["direction"], cfg)
                if veto:
                    results[book][symbol] = veto
                    continue
            res = _open(book, v, symbol, sig, ev["regime"], now, vcfg, client, chains, option_expiries, store,
                        daily_regime=daily_regime)
            if isinstance(res, str):
                results[book][symbol] = res
                if res.startswith("Kite:"):
                    _last_scan.update(at=now.isoformat(timespec="minutes"), results=results)
                    return {"status": "error", "reason": res, "results": results}
                continue
            client = res.pop("_client", client)
            new.append(res)
            held.add((book, symbol))
            results[book][symbol] = f"{res['strategy']} recorded (shadow)"
    reviews = _review_new(new, day, cfg, llm_call)
    _last_scan.update(at=now.isoformat(timespec="minutes"), results=results, manual=manual)
    return {"status": "ok", "at": now.isoformat(timespec="minutes"), "results": results,
            "new": [f"{c['book']} {c['symbol']}" for c in new], "reviews": reviews}


def _open(book: str, variant: str, symbol: str, sig: dict, label: str, now: datetime, cfg: dict, client,
          chains: dict, option_expiries, store, daily_regime: str | None = None) -> dict | str:
    from backend.options import spreads as live
    day, iso = now.date(), now.date().isoformat()
    with get_db() as conn:
        if conn.execute("SELECT 1 FROM option_spreads_shadow WHERE book=? AND symbol=? AND signal_ts=?",
                        (book, symbol, sig["signal_ts"])).fetchone():
            return "already recorded for this bar"
    eligible = eligible_expiries(day, option_expiries(symbol, day), cfg)
    if not eligible:
        return f"no expiry {cfg['min_dte']}–{cfg['max_dte']} trading days out"
    if client is None:
        try:
            from backend.brokers.kite import get_authenticated_client
            client = get_authenticated_client()
        except Exception as exc:
            return f"Kite: {type(exc).__name__}: {exc}"[:200]

    def chain_for(expiry):
        if (symbol, expiry) not in chains:
            chains[(symbol, expiry)] = live.live_chain(client, symbol, expiry, day, cfg)
        return chains[(symbol, expiry)]

    try:
        far = pick_expiry(eligible, debit=False)
        chain, spot, vix_live = chain_for(far)
        if not chain:
            return "no live quote for the index"
        vix = vix_live or store.vix_on(iso)
        iv_pct = live.iv_percentile(symbol, day, live.atm_iv(chain), cfg)
        if sig["direction"] == "range":
            strategy = "iron_condor"
        elif is_mr(variant):   # credit spreads only: the premium is the point of fading a stretch
            strategy = "bull_put" if sig["direction"] == "up" else "bear_call"
        else:
            strategy = choose_strategy(sig["direction"], iv_pct, vix, cfg)
        expiry = pick_expiry(eligible, live.is_debit(strategy))
        if expiry != far:
            chain, spot, _ = chain_for(expiry)
            if not chain:
                return "no live quote for the index"
    except Exception as exc:
        return f"live chain failed: {type(exc).__name__}"
    if vix is not None and vix > cfg["max_vix"]:
        return f"India VIX {vix:.1f} > {cfg['max_vix']:g}"
    extra: dict = {"daily_regime": daily_regime} if daily_regime else {}
    if sig.get("stretch_atr") is not None:
        extra["stretch_atr"] = sig["stretch_atr"]
    size_mult = 1.0
    if spec(variant).get("v3"):
        from backend.marketdata.candles import get_candles
        from backend.marketdata.instruments import spot_instrument
        on = filters_on(variant, cfg)
        src = cfg["regime_source"].get(symbol, symbol)
        try:
            inst = spot_instrument(src)
            daily = get_candles(inst["instrument_token"], "day", limit=60) if inst else []
        except Exception:
            daily = []
        daily = [b for b in daily if b["ts"][:10] < iso]
        far_iv = None
        if on.get("term"):
            nm = next_month_expiry(day, option_expiries(symbol, day), cfg["v3"])
            if nm:
                try:
                    far_iv = live.atm_iv(chain_for(nm)[0])
                except Exception:
                    far_iv = None
        try:
            hist = skew_history(symbol, day, cfg) if on.get("skew") and strategy == "iron_condor" else None
        except Exception:
            hist = None
        chk = v3_checks(variant, cfg, chain=chain, iv=live.atm_iv(chain), daily=daily, far_iv=far_iv,
                        skew_hist=hist, strategy=strategy)
        extra.update(chk["diag"])
        if not chk["ok"]:
            return chk["reason"]
        strategy, size_mult = chk["strategy"], chk["size_mult"]
        extra["weekend_entry"] = _before_break(day)
    blocked = live._blocked(day, expiry, now)
    event_note, size_cfg = None, cfg
    if size_mult != 1.0:
        size_cfg = {**cfg, "risk_per_trade_pct": cfg["risk_per_trade_pct"] * size_mult,
                    "max_loss_pct": cfg["max_loss_pct"] * size_mult}
        extra["size_mult"] = size_mult
    if blocked and blocked.startswith("event before expiry") and cfg.get("event_size_mult"):
        mult = float(cfg["event_size_mult"])
        event_note = f"{blocked[len('event before expiry: '):]} before expiry — {mult:g}× size"
        size_cfg = {**size_cfg, "risk_per_trade_pct": size_cfg["risk_per_trade_pct"] * mult,
                    "max_loss_pct": size_cfg["max_loss_pct"] * mult}
    elif blocked:
        return blocked
    built, why = build(chain, strategy, spot, cfg, strike_range(symbol, sig, spot, cfg))
    if not built:
        return why
    lot = _lot_size(symbol, expiry, cfg)
    if not lot:
        return "lot size unknown"
    lots, why = size(built, lot, size_cfg)
    if not lots:
        return why
    why = live.legs_liquid(built["legs"], chain, cfg)
    if why:
        return why
    c = {**built, "book": book, "variant": variant, "symbol": symbol, "signal_date": iso,
         "signal_ts": sig["signal_ts"], "expiry": expiry, "lot_size": lot, "lots": lots, "regime": label,
         "direction": sig["direction"], "setup": sig["kind"], "invalid": sig.get("invalid"), "iv_pct": iv_pct,
         "vix": round(vix, 2) if vix else None, "spot": spot, "dte": trading_days_to(day, expiry),
         "exit_by": live.last_trading_day_before(expiry), "event_note": event_note}
    with get_db() as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO option_spreads_shadow (book, variant, symbol, signal_date, signal_ts, expiry, "
            "strategy, legs, credit, width, lot_size, lots, regime, direction, setup, invalid, iv_pct, vix, spot, dte, "
            "exit_by, event_note, last_check_at, extra) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (book, variant, symbol, iso, c["signal_ts"], expiry, c["strategy"], json.dumps(c["legs"]), c["credit"],
             c["width"], lot, lots, label, c["direction"], c["setup"], json.dumps(c["invalid"]), iv_pct, c["vix"],
             spot, c["dte"], c["exit_by"], event_note, now.isoformat(timespec="seconds"),
             json.dumps(extra) if extra else None))
        if not cur.rowcount:
            return "already recorded for this bar"
        c["id"] = cur.lastrowid
    c["_client"] = client
    return c


def _before_break(day: date) -> bool:
    """True when the next calendar day is not a trading day (Friday, or before a holiday)."""
    from tradingagents.utils.market_calendar import is_trading_day
    return not is_trading_day(day + timedelta(days=1))


def _net(sp: dict, val: float, prices: dict | None, p: dict, cfg: dict) -> tuple[dict, dict]:
    """(result, extra): shadow results are stored after costs (the research cost model, as in the
    backtest): the mean-reversion books from the start, every book since 23 Dec 2026. Gross points and
    the cost are kept in ``extra``. Without exit prices per leg the legs are scaled to the exit value
    (only the small turnover charges depend on it)."""
    from backend.options import spreads as live
    from backend.options.spread_research import cost_points, settings as research_settings
    extra = dict(sp.get("extra") or {})
    if prices is None:
        k = val / sp["credit"] if sp.get("credit") else 1.0
        prices = {(leg["strike"], leg["type"]): (leg.get("price") or 0.0) * k for leg in sp["legs"]}
        extra["cost_estimated"] = True
    cost = cost_points(sp, prices, research_settings()["costs"])
    one_r = live.one_r_points(sp, cfg)
    net = p["pnl_points"] - cost
    res = {"pnl_points": round(net, 2), "pnl_r": round(net / one_r, 3) if one_r else 0.0,
           "pnl_inr": round(net * sp["lot_size"] * sp["lots"], 2)}
    return res, {**extra, "cost_points": cost, "gross_points": p["pnl_points"]}


def with_open_result(rows: list[dict]) -> list[dict]:
    """Open research spreads with their result at the last check, after costs (as if closed there):
    ``open_r`` / ``open_inr``, None before the first check. Display only, nothing is stored."""
    from backend.options import spreads as live
    cfg, out = settings(), []
    for sp in rows:
        val, res = sp.get("last_value"), {}
        if val is not None and sp.get("credit") and sp.get("lots"):
            res, _ = _net(sp, val, None, live.pnl(sp, val, cfg), cfg)
        out.append({**sp, "open_r": res.get("pnl_r"), "open_inr": res.get("pnl_inr")})
    return out


def restate_after_costs() -> int:
    """Closed shadow spreads stored before costs (until 23 Dec 2026) → after costs, once each."""
    cfg, done = settings(), 0
    for sp in spreads("closed"):
        if "cost_points" in (sp.get("extra") or {}) or sp.get("pnl_points") is None or sp.get("exit_value") is None:
            continue
        res, extra = _net(sp, sp["exit_value"], None, {"pnl_points": sp["pnl_points"]}, cfg)
        with get_db() as conn:
            conn.execute("UPDATE option_spreads_shadow SET pnl_points=?, pnl_r=?, pnl_inr=?, extra=? WHERE id=?",
                         (res["pnl_points"], res["pnl_r"], res["pnl_inr"], json.dumps(extra), sp["id"]))
        done += 1
    return done


def close_retired_books(now: datetime | None = None) -> list[dict]:
    """Close open shadow spreads of books taken out of ``v2.variants`` / ``v3`` (22 Dec 2026:
    the 2h and v3 books) at their last checked value (``exit_reason: retired``). Closed is final."""
    from backend.options import spreads as live
    ensure_table()
    cfg = settings()
    now = now or datetime.now()
    on = {book_name(v) for v in cfg["variants"]} if cfg["enabled"] else set()
    closed = []
    for sp in spreads("open"):
        if sp["book"] in on:
            continue
        val = sp.get("last_value")
        if val is None:
            val = sp.get("credit")
        p = live.pnl(sp, val, cfg) if val is not None else {"pnl_points": 0.0, "pnl_r": 0.0, "pnl_inr": 0.0}
        extra = sp.get("extra")
        if val is not None:
            p, extra = _net(sp, val, None, p, cfg)
        with get_db() as conn:
            conn.execute("UPDATE option_spreads_shadow SET status='closed', exit_date=?, exit_value=?, exit_reason='retired', "
                         "pnl_points=?, pnl_r=?, pnl_inr=?, last_check_at=?, extra=? WHERE id=? AND status='open'",
                         (now.date().isoformat(), val, p["pnl_points"], p["pnl_r"], p["pnl_inr"],
                          now.isoformat(timespec="seconds"), json.dumps(extra) if extra else None, sp["id"]))
        closed.append({"book": sp["book"], "symbol": sp["symbol"], "reason": "retired"})
    return closed


def follow(now: datetime | None = None, client=None) -> dict:
    """On each 1H close: value every open v2 spread from live quotes and close it on take profit /
    stop, the 1H close beyond the invalidation level, the regime turning against it, or the 15:15
    1H close on the exit day."""
    from backend.options import spreads as live
    from backend.options.spread_mtf import invalidated
    from backend.system_state import is_paused

    ensure_table()
    cfg = settings()
    now = now or datetime.now()
    iso = now.date().isoformat()
    restate_after_costs()
    retired = close_retired_books(now)   # 22 Dec 2026: books switched off close at their last value
    if not cfg["enabled"]:
        return {"status": "skipped", "reason": "v2 spreads disabled", **({"retired": retired} if retired else {})}
    if is_paused():
        return {"status": "skipped", "reason": "paused"}
    open_sp = spreads("open")
    if not open_sp:
        return {"status": "ok", "followed": 0, "closed": []}
    if client is None:
        try:
            from backend.brokers.kite import get_authenticated_client
            client = get_authenticated_client()
        except Exception as exc:
            return {"status": "error", "reason": f"Kite: {type(exc).__name__}: {exc}"[:200]}
    keys = {sp["id"]: live._leg_keys(sp) for sp in open_sp}
    try:
        quotes = client.quote(sorted({k for m in keys.values() for k in m.values()})) or {}
    except Exception as exc:
        return {"status": "error", "reason": f"quote failed: {type(exc).__name__}"}
    cache: dict = {}
    exit_time = time(15, 15)
    closed, followed = [], 0
    for sp in open_sp:
        prices = {lk: m for lk, key in keys[sp["id"]].items()
                  if (m := live._mid(quotes.get(key) or {})[0]) is not None}
        val = live.value(sp["legs"], prices, live.is_debit(sp["strategy"]))
        if val is None:
            continue
        followed += 1
        src = cfg["regime_source"].get(sp["symbol"], sp["symbol"])
        if src not in cache:
            cache[src] = source_bars(src, now, any(base(v) == "1h" for v in cfg["variants"]))
        b = cache[src]
        h1 = completed(b["h1"], "1h", now)
        close_1h = h1[-1]["close"] if h1 and h1[-1]["ts"][:10] == iso else None
        last_day = sp["exit_by"] if now.time() >= exit_time else "9999-12-31"
        reason = live.exit_check(sp, val, iso, last_day, cfg)
        if not reason and invalidated(sp.get("invalid"), sp.get("direction"), close_1h):
            reason = "invalidated"
        same_day_v3 = sp["book"].startswith("v3") and sp["signal_date"] == iso
        mr_flip = bool(cfg["mean_reversion"].get("regime_flip_exit")) if is_mr(sp["variant"]) else True
        if not reason and cfg["regime_flip_exit"] and not same_day_v3 and mr_flip:   # v3: held overnight
            f = frames(b["h1"], b["m15"], b["m5"], sp["variant"])
            label = regime_now(completed(f["regime"], tfs_of(sp["variant"])["regime"], now), cfg, sp["variant"])
            if regime_flipped(label, sp["direction"]):
                reason = "regime_flip"
        with get_db() as conn:
            if reason:
                p, extra = _net(sp, val, prices, live.pnl(sp, val, cfg), cfg)
                conn.execute("UPDATE option_spreads_shadow SET status='closed', last_value=?, exit_date=?, exit_value=?, "
                             "exit_reason=?, pnl_points=?, pnl_r=?, pnl_inr=?, last_check_at=?, extra=? WHERE id=?",
                             (round(val, 2), iso, round(val, 2), reason, p["pnl_points"], p["pnl_r"], p["pnl_inr"],
                              now.isoformat(timespec="seconds"), json.dumps(extra) if extra else None, sp["id"]))
                closed.append({"book": sp["book"], "symbol": sp["symbol"], "reason": reason})
            else:
                conn.execute("UPDATE option_spreads_shadow SET last_value=?, last_check_at=? WHERE id=?",
                             (round(val, 2), now.isoformat(timespec="seconds"), sp["id"]))
    return {"status": "ok", "followed": followed, "closed": closed}


def last_scan() -> dict:
    return dict(_last_scan)


# --- backtest ----------------------------------------------------------------------------------------

_bt = {"status": "idle", "progress": None, "result": None, "error": None}
_bt_lock = threading.Lock()


class _View:
    def __init__(self, bars: list[dict], tf: str):
        self.bars, self.ends = bars, [bar_end(b, tf) for b in bars]

    def upto(self, now: datetime, keep: int) -> list[dict]:
        k = bisect.bisect_right(self.ends, now)
        return self.bars[max(0, k - keep):k]


def _history(name: str) -> dict:
    from backend.marketdata.candles import get_candles
    from backend.marketdata.instruments import spot_instrument
    from backend.options.mtf_backtest import resample_15
    inst = spot_instrument(name)
    if not inst:
        return {"h1": [], "m15": [], "m5": [], "daily": []}
    tok = inst["instrument_token"]
    m5 = get_candles(tok, "5minute")
    m15 = get_candles(tok, "15minute")
    if m5 and (not m15 or m5[0]["ts"] < m15[0]["ts"]):
        m15 = resample_15(m5)
    return {"h1": get_candles(tok, "60minute"), "m15": m15, "m5": m5, "daily": get_candles(tok, "day")}


def backtest(start: date, end: date, variants: list[str] | None = None, split_date: date | None = None,
             symbols: list[str] | None = None, progress: Callable[[str], None] | None = None,
             data: dict | None = None, cfg: dict | None = None, min_credit_ratio_single: float | None = None,
             repair_prices: bool = True, full_trades: bool = False) -> dict:
    """Replay both variants bar by bar on stored index bars; price on the signal day's end-of-day
    chain with the v2 construction rules; follow on daily closes (take profit / stop, with the
    overnight-gap model for credit spreads), on that day's 1H closes (invalidation) and regime-bar
    closes (regime flip), exiting at the day's close value."""
    from backend.options import spreads as live
    from backend.options import store
    from backend.options.spread_mtf import invalidated
    from backend.options.spread_research import cost_points, settings as research_settings
    from tradingagents.utils.market_calendar import is_trading_day

    cfg = cfg or settings()
    from backend.signals.regime import current_regime
    cfg = {**cfg, "nearest_wing": repair_prices}
    if min_credit_ratio_single is not None:
        cfg["min_credit_ratio_single"] = float(min_credit_ratio_single)
    if repair_prices:
        from backend.decision.config import get_config as _get_config
        store = _RepairedStore(store, _get_config().global_.option_data.risk_free_rate)
    # 22 Dec 2026: the mean-reversion books are recorded live only (no backtest, the owner's choice)
    variants = [v for v in (variants or cfg["variants"]) if spec(v) and not is_mr(v)]
    symbols = symbols or list(cfg["symbols"])
    costs = research_settings()["costs"]
    srcs = {s: cfg["regime_source"].get(s, s) for s in symbols}
    data = data or {src: _history(src) for src in set(srcs.values())}
    results = []
    daily_regime_cache: dict = {}

    def daily_regime_before(src: str, iso: str) -> str:
        """The daily engine regime from completed daily bars before ``iso`` (point in time)."""
        key = (src, iso)
        if key not in daily_regime_cache:
            bars = [b for b in data[src]["daily"] if b["ts"][:10] < iso][-300:]
            daily_regime_cache[key] = current_regime(bars)["regime"] if bars else "UNSTABLE"
        return daily_regime_cache[key]

    for vi, v in enumerate(variants):
        tfs = tfs_of(v)
        vcfg = variant_cfg(v, cfg)
        vspec = spec(v)
        trades, skipped, signals = [], defaultdict(int), 0
        for symbol in symbols:
            src = srcs[symbol]
            d_ = data[src]
            f = frames(d_["h1"], d_["m15"], d_["m5"], v)
            if not f["entry"]:
                skipped[f"{symbol}: no {tfs['entry']} history"] += 1
                continue
            reg_view, con_view, ent_view = (_View(f["regime"], tfs["regime"]), _View(f["confirm"], tfs["confirm"]),
                                            _View(f["entry"], tfs["entry"]))
            labels = confirmed_labels(regime_labels(f["regime"], cfg["regime"]), confirm_k(v, cfg))
            h1_by_day = defaultdict(list)
            for b in d_["h1"]:
                h1_by_day[b["ts"][:10]].append(b)
            daily = {b["ts"][:10]: b for b in d_["daily"]}
            daily_days = sorted(daily)
            reg_by_day = defaultdict(list)
            for i, b in enumerate(f["regime"]):
                reg_by_day[b["ts"][:10]].append(labels[i])
            book = None
            d = max(start, date.fromisoformat(f["entry"][0]["ts"][:10]))
            while d <= end:
                iso = d.isoformat()
                if not is_trading_day(d):
                    d += timedelta(days=1)
                    continue
                if progress:
                    progress(f"{v} · {symbol} · {iso} ({vi + 1}/{len(variants)})")
                if book and iso > book["signal_date"]:
                    chain = store.chain(symbol, iso, book["expiry"])
                    prices = live._prices(chain)
                    reason, val = None, None
                    bar, k = daily.get(iso), bisect.bisect_left(daily_days, iso)
                    prev = daily.get(daily_days[k - 1]) if k > 0 else None
                    if bar and prev and book.get("last_spot"):
                        spot_open = book["last_spot"] * bar["open"] / prev["close"]
                        gv = gap_exit_value(book, spot_open, cfg)
                        if gv is not None:
                            reason, val = "gap_stop", gv
                    if not reason:
                        val = live.value(book["legs"], prices, live.is_debit(book["strategy"]))
                        reason = live.exit_check(book, val, iso, book["exit_by"], cfg)
                        if not reason and val is not None and any(
                                invalidated(book["invalid"], book["direction"], b["close"]) for b in h1_by_day[iso]):
                            reason = "invalidated"
                        if not reason and val is not None and cfg["regime_flip_exit"] and any(
                                regime_flipped(lab, book["direction"]) for lab in reg_by_day[iso]):
                            reason = "regime_flip"
                    if reason and val is not None:
                        cost = cost_points(book, prices or None, costs)
                        res = live.pnl(book, val, cfg)
                        one_r = live.one_r_points(book, cfg)
                        net = res["pnl_points"] - cost
                        trades.append({**book, "exit_date": iso, "exit_value": round(val, 2), "exit_reason": reason,
                                       "pnl_points": round(net, 2), "pnl_r": round(net / one_r, 3) if one_r else 0.0,
                                       "pnl_inr": round(net * book["lot_size"] * book["lots"], 0)})
                        book = None
                    elif chain:
                        book["last_spot"] = next((r.get("underlying") for r in chain if r.get("underlying")),
                                                 book.get("last_spot"))
                if book:
                    d += timedelta(days=1)
                    continue
                lo = bisect.bisect_left(ent_view.ends, datetime.combine(d, time(0, 0)))
                hi = bisect.bisect_right(ent_view.ends, datetime.combine(d, time(23, 59)))
                fired = None
                for kk in range(lo, hi):
                    now = ent_view.ends[kk] + timedelta(minutes=1)
                    reg = reg_view.upto(now, 400)
                    if not reg:
                        continue
                    label = labels[bisect.bisect_right(reg_view.ends, now) - 1]
                    if label not in TREND + ("RANGE",):
                        continue
                    ev = evaluate(v, label, reg, con_view.upto(now, 300), ent_view.upto(now, 200), now, vcfg)
                    if ev.get("signal"):
                        fired, fired_label = ev["signal"], label
                        break
                if not fired:
                    d += timedelta(days=1)
                    continue
                signals += 1
                daily_regime = None
                if vspec.get("daily_veto"):
                    daily_regime = daily_regime_before(src, iso)
                    veto = daily_veto_reason(daily_regime, fired["direction"], cfg)
                    if veto:
                        skipped[_strip_numbers(veto)] += 1
                        d += timedelta(days=1)
                        continue
                c = _backtest_candidate(symbol, d, fired, fired_label, vcfg, store, live, variant=v,
                                        daily=[b for b in d_["daily"] if b["ts"][:10] < iso][-60:],
                                        daily_regime=daily_regime, ref_close=(daily.get(iso) or {}).get("close"))
                if isinstance(c, str):
                    skipped[skip_reason(c)] += 1
                else:
                    book = c
                d += timedelta(days=1)
            if book:
                skipped["still open at the end"] += 1
        results.append({"variant": v, "signals": signals, "trades": trades, "skipped": dict(skipped)})

    def stats(rows):
        s = live._stats(rows)
        if not rows:
            return s
        gains = sum(x["pnl_r"] for x in rows if x["pnl_r"] > 0)
        losses = -sum(x["pnl_r"] for x in rows if x["pnl_r"] < 0)
        return {**s, "profit_factor": round(gains / losses, 2) if losses else None,
                "total_inr": round(sum(x["pnl_inr"] for x in rows), 0)}

    rows = []
    for r in results:
        t = r["trades"]
        row = {"variant": r["variant"], "book": book_name(r["variant"]), "label": variant_label(r["variant"]),
               "signal_days": r["signals"], "all": stats(t),
               "by_spread_type": {k: stats([x for x in t if (x["strategy"] == "iron_condor") == (k == "condor")])
                                  for k in ("condor", "directional")},
               "pricing": pricing_counts(t),
               "by_symbol": {s: stats([x for x in t if x["symbol"] == s]) for s in symbols},
               "by_strategy": {s: stats([x for x in t if x["strategy"] == s]) for s in sorted({x["strategy"] for x in t})},
               "by_regime": {s: stats([x for x in t if x["regime"] == s]) for s in sorted({x["regime"] for x in t})},
               "by_exit": {s: stats([x for x in t if x["exit_reason"] == s]) for s in sorted({x["exit_reason"] for x in t})},
               "skipped": dict(sorted(r["skipped"].items(), key=lambda kv: -kv[1])),
               "trades": [{k: x.get(k) for k in ("symbol", "signal_ts", "strategy", "regime", "dte", "credit", "width",
                                                 "exit_date", "exit_reason", "pnl_r", "pnl_inr", "daily_regime",
                                                 "iv_rv", "size_mult")} for x in t][(0 if full_trades else -80):]}
        if split_date:
            cut = split_date.isoformat()
            row["by_period"] = {"train": stats([x for x in t if x["signal_date"] < cut]),
                                "test": stats([x for x in t if x["signal_date"] >= cut])}
        rows.append(row)
    coverage = {src: {k: (d_[k][0]["ts"][:10] if d_[k] else None) for k in ("h1", "m15", "m5", "daily")}
                for src, d_ in data.items()}
    v3_rows = [r for r in rows if r["variant"].startswith("v3")]
    ablation = ([{"variant": r["variant"], "label": r["label"], **{k: r["all"].get(k) for k in
                  ("trades", "win_rate", "avg_r", "total_r", "profit_factor", "max_drawdown_r", "total_inr")},
                  "test": (r.get("by_period") or {}).get("test")} for r in rows
                 if r["variant"] in ("2h", "2h_daily") or r["variant"].startswith("v3")] if v3_rows else None)
    return {"status": "ok", "start": start.isoformat(), "end": end.isoformat(),
            "split_date": split_date.isoformat() if split_date else None, "coverage": coverage, "variants": rows,
            "ablation": ablation,
            "settings": {"min_credit_ratio_single": cfg["min_credit_ratio_single"], "repair_prices": repair_prices},
            "limitations": [
                ("Prices repaired (backtest only): untraded strikes use their settlement price, strikes with no "
                 "price get a Black-76 price from the nearest strikes' IV, and the wing is the nearest listed strike "
                 "to the target width (the width is the real distance). Each book's 'pricing' counts the trades "
                 "that needed a settlement or model price." if repair_prices else
                 "Prices as stored: a strike that did not trade can carry an old price or none."),
                "Entries are priced on the signal day's closing option prices (no intraday chains are stored); no "
                "bid-ask check.",
                "Take profit and stop are checked on daily closes; invalidation on that day's 1H closes and the regime "
                "flip on that day's regime bars, exiting at the day's close value.",
                "Overnight gaps (credit spreads only): when the index opens where the spread's intrinsic value is "
                "already past the stop, the exit is at that value instead of the stop. SENSEX's open is NIFTY's gap "
                "applied to SENSEX's previous close.",
                "The 1h variant needs 5-minute history (from the NIFTY options history download); days without it "
                "can't signal — see coverage.",
                "SENSEX is timed on NIFTY's bars (as live). Costs: the research cost model.",
                "Daily veto: the index's daily engine regime from daily bars before the signal day.",
                "v3: realised volatility from the stored daily closes; the term filter needs a stored chain of an "
                "expiry ≥ term_min_days out (skipped as 'term structure unknown' otherwise); the skew percentile "
                "needs skew_min_history stored days (until then no condor is swapped). Late-window entries are "
                "priced at that day's close, which is close to their real time."]}


def pricing_counts(trades: Sequence[dict]) -> dict:
    """How the entry legs of a book's trades were priced: all traded, some at settlement, some by model."""
    out = {"all_traded": 0, "with_settle_leg": 0, "with_model_leg": 0}
    for t in trades:
        how = {l.get("priced_by") for l in t.get("legs") or []}
        if "model" in how:
            out["with_model_leg"] += 1
        elif "settle" in how:
            out["with_settle_leg"] += 1
        else:
            out["all_traded"] += 1
    return out


def variant_label(variant: str) -> str:
    sp = spec(variant)
    if is_mr(variant):
        return "1H mean reversion" + (" + %B" if sp.get("pct_b") else "")
    out = " → ".join(tfs_of(variant).values())
    if sp.get("daily_veto"):
        out += " + daily veto"
    if variant == "v3":
        out += " + v3"
    elif sp.get("v3"):
        out += f" + v3 {next(iter(sp['v3']))} only"
    if variant == "v3":
        on = ", ".join(settings()["v3"].get("filters") or []) or "no filters"
        out += f" ({on})"
    return out


def skip_reason(reason: str) -> str:
    """Group a rejected candidate's reason for the backtest's skip list, keeping *why* (4 Dec 2026: the
    list showed only "bear_call (28)"). A credit below the minimum is bucketed by its credit ÷ width,
    so the page shows how many a lower minimum would have let through."""
    import re
    strat, _, why = reason.partition(": ")
    if not why:
        return _strip_numbers(reason)
    m = re.match(r"credit ([\d.]+) < ([\d.]+) × width ([\d.]+)", why)
    if m:
        ratio = float(m.group(1)) / float(m.group(3)) if float(m.group(3)) else 0.0
        band = ("12–15%" if ratio >= 0.12 else "10–12%" if ratio >= 0.10 else "8–10%" if ratio >= 0.08
                else "below 8%")
        return f"{strat}: credit {band} of width (minimum {100 * float(m.group(2)):.0f}%)"
    return f"{strat}: {_strip_numbers(why)}"


def _strip_numbers(text: str) -> str:
    import re
    return re.sub(r"\d+(\.\d+)?", "#", text)


def _backtest_candidate(symbol: str, d: date, sig: dict, label: str, cfg: dict, store, live,
                        variant: str = "2h", daily: Sequence[dict] | None = None,
                        daily_regime: str | None = None, ref_close: float | None = None) -> dict | str:
    """``ref_close``: the timing index's close of the day, matching the end-of-day chain's spot."""
    iso = d.isoformat()
    exps = store.expiries(symbol, iso)
    eligible = eligible_expiries(d, exps, cfg)
    if not eligible:
        return "no expiry in the window" if exps else "no option file that day"
    far = pick_expiry(eligible, debit=False)
    chain = store.chain(symbol, iso, far)
    vix = store.vix_on(iso)
    iv_pct = live.iv_percentile(symbol, d, live.atm_iv(chain), cfg)
    if sig["direction"] == "range":
        strategy = "iron_condor"
    else:
        strategy = choose_strategy(sig["direction"], iv_pct, vix, cfg)
    expiry = pick_expiry(eligible, live.is_debit(strategy))
    if expiry != far:
        chain = store.chain(symbol, iso, expiry)
    spot = next((r.get("underlying") for r in chain if r.get("underlying")), None) or \
        next((r.get("forward") for r in chain if r.get("forward")), None)
    if not chain or not spot:
        return "no chain or spot"
    if vix is not None and vix > cfg["max_vix"]:
        return f"India VIX above {cfg['max_vix']:g}"
    extra: dict = {"daily_regime": daily_regime}
    size_cfg = cfg
    on = filters_on(variant, cfg) if spec(variant).get("v3") else {}
    if spec(variant).get("v3"):
        far_iv = None
        if on.get("term"):
            nm = next_month_expiry(d, exps, cfg["v3"])
            far_iv = live.atm_iv(store.chain(symbol, iso, nm)) if nm else None
        chk = v3_checks(variant, cfg, chain=chain, iv=live.atm_iv(chain), daily=daily or [], far_iv=far_iv,
                        skew_hist=skew_history(symbol, d, cfg) if on.get("skew") and strategy == "iron_condor" else None,
                        strategy=strategy)
        extra.update(chk["diag"])
        if not chk["ok"]:
            return chk["reason"]
        if chk["strategy"] != strategy:
            strategy = chk["strategy"]
            new_exp = pick_expiry(eligible, live.is_debit(strategy))
            if new_exp != expiry:
                expiry, chain = new_exp, store.chain(symbol, iso, new_exp)
        if chk["size_mult"] != 1.0:
            size_cfg = {**cfg, "risk_per_trade_pct": cfg["risk_per_trade_pct"] * chk["size_mult"],
                        "max_loss_pct": cfg["max_loss_pct"] * chk["size_mult"]}
        extra["size_mult"] = chk["size_mult"]
    blocked = live._blocked(d, expiry)
    if blocked and blocked.startswith("event before expiry") and cfg.get("event_size_mult"):
        mult = float(cfg["event_size_mult"])
        size_cfg = {**size_cfg, "risk_per_trade_pct": size_cfg["risk_per_trade_pct"] * mult,
                    "max_loss_pct": size_cfg["max_loss_pct"] * mult}
    elif blocked:
        return blocked
    built, why = build(chain, strategy, spot, cfg, strike_range(symbol, sig, spot, cfg, ref_close))
    if not built:
        return f"{strategy}: {why}"
    lot = next((int(r["lot_size"]) for r in chain if r.get("lot_size")), None) or cfg["lot_sizes"].get(symbol)
    lots, why = size(built, lot, size_cfg)
    if not lots:
        return why
    return {**built, "symbol": symbol, "signal_date": iso, "signal_ts": sig["signal_ts"], "expiry": expiry,
            "lot_size": lot, "lots": lots, "regime": label, "direction": sig["direction"],
            "invalid": sig.get("invalid"), "iv_pct": iv_pct, "vix": vix, "dte": trading_days_to(d, expiry),
            "exit_by": live.last_trading_day_before(expiry), "last_spot": spot, **extra}


def backtest_status() -> dict:
    with _bt_lock:
        return dict(_bt)


ABLATION = ["2h", "2h_daily", "v3_premium", "v3_term", "v3_late", "v3_skew", "v3_size", "v3"]


def start_backtest(start: date, end: date, variants: list[str] | None, split_date: date | None,
                   ablation: bool = False, min_credit_ratio_single: float | None = None,
                   repair_prices: bool = True) -> dict:
    if ablation:
        variants = list(dict.fromkeys((variants or []) + ABLATION))
    with _bt_lock:
        if _bt["status"] == "running":
            return {"status": "busy"}
        _bt.update(status="running", progress="starting", result=None, error=None)

    def progress(msg: str) -> None:
        with _bt_lock:
            _bt["progress"] = msg

    def body() -> None:
        try:
            res = backtest(start, end, variants, split_date, progress=progress,
                           min_credit_ratio_single=min_credit_ratio_single, repair_prices=repair_prices)
            with _bt_lock:
                _bt.update(status="done", result=res, progress=None)
        except Exception as exc:
            log.exception("v2 spread backtest failed")
            with _bt_lock:
                _bt.update(status="error", error=f"{type(exc).__name__}: {exc}", progress=None)

    threading.Thread(target=body, name="spread-v2-backtest", daemon=True).start()
    return {"status": "started"}
