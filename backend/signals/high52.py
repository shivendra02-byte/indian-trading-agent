"""52-week-high breakout — cash buying on NIFTY 500 + F&O stocks, long only, daily bars (live).

Asked 7 Dec 2026 ("a setup for cash buying in NIFTY 500 stocks"). The evidence behind it:
George & Hwang (2004, Journal of Finance) found nearness to the 52-week high a better predictor of
future returns than past returns, and Indian momentum profits come mostly from winners (buying,
not shorting). All numbers come from ``instruments.high52`` in config/decision_engine.yaml.

* **Breakout**: the first close above the highest high of the previous ``lookback_days`` (≈ 52
  weeks) daily bars, at most ``max_extended_pct`` above it, on ≥ ``volume_ratio`` × the
  ``volume_avg_days`` average volume.
* **Trend**: close > SMA``sma_fast`` > SMA``sma_slow``, and SMA``sma_slow`` higher than
  ``slow_rising_days`` bars ago.
* **Relative strength**: the stock beat NIFTY over ``rs_days`` bars (``min_rs_pct``).
* **Trade**: limit at the signal close for the next session; stop ``stop_atr`` × ATR(14) below
  the entry (rejected when wider than ``max_stop_pct``); target ``target_r`` R; then the book's
  breakeven / trailing exit; safety exit after ``max_hold_trading_days``.
* **Score** (0–100): breakout volume 25, strength vs NIFTY 25, trend slope 20, tightness (ATR %)
  15, distance above the old high 15.

``detect()`` / ``candidate()`` are pure (backtests use ``find_all()``); ``run_scan()`` is the
daily scan through ``daily_cash_scan.run_daily_scan`` (journal, AI panel, Telegram).
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Callable, Sequence

from backend.decision.config import get_config, instrument_or_live
from backend.signals.indicators import atr as atr_series, sma
from backend.signals.setups import stage

SEGMENT = "high52"
SETUP = "high52"


def settings() -> dict:
    inst = instrument_or_live(SEGMENT)
    x = inst.model_extra or {}
    g = lambda k, d: float(x.get(k, d))  # noqa: E731
    return {
        "inst": inst, "enabled": inst.enabled, "hold_days": inst.hold_trading_days or 20,
        "shortlist": inst.shortlist_per_scan, "min_bars": inst.min_primary_bars,
        "lookback": int(g("lookback_days", 250)), "max_extended": g("max_extended_pct", 4) / 100,
        "volume_ratio": g("volume_ratio", 1.5), "volume_avg_days": int(g("volume_avg_days", 50)),
        "sma_fast": int(g("sma_fast", 50)), "sma_slow": int(g("sma_slow", 200)),
        "slow_rising_days": int(g("slow_rising_days", 20)),
        "rs_days": int(g("rs_days", 126)), "min_rs_pct": g("min_rs_pct", 0.0),
        "stop_atr": g("stop_atr", 2.0), "max_stop_pct": g("max_stop_pct", 8) / 100, "target_r": g("target_r", 3.0),
        "min_turnover": g("min_turnover_cr", 50) * 1e7, "event_block_days": int(g("event_block_days", 5)),
        "event_block": bool(x.get("event_block", False)),
        "entry_window": x.get("entry_window", ["09:15", "15:15"]),
    }


def _avg(xs: Sequence[float]) -> float:
    return sum(xs) / len(xs) if xs else 0.0


def _rs_pct(bars: Sequence[dict], nifty: Sequence[dict] | None, days: int) -> float | None:
    """Stock return minus NIFTY return over ``days`` bars, in %, matched by date."""
    if not nifty or len(bars) <= days:
        return None
    idx = {str(b["ts"])[:10]: b["close"] for b in nifty}
    a, b = bars[-days - 1], bars[-1]
    n0, n1 = idx.get(str(a["ts"])[:10]), idx.get(str(b["ts"])[:10])
    if not n0 or not n1:
        return None
    return 100 * ((b["close"] / a["close"]) - (n1 / n0))


def detect(bars: Sequence[dict], cfg: dict | None = None, nifty: Sequence[dict] | None = None) -> dict:
    """A 52-week-high breakout on the last bar, or why not."""
    cfg = cfg or settings()
    t = len(bars) - 1
    need = max(cfg["lookback"], cfg["sma_slow"] + cfg["slow_rising_days"]) + 1
    if len(bars) < need:
        return {"found": False, "reason": f"only {len(bars)} daily bars (need {need})"}
    level = max(b["high"] for b in bars[t - cfg["lookback"]:t])
    close, prev = bars[t]["close"], bars[t - 1]["close"]
    if not (close > level >= prev):
        return {"found": False, "reason": "no first close above the 52-week high"}
    if close > level * (1 + cfg["max_extended"]):
        return {"found": False, "reason": f"close {100 * (close / level - 1):.1f}% above the 52-week high (extended)"}
    closes = [b["close"] for b in bars]
    fast, slow = sma(closes, cfg["sma_fast"]), sma(closes, cfg["sma_slow"])
    f, s, s_before = fast[t], slow[t], slow[t - cfg["slow_rising_days"]]
    if None in (f, s, s_before) or not (close > f > s):
        return {"found": False, "reason": f"not in an uptrend (close > SMA{cfg['sma_fast']} > SMA{cfg['sma_slow']})"}
    if s <= s_before:
        return {"found": False, "reason": f"SMA{cfg['sma_slow']} not rising"}
    vols = [b.get("volume") or 0 for b in bars]
    avg = _avg(vols[max(0, t - cfg["volume_avg_days"]):t])
    vol_ratio = vols[t] / avg if avg else 0.0
    if vol_ratio < cfg["volume_ratio"]:
        return {"found": False, "reason": f"breakout volume {vol_ratio:.1f}× (min {cfg['volume_ratio']:g}×)"}
    rs = _rs_pct(bars, nifty, cfg["rs_days"])
    if rs is not None and rs < cfg["min_rs_pct"]:
        return {"found": False, "reason": f"weaker than NIFTY over {cfg['rs_days']} days ({rs:+.1f}%)"}
    fast_before = fast[t - cfg["slow_rising_days"]]
    slope = 100 * (f / fast_before - 1) if fast_before else 0.0
    return {"found": True, "kind": "high52", "level": round(level, 2), "extension_pct": round(100 * (close / level - 1), 2),
            "breakout_volume": round(vol_ratio, 2), "rs_vs_nifty_pct": None if rs is None else round(rs, 2),
            "fast_slope_pct": round(slope, 2)}


def score(p: dict, atr_pct: float) -> dict:
    v, rs, ext = p["breakout_volume"], p["rs_vs_nifty_pct"], p["extension_pct"]
    factors = {
        "breakout_volume": 25 if v >= 2.5 else 18 if v >= 2.0 else 12,
        "relative_strength": 12 if rs is None else 25 if rs >= 20 else 18 if rs >= 10 else 10,
        "trend_slope": 20 if p["fast_slope_pct"] >= 5 else 12 if p["fast_slope_pct"] >= 2 else 5,
        "tightness": 15 if atr_pct <= 2.0 else 10 if atr_pct <= 3.0 else 5,
        "extension": 15 if ext <= 1.5 else 10 if ext <= 3.0 else 5,
    }
    return {"factors": factors, "score": float(sum(factors.values()))}


def candidate(bars: Sequence[dict], cfg: dict | None = None, regime: str | None = None,
              nifty: Sequence[dict] | None = None) -> dict:
    cfg = cfg or settings()
    base = {"setup": SETUP, "direction": "long", "valid": False, "trackable": False, "regime": regime}
    p = detect(bars, cfg, nifty)
    if not p["found"]:
        return {**base, "reject_reason": p["reason"], "stages": [stage("setup", "fail", p["reason"])]}
    a = atr_series(list(bars), 14)[-1]
    entry = bars[-1]["close"]
    if not a:
        why = "ATR not available"
        return {**base, "reject_reason": why, "stages": [stage("setup", "pass"), stage("construction", "fail", why)]}
    risk = cfg["stop_atr"] * a
    if risk / entry > cfg["max_stop_pct"]:
        why = f"stop {100 * risk / entry:.1f}% away (max {100 * cfg['max_stop_pct']:.0f}%)"
        return {**base, "reject_reason": why, "stages": [stage("setup", "pass"), stage("construction", "fail", why)]}
    stop, target = entry - risk, entry + cfg["target_r"] * risk
    sc = score(p, 100 * a / entry)
    min_score = get_config().global_.scoring.min_shortlist_score
    return {**base, "valid": True, "trackable": True, "reject_reason": None, "entry": round(entry, 2),
            "stop": round(stop, 2), "target": round(target, 2), "risk_per_unit": round(risk, 2),
            "rr": cfg["target_r"], "atr": round(a, 4), "signal_close": round(entry, 2), "score": sc["score"],
            "factors": sc["factors"], "pattern": p, "vol_ratio": p["breakout_volume"],
            "soft_checks": {"volume": True}, "rule_version": get_config().rule_version,
            "stages": [stage("setup", "pass", level=p["level"], volume=p["breakout_volume"]),
                       stage("construction", "pass", entry=round(entry, 2), stop=round(stop, 2),
                             target=round(target, 2), rr=cfg["target_r"]),
                       stage("scoring", "pass" if sc["score"] >= min_score else "below_threshold", score=sc["score"])]}


def find_all(bars: Sequence[dict], cfg: dict | None = None, start: int = 0,
             on_reject: Callable[[str], None] | None = None, nifty: Sequence[dict] | None = None) -> list[dict]:
    """Every trackable breakout by signal bar, point in time — for backtests. NIFTY is matched by the
    stock's own bar dates, so passing the whole NIFTY series uses no later data."""
    from collections import deque
    cfg = cfg or settings()
    out = []
    n = cfg["lookback"]
    first = max(start, n, cfg["sma_slow"] + cfg["slow_rising_days"])
    window: deque = deque()          # indices of the highs of bars[t-n:t], decreasing highs
    for t in range(len(bars)):
        if t >= first:
            level = bars[window[0]]["high"] if window else None
            if bars[t]["close"] <= bars[t - 1]["close"] or level is None or bars[t]["close"] <= level:
                if on_reject:
                    on_reject("no close above the 52-week high")
            else:
                c = candidate(bars[:t + 1], cfg, None, nifty)
                if c.get("trackable"):
                    c["s"] = t
                    out.append(c)
                elif on_reject:
                    on_reject(c.get("reject_reason") or "rejected")
        while window and bars[window[-1]]["high"] <= bars[t]["high"]:
            window.pop()
        window.append(t)
        while window and window[0] <= t - n:
            window.popleft()
    return out


def run_scan(now: datetime | None = None, force: bool = False,
             results_fetch: Callable[[str], date | None] | None = None) -> dict:
    """Daily scan after the NSE close (with the other cash scans)."""
    from backend.signals.daily_cash_scan import run_daily_scan
    return run_daily_scan(SEGMENT, SETUP, settings(), candidate, "52-week-high scan", now=now, force=force,
                          results_fetch=results_fetch)
