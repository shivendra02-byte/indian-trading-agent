"""Dip in a winner — cash swing buying on NIFTY 500 + F&O stocks, long only, daily bars (live).

Asked 8 Dec 2026 ("for the cash scanner find something other than the 52-week high"). Buy a short
pullback in a stock that is already a 12-month winner and stronger than NIFTY: the momentum effect
(Jegadeesh & Titman 1993; in India, Sehgal & Jain 2011 and the NSE momentum indices) supplies the
drift, and the short-term reversal inside that trend (a dip to the 20-day average) gives a better
entry and a tight stop. All numbers come from ``instruments.winner_dip`` in
config/decision_engine.yaml.

* **Winner**: 12-1 momentum (close ``skip_days`` ago ÷ close ``mom_days`` ago − 1) ≥
  ``min_momentum_pct``; stronger than NIFTY by ≥ ``min_rs_pct`` over ``rs_days``.
* **Trend**: close > SMA``sma_slow`` and SMA``sma_fast`` > SMA``sma_slow``.
* **Dip**: in the last ``dip_bars`` bars before the signal bar, a low reached the EMA``ema_dip``
  (within ``touch_atr`` ATR above it), the dip low is at least ``min_depth_atr`` ATR under the
  highest high of the ``high_lookback`` bars before it, and no close in the dip fell below the
  SMA``sma_fast`` (``hold_sma_fast``).
* **Trigger**: the signal bar closes above the previous bar's high — the first such close since
  the dip low.
* **Trade**: limit at the signal close next session; stop under the dip low − ``stop_buffer_atr``
  ATR (at least ``min_stop_atr``, rejected over ``max_stop_atr`` ATR or ``max_stop_pct``); target
  ``target_r`` R; then the book's breakeven / trailing exit; safety exit after
  ``max_hold_trading_days``.
* **Score** (0–100): momentum 25, strength vs NIFTY 20, dip quality 20, trigger close 15,
  trigger volume 20.

``candidate()`` is pure (backtests use ``find_all()``, which computes the indicators once);
``run_scan()`` is the daily scan through ``daily_cash_scan.run_daily_scan``.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Callable, Sequence

from backend.decision.config import get_config, instrument_or_live
from backend.signals.high52 import _rs_pct
from backend.signals.indicators import atr as atr_series, ema, sma
from backend.signals.setups import stage

SEGMENT = "winner_dip"
SETUP = "winner_dip"


def settings() -> dict:
    inst = instrument_or_live(SEGMENT)
    x = inst.model_extra or {}
    g = lambda k, d: float(x.get(k, d))  # noqa: E731
    return {
        "inst": inst, "enabled": inst.enabled, "hold_days": inst.hold_trading_days or 10,
        "shortlist": inst.shortlist_per_scan, "min_bars": inst.min_primary_bars,
        "mom_days": int(g("mom_days", 252)), "skip_days": int(g("skip_days", 21)),
        "min_momentum": g("min_momentum_pct", 20) / 100, "rs_days": int(g("rs_days", 126)),
        "min_rs_pct": g("min_rs_pct", 10.0), "sma_fast": int(g("sma_fast", 50)), "sma_slow": int(g("sma_slow", 200)),
        "ema_dip": int(g("ema_dip", 20)), "dip_bars": int(g("dip_bars", 5)), "touch_atr": g("touch_atr", 0.25),
        "high_lookback": int(g("high_lookback", 20)), "min_depth_atr": g("min_depth_atr", 1.0),
        "hold_sma_fast": bool(x.get("hold_sma_fast", True)),
        "stop_buffer_atr": g("stop_buffer_atr", 0.25), "min_stop_atr": g("min_stop_atr", 1.0),
        "max_stop_atr": g("max_stop_atr", 3.0), "max_stop_pct": g("max_stop_pct", 8) / 100,
        "target_r": g("target_r", 2.5), "volume_avg_days": int(g("volume_avg_days", 20)),
        "min_turnover": g("min_turnover_cr", 50) * 1e7, "event_block_days": int(g("event_block_days", 5)),
        "event_block": bool(x.get("event_block", False)),
        "entry_window": x.get("entry_window", ["09:15", "15:15"]),
        # Experiments (9 Dec 2026; all off live — see config/experiments/winner_dip_*.yaml):
        "nifty_filter": x.get("nifty_filter") or None,        # {mode: sma200_rising | regime, ...}
        "entry": x.get("entry", "limit_close"),              # limit_close | buy_stop (above the signal bar's high)
        "buy_stop_buffer_atr": g("buy_stop_buffer_atr", 0.0),
        "exit_ema": int(x["exit_ema"]) if x.get("exit_ema") else None,   # close below EMA(n) = exit (backtest)
        "max_dip_volume_ratio": float(x["max_dip_volume_ratio"]) if x.get("max_dip_volume_ratio") else None,
        "dryup_avg_days": int(g("dryup_avg_days", 50)),
        # 9 Dec 2026 (AI rejections of NYKAA / RADICO: "range-bound for a month, not a dip in an uptrend"):
        # the 20-day average must have risen at least min_ema_rise_atr ATR over ema_rise_bars bars up to the dip
        "ema_rise_bars": int(x["ema_rise_bars"]) if x.get("ema_rise_bars") else None,
        "min_ema_rise_atr": g("min_ema_rise_atr", 0.0),
    }


# --- NIFTY filter (experiment) ------------------------------------------------------------------

_GATE_CACHE: dict = {}


def nifty_gate(nifty: Sequence[dict] | None, f: dict | None) -> dict[str, str | None]:
    """date → None (buys allowed) or the reason they are not, from NIFTY's bars up to that date.
    ``sma200_rising``: close above the ``sma_days`` (200) SMA and that SMA higher than ``slope_days``
    (20) bars ago. ``regime``: the engine's daily regime (with its instability check) not in ``block``."""
    if not f or not nifty:
        return {}
    key = (id(nifty), len(nifty), nifty[-1]["ts"], repr(sorted(f.items())))
    if key in _GATE_CACHE:
        return _GATE_CACHE[key]
    out: dict[str, str | None] = {}
    if f.get("mode") == "sma200_rising":
        n, k = int(f.get("sma_days", 200)), int(f.get("slope_days", 20))
        closes = [b["close"] for b in nifty]
        sm = sma(closes, n)
        for i, b in enumerate(nifty):
            if sm[i] is None or i < k or sm[i - k] is None:
                out[b["ts"][:10]] = "NIFTY: not enough history for the 200-day average"
            elif closes[i] <= sm[i]:
                out[b["ts"][:10]] = f"NIFTY below its {n}-day average"
            elif sm[i] <= sm[i - k]:
                out[b["ts"][:10]] = f"NIFTY's {n}-day average not rising"
            else:
                out[b["ts"][:10]] = None
    elif f.get("mode") == "regime":
        from backend.signals.regime import label_series, regime_at
        block = set(f.get("block") or ["STRONG_DOWN", "MODERATE_DOWN", "UNSTABLE"])
        labels = label_series(nifty)
        for i, b in enumerate(nifty):
            reg = regime_at(labels, i)
            out[b["ts"][:10]] = f"NIFTY regime {reg}" if reg in block else None
    else:
        raise ValueError(f"unknown nifty_filter mode {f.get('mode')!r}")
    if len(_GATE_CACHE) > 8:
        _GATE_CACHE.clear()
    _GATE_CACHE[key] = out
    return out


def series(bars: Sequence[dict], cfg: dict) -> dict:
    """Indicators over the whole list, computed once (each value uses only bars up to its index)."""
    closes = [b["close"] for b in bars]
    return {"close": closes, "sma_fast": sma(closes, cfg["sma_fast"]), "sma_slow": sma(closes, cfg["sma_slow"]),
            "ema": ema(closes, cfg["ema_dip"]), "atr": atr_series(list(bars), 14),
            "volume": [b.get("volume") or 0 for b in bars]}


def need_bars(cfg: dict) -> int:
    return max(cfg["mom_days"], cfg["sma_slow"], cfg["high_lookback"] + cfg["dip_bars"]) + 2


def detect_at(bars: Sequence[dict], s: dict, t: int, cfg: dict, nifty: Sequence[dict] | None = None) -> dict:
    """A dip-in-a-winner buy on bar ``t``, or why not (uses bars up to ``t`` only)."""
    need = need_bars(cfg)
    if t + 1 < need:
        return {"found": False, "reason": f"only {t + 1} daily bars (need {need})"}
    c = s["close"]
    if not bars[t]["close"] > bars[t - 1]["high"]:
        return {"found": False, "reason": "no close above the previous bar's high"}
    if cfg.get("nifty_filter"):
        gate = nifty_gate(nifty, cfg["nifty_filter"])
        why = gate.get(bars[t]["ts"][:10], "NIFTY bar missing for this day")
        if why:
            return {"found": False, "reason": why}
    past = c[t - cfg["mom_days"]]
    mom = c[t - cfg["skip_days"]] / past - 1 if past else 0.0
    if mom < cfg["min_momentum"]:
        return {"found": False, "reason": f"12-1 momentum {100 * mom:.0f}% (min {100 * cfg['min_momentum']:.0f}%)"}
    fast, slow = s["sma_fast"][t], s["sma_slow"][t]
    if None in (fast, slow) or not (c[t] > slow and fast > slow):
        return {"found": False, "reason": f"not in an uptrend (close > SMA{cfg['sma_slow']}, "
                                          f"SMA{cfg['sma_fast']} > SMA{cfg['sma_slow']})"}
    a = s["atr"][t]
    if not a:
        return {"found": False, "reason": "ATR not available"}
    # the dip: lowest low of the dip_bars bars before the signal bar
    lo_i = min(range(t - cfg["dip_bars"], t), key=lambda i: bars[i]["low"])
    dip_low = bars[lo_i]["low"]
    e = s["ema"][lo_i]
    if e is None or dip_low > e + cfg["touch_atr"] * a:
        return {"found": False, "reason": f"no dip to the {cfg['ema_dip']}-day average in the last {cfg['dip_bars']} bars"}
    if cfg["ema_rise_bars"]:
        k = lo_i - cfg["ema_rise_bars"]
        before = s["ema"][k] if k >= 0 else None
        rise = (e - before) / a if before is not None else None
        if rise is None or rise < cfg["min_ema_rise_atr"]:
            got = "n/a" if rise is None else f"{rise:+.2f}"
            return {"found": False, "reason": f"{cfg['ema_dip']}-day average not rising: {got} ATR over "
                                              f"{cfg['ema_rise_bars']} bars (min {cfg['min_ema_rise_atr']:g}) — a range, not an uptrend"}
    top = max(b["high"] for b in bars[max(0, lo_i - cfg["high_lookback"]):lo_i + 1])
    depth = (top - dip_low) / a
    if depth < cfg["min_depth_atr"]:
        return {"found": False, "reason": f"dip only {depth:.1f} ATR off the high (min {cfg['min_depth_atr']:g})"}
    if cfg["hold_sma_fast"]:
        for i in range(lo_i, t):
            f_i = s["sma_fast"][i]
            if f_i is not None and c[i] < f_i:
                return {"found": False, "reason": f"dip closed below the {cfg['sma_fast']}-day average"}
    for i in range(lo_i + 1, t):   # first trigger since the dip low
        if bars[i]["close"] > bars[i - 1]["high"]:
            return {"found": False, "reason": "already triggered after the dip"}
    dip_volume = None
    if cfg.get("max_dip_volume_ratio"):
        top_i = max(range(max(0, lo_i - cfg["high_lookback"]), lo_i + 1), key=lambda i: bars[i]["high"])
        pull = [b.get("volume") or 0 for b in bars[top_i + 1:t]]
        base = [b.get("volume") or 0 for b in bars[max(0, top_i - cfg["dryup_avg_days"]):top_i]]
        if pull and base and sum(base):
            dip_volume = (sum(pull) / len(pull)) / (sum(base) / len(base))
            if dip_volume > cfg["max_dip_volume_ratio"]:
                return {"found": False, "reason": f"pullback volume {dip_volume:.2f}x its {cfg['dryup_avg_days']}-day "
                                                  f"average (max {cfg['max_dip_volume_ratio']:g}x)"}
    rs = _rs_pct(bars[:t + 1], nifty, cfg["rs_days"])
    if rs is not None and rs < cfg["min_rs_pct"]:
        return {"found": False, "reason": f"strength vs NIFTY {rs:+.1f}% over {cfg['rs_days']} days (min {cfg['min_rs_pct']:+g}%)"}
    vols = s["volume"]
    avg = sum(vols[max(0, t - cfg["volume_avg_days"]):t]) / max(1, min(t, cfg["volume_avg_days"]))
    rng = bars[t]["high"] - bars[t]["low"]
    return {"found": True, "kind": "winner_dip", "momentum_pct": round(100 * mom, 1),
            "rs_vs_nifty_pct": None if rs is None else round(rs, 2), "dip_low": round(dip_low, 2), "stop_low": round(min(dip_low, bars[t]["low"]), 2),
            "dip_bar": str(bars[lo_i]["ts"])[:10], "depth_atr": round(depth, 2), "ema": round(e, 2),
            "trigger_volume": round(vols[t] / avg, 2) if avg else None,
            "dip_volume": None if dip_volume is None else round(dip_volume, 2),
            "close_in_range": round((bars[t]["close"] - bars[t]["low"]) / rng, 2) if rng else 1.0}


def score(p: dict) -> dict:
    m, rs, d = p["momentum_pct"], p["rs_vs_nifty_pct"], p["depth_atr"]
    v, cr = p["trigger_volume"] or 0, p["close_in_range"]
    factors = {
        "momentum": 25 if m >= 60 else 18 if m >= 35 else 10,
        "relative_strength": 10 if rs is None else 20 if rs >= 30 else 14 if rs >= 15 else 8,
        "dip_quality": 20 if 1.5 <= d <= 3.5 else 12 if d <= 5 else 6,
        "trigger_close": 15 if cr >= 0.7 else 9 if cr >= 0.5 else 4,
        "trigger_volume": 20 if v >= 1.5 else 13 if v >= 1.0 else 6,
    }
    return {"factors": factors, "score": float(sum(factors.values()))}


def _build(bars: Sequence[dict], s: dict, t: int, cfg: dict, regime: str | None,
           nifty: Sequence[dict] | None) -> dict:
    base = {"setup": SETUP, "direction": "long", "valid": False, "trackable": False, "regime": regime}
    p = detect_at(bars, s, t, cfg, nifty)
    if not p["found"]:
        return {**base, "reject_reason": p["reason"], "stages": [stage("setup", "fail", p["reason"])]}
    a = s["atr"][t]
    buy_stop = cfg.get("entry") == "buy_stop"
    entry = bars[t]["high"] + cfg.get("buy_stop_buffer_atr", 0.0) * a if buy_stop else bars[t]["close"]
    # 22 Dec 2026 (ABDL): the signal bar can make a lower low than the dip before it; the stop goes under both
    risk = max(entry - (p["stop_low"] - cfg["stop_buffer_atr"] * a), cfg["min_stop_atr"] * a)
    why = None
    if risk > cfg["max_stop_atr"] * a:
        why = f"stop {risk / a:.1f} ATR away (max {cfg['max_stop_atr']:g})"
    elif risk / entry > cfg["max_stop_pct"]:
        why = f"stop {100 * risk / entry:.1f}% away (max {100 * cfg['max_stop_pct']:.0f}%)"
    if why:
        return {**base, "reject_reason": why, "pattern": p,
                "stages": [stage("setup", "pass"), stage("construction", "fail", why)]}
    stop, target = entry - risk, entry + cfg["target_r"] * risk
    sc = score(p)
    min_score = get_config().global_.scoring.min_shortlist_score
    return {**base, "valid": True, "trackable": True, "reject_reason": None, "entry": round(entry, 2),
            "stop": round(stop, 2), "target": round(target, 2), "risk_per_unit": round(risk, 2),
            "rr": cfg["target_r"], "atr": round(a, 4), "signal_close": round(bars[t]["close"], 2), "score": sc["score"],
            "factors": sc["factors"], "pattern": p, "vol_ratio": p["trigger_volume"],
            "rule_version": get_config().rule_version,
            **({"entry_type": "stop"} if buy_stop else {}),
            **({"exit_ref_field": "exit_ema"} if cfg.get("exit_ema") else {}),
            "stages": [stage("setup", "pass", momentum_pct=p["momentum_pct"], dip_low=p["dip_low"]),
                       stage("construction", "pass", entry=round(entry, 2), stop=round(stop, 2),
                             target=round(target, 2), rr=cfg["target_r"]),
                       stage("scoring", "pass" if sc["score"] >= min_score else "below_threshold", score=sc["score"])]}


def candidate(bars: Sequence[dict], cfg: dict | None = None, regime: str | None = None,
              nifty: Sequence[dict] | None = None) -> dict:
    cfg = cfg or settings()
    if len(bars) < 2:
        return {"setup": SETUP, "direction": "long", "valid": False, "trackable": False,
                "reject_reason": "no daily bars", "stages": [stage("setup", "fail", "no daily bars")]}
    return _build(bars, series(bars, cfg), len(bars) - 1, cfg, regime, nifty)


def find_all(bars: Sequence[dict], cfg: dict | None = None, start: int = 0,
             on_reject: Callable[[str], None] | None = None, nifty: Sequence[dict] | None = None) -> list[dict]:
    """Every trackable signal by bar, point in time — for backtests (indicators computed once)."""
    cfg = cfg or settings()
    s = series(bars, cfg)
    if cfg.get("exit_ema"):   # experiment: each daily bar carries the exit EMA (copied into the forward path)
        for b, v in zip(bars, ema([b["close"] for b in bars], cfg["exit_ema"])):
            b["exit_ema"] = v
    out = []
    for t in range(max(start, need_bars(cfg) - 1), len(bars)):
        if not bars[t]["close"] > bars[t - 1]["high"]:
            if on_reject:
                on_reject("no close above the previous bar's high")
            continue
        c = _build(bars, s, t, cfg, None, nifty)
        if c.get("trackable"):
            c["s"] = t
            out.append(c)
        elif on_reject:
            on_reject(c.get("reject_reason") or "rejected")
    return out


def _why(r: dict) -> str:
    return r.get("reject_reason") or ""


def _data_fail(r: dict) -> bool:
    st = r.get("stages") or []
    eligibility = bool(st) and st[0].get("stage") == "eligibility" and st[0].get("decision") == "fail"
    return (eligibility and not _why(r).startswith(("turnover", "on NSE surveillance"))) or _why(r).startswith("only ")


# 10 Dec 2026: the scan's checks in the order they run (daily_cash_scan, then detect_at / _build).
FUNNEL_STEPS = [
    ("not on NSE surveillance", lambda r: _why(r).startswith("on NSE surveillance")),
    ("enough clean daily data", _data_fail),
    ("turnover above the floor", lambda r: _why(r).startswith("turnover")),
    ("closed above the previous day's high", lambda r: _why(r) == "no close above the previous bar's high"),
    ("NIFTY filter", lambda r: "NIFTY" in _why(r) and not _why(r).startswith("strength vs NIFTY")),
    ("12-1 momentum at or above the minimum", lambda r: _why(r).startswith("12-1 momentum")),
    ("stock in an uptrend", lambda r: _why(r).startswith("not in an uptrend")),
    ("dip to the 20-day average", lambda r: _why(r).startswith((
        "no dip", "ATR not", "dip only", "dip closed below", "already triggered", "pullback volume"))
        or "average not rising" in _why(r)),
    ("stronger than NIFTY", lambda r: _why(r).startswith("strength vs NIFTY")),
    ("stop within limits", lambda r: _why(r).startswith("stop ")),
]


def run_scan(now: datetime | None = None, force: bool = False,
             results_fetch: Callable[[str], date | None] | None = None) -> dict:
    """Daily scan after the NSE close (with the other cash scans)."""
    from backend.signals.daily_cash_scan import run_daily_scan
    return run_daily_scan(SEGMENT, SETUP, settings(), candidate, "Dip-in-a-winner scan", now=now, force=force,
                          results_fetch=results_fetch, funnel_steps=FUNNEL_STEPS)
