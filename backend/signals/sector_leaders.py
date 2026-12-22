"""Sector leaders — cash swing buying in the strongest stocks of trending sectors (asked 9 Dec 2026).

**Shadow** until its backtest's test half shows an edge (``sector_leaders`` in
``global.shadow_strategies``): scanned and journal-tracked, no AI review, no Telegram.
All numbers come from ``instruments.sector_leaders`` in config/decision_engine.yaml.

1. **Sector trend** — each stock's sector index (industry → NSE index, ``marketdata.sectors``) must be
   in ``trend_regimes`` (STRONG_UP / MODERATE_UP) on the engine's own regime classifier
   (``signals.regime``: EMA20/50 + slope + ADX + the instability check, on the index's daily bars).
   A stock on the NIFTY Midcap 100 / Smallcap 100 list also needs that index trending (size gate).
2. **Strongest in the sector** — return over ``rs_days`` minus the sector index's over the same
   days ≥ ``min_rs_sector_pct``, and ranked in the top ``top_per_sector`` of its sector (stocks
   with enough turnover only). Ranks are point in time: the backtest re-ranks every day.
3. **Own uptrend** — close > EMA``ema_slow`` and EMA``ema_fast`` > EMA``ema_slow``.
4. **Pullback** — in the last ``dip_bars`` bars a low came within ``touch_atr`` ATR of the
   EMA``ema_fast`` (or below it), no close below the EMA``ema_slow``.
5. **Trigger** — the first close above the previous bar's high since the dip low.
6. **Trade** — limit at the signal close next session; stop under the dip low −
   ``stop_buffer_atr`` ATR (``min_stop_atr``–``max_stop_atr`` ATR, ≤ ``max_stop_pct``); target
   ``target_r`` R; breakeven at 1R then a 2 ATR trail; out after ``max_hold_trading_days`` (30).

Score (0–100, ranking only): strength vs sector 30, sector trend 20, strength vs NIFTY 15,
pullback depth 15, trigger close 10, trigger volume 10.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Callable, Sequence

from backend.decision.config import get_config, instrument_or_live
from backend.signals.indicators import atr as atr_series, ema
from backend.signals.setups import stage

SEGMENT = "sector_leaders"
SETUP = "sector_leaders"


def settings() -> dict:
    inst = instrument_or_live(SEGMENT)
    x = inst.model_extra or {}
    g = lambda k, d: float(x.get(k, d))  # noqa: E731
    return {
        "inst": inst, "enabled": inst.enabled, "hold_days": inst.hold_trading_days or 10,
        "shortlist": inst.shortlist_per_scan, "min_bars": inst.min_primary_bars,
        "trend_regimes": list(x.get("trend_regimes") or ["STRONG_UP", "MODERATE_UP"]),
        "rs_days": int(g("rs_days", 63)), "min_rs_sector": g("min_rs_sector_pct", 0.0),
        "top_per_sector": int(g("top_per_sector", 3)),
        "ema_fast": int(g("ema_fast", 20)), "ema_slow": int(g("ema_slow", 50)),
        "dip_bars": int(g("dip_bars", 5)), "touch_atr": g("touch_atr", 0.5),
        "stop_buffer_atr": g("stop_buffer_atr", 0.25), "min_stop_atr": g("min_stop_atr", 1.0),
        "max_stop_atr": g("max_stop_atr", 3.0), "max_stop_pct": g("max_stop_pct", 8) / 100,
        "target_r": g("target_r", 2.5), "volume_avg_days": int(g("volume_avg_days", 20)),
        "min_turnover": g("min_turnover_cr", 50) * 1e7, "event_block_days": int(g("event_block_days", 5)),
        "event_block": bool(x.get("event_block", False)),
        "entry_window": x.get("entry_window", ["09:15", "15:15"]),
    }


# --- relative strength and ranking (shared by the live scan and the backtest) -------------------

def ret_pct(by_date: dict[str, float], d_now: str, d_then: str) -> float | None:
    a, b = by_date.get(d_now), by_date.get(d_then)
    return 100 * (a / b - 1) if a and b else None


def rs_at(bars: Sequence[dict], t: int, days: int, ref: dict[str, float]) -> float | None:
    """Stock return over ``days`` bars to bar ``t`` minus the reference's over the same dates (%)."""
    if t - days < 0 or ref is None:
        return None
    d_now, d_then = bars[t]["ts"][:10], bars[t - days]["ts"][:10]
    then = bars[t - days]["close"]
    ref_ret = ret_pct(ref, d_now, d_then)
    if ref_ret is None or not then:
        return None
    return 100 * (bars[t]["close"] / then - 1) - ref_ret


def rank(values: dict[str, float]) -> dict[str, tuple[int, int]]:
    """symbol → (rank, out of) by value, best first."""
    order = sorted(values, key=lambda s: values[s], reverse=True)
    return {s: (i + 1, len(order)) for i, s in enumerate(order)}


def closes_by_date(bars: Sequence[dict]) -> dict[str, float]:
    return {b["ts"][:10]: b["close"] for b in bars}


# --- detection ---------------------------------------------------------------------------------

def series(bars: Sequence[dict], cfg: dict) -> dict:
    closes = [b["close"] for b in bars]
    return {"close": closes, "ema_fast": ema(closes, cfg["ema_fast"]), "ema_slow": ema(closes, cfg["ema_slow"]),
            "atr": atr_series(list(bars), 14), "volume": [b.get("volume") or 0 for b in bars]}


def need_bars(cfg: dict) -> int:
    return max(cfg["ema_slow"] + 10, cfg["rs_days"] + 1, cfg["dip_bars"] + 2) + 1


def sector_check(ctx: dict | None, cfg: dict) -> str | None:
    """Why the stock's sector / size gate / rank rules it out, or None."""
    if not ctx or not ctx.get("sector_index"):
        industry = (ctx or {}).get("industry")
        return f"no sector index for industry {industry!r}" if industry else "industry not known (not in the NIFTY 500 list)"
    reg = ctx.get("sector_regime")
    if reg not in cfg["trend_regimes"]:
        return f"sector {ctx['sector_index']} not trending up ({reg or 'no data'})"
    for gate in ctx.get("size_gates") or []:
        if gate.get("regime") not in cfg["trend_regimes"]:
            return f"{gate['index']} not trending up ({gate.get('regime') or 'no data'})"
    rs = ctx.get("rs_sector")
    if rs is None:
        return "strength vs sector not available"
    if rs < cfg["min_rs_sector"]:
        return f"weaker than {ctx['sector_index']} ({rs:+.1f}% over {cfg['rs_days']} days)"
    r = ctx.get("rank")
    if not r or r[0] > cfg["top_per_sector"]:
        return f"rank {r[0] if r else '?'} of {r[1] if r else '?'} in {ctx['sector_index']} (top {cfg['top_per_sector']})"
    return None


def detect_at(bars: Sequence[dict], s: dict, t: int, cfg: dict, ctx: dict | None) -> dict:
    """A sector-leader buy on bar ``t``, or why not (uses bars up to ``t`` and ``ctx`` known on that day)."""
    need = need_bars(cfg)
    if t + 1 < need:
        return {"found": False, "reason": f"only {t + 1} daily bars (need {need})"}
    if not bars[t]["close"] > bars[t - 1]["high"]:
        return {"found": False, "reason": "no close above the previous bar's high"}
    why = sector_check(ctx, cfg)
    if why:
        return {"found": False, "reason": why}
    c = s["close"]
    fast, slow = s["ema_fast"][t], s["ema_slow"][t]
    if None in (fast, slow) or not (c[t] > slow and fast > slow):
        return {"found": False, "reason": f"stock not in an uptrend (close > EMA{cfg['ema_slow']}, "
                                          f"EMA{cfg['ema_fast']} > EMA{cfg['ema_slow']})"}
    a = s["atr"][t]
    if not a:
        return {"found": False, "reason": "ATR not available"}
    lo_i = min(range(t - cfg["dip_bars"], t), key=lambda i: bars[i]["low"])
    dip_low = bars[lo_i]["low"]
    e = s["ema_fast"][lo_i]
    if e is None or dip_low > e + cfg["touch_atr"] * a:
        return {"found": False, "reason": f"no pullback to the {cfg['ema_fast']}-day average in the last {cfg['dip_bars']} bars"}
    for i in range(lo_i, t):
        sl = s["ema_slow"][i]
        if sl is not None and c[i] < sl:
            return {"found": False, "reason": f"pullback closed below the {cfg['ema_slow']}-day average"}
    for i in range(lo_i + 1, t):
        if bars[i]["close"] > bars[i - 1]["high"]:
            return {"found": False, "reason": "already triggered after the pullback"}
    top = max(b["high"] for b in bars[max(0, lo_i - 20):lo_i + 1])
    vols = s["volume"]
    avg = sum(vols[max(0, t - cfg["volume_avg_days"]):t]) / max(1, min(t, cfg["volume_avg_days"]))
    rng = bars[t]["high"] - bars[t]["low"]
    return {"found": True, "kind": SETUP, "sector_index": ctx["sector_index"], "industry": ctx.get("industry"),
            "sector_regime": ctx["sector_regime"], "size_gates": ctx.get("size_gates") or [],
            "rs_sector_pct": round(ctx["rs_sector"], 2),
            "rs_nifty_pct": None if ctx.get("rs_nifty") is None else round(ctx["rs_nifty"], 2),
            "sector_rank": ctx["rank"][0], "sector_count": ctx["rank"][1],
            "dip_low": round(dip_low, 2), "stop_low": round(min(dip_low, bars[t]["low"]), 2), "dip_bar": str(bars[lo_i]["ts"])[:10],
            "depth_atr": round((top - dip_low) / a, 2),
            "trigger_volume": round(vols[t] / avg, 2) if avg else None,
            "close_in_range": round((bars[t]["close"] - bars[t]["low"]) / rng, 2) if rng else 1.0}


def score(p: dict) -> dict:
    rs, rn, d = p["rs_sector_pct"], p["rs_nifty_pct"], p["depth_atr"]
    v, cr = p["trigger_volume"] or 0, p["close_in_range"]
    factors = {
        "strength_vs_sector": 30 if rs >= 15 else 22 if rs >= 7 else 14,
        "sector_trend": 20 if p["sector_regime"] == "STRONG_UP" else 12,
        "strength_vs_nifty": 8 if rn is None else 15 if rn >= 10 else 10 if rn >= 0 else 4,
        "pullback_depth": 15 if 1.0 <= d <= 3.5 else 9 if d <= 5 else 5,
        "trigger_close": 10 if cr >= 0.7 else 6 if cr >= 0.5 else 3,
        "trigger_volume": 10 if v >= 1.5 else 7 if v >= 1.0 else 3,
    }
    return {"factors": factors, "score": float(sum(factors.values()))}


def _build(bars: Sequence[dict], s: dict, t: int, cfg: dict, regime: str | None, ctx: dict | None) -> dict:
    base = {"setup": SETUP, "direction": "long", "valid": False, "trackable": False, "regime": regime}
    p = detect_at(bars, s, t, cfg, ctx)
    if not p["found"]:
        return {**base, "reject_reason": p["reason"], "stages": [stage("setup", "fail", p["reason"])]}
    a, entry = s["atr"][t], bars[t]["close"]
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
            "rr": cfg["target_r"], "atr": round(a, 4), "signal_close": round(entry, 2), "score": sc["score"],
            "factors": sc["factors"], "pattern": p, "vol_ratio": p["trigger_volume"],
            "rule_version": get_config().rule_version,
            "stages": [stage("regime", "pass", sector=p["sector_index"], sector_regime=p["sector_regime"]),
                       stage("setup", "pass", rs_sector_pct=p["rs_sector_pct"],
                             rank=f"{p['sector_rank']}/{p['sector_count']}", dip_low=p["dip_low"]),
                       stage("construction", "pass", entry=round(entry, 2), stop=round(stop, 2),
                             target=round(target, 2), rr=cfg["target_r"]),
                       stage("scoring", "pass" if sc["score"] >= min_score else "below_threshold", score=sc["score"])]}


def candidate(bars: Sequence[dict], cfg: dict | None = None, regime: str | None = None,
              nifty: Sequence[dict] | None = None, context: dict | None = None) -> dict:
    cfg = cfg or settings()
    if len(bars) < 2:
        return {"setup": SETUP, "direction": "long", "valid": False, "trackable": False,
                "reject_reason": "no daily bars", "stages": [stage("setup", "fail", "no daily bars")]}
    return _build(bars, series(bars, cfg), len(bars) - 1, cfg, regime, context)


def find_all(bars: Sequence[dict], cfg: dict, ctx_at: Callable[[str], dict | None], start: int = 0,
             on_reject: Callable[[str], None] | None = None) -> list[dict]:
    """Every trackable signal by bar, point in time — for backtests. ``ctx_at(date)`` gives the
    sector context known on that day (regimes from bars up to it, the day's rank)."""
    s = series(bars, cfg)
    out = []
    for t in range(max(start, need_bars(cfg) - 1), len(bars)):
        if not bars[t]["close"] > bars[t - 1]["high"]:
            if on_reject:
                on_reject("no close above the previous bar's high")
            continue
        c = _build(bars, s, t, cfg, None, ctx_at(bars[t]["ts"][:10]))
        if c.get("trackable"):
            c["s"] = t
            out.append(c)
        elif on_reject:
            on_reject(c.get("reject_reason") or "rejected")
    return out


# --- live context and scan ----------------------------------------------------------------------

def live_context(universe: list[dict], cfg: dict | None = None) -> tuple[dict[str, dict], list[dict]]:
    """(symbol → sector context for the latest bar, per-index summary for the page)."""
    from backend.marketdata import sectors
    from backend.marketdata.candles import get_candles
    from backend.marketdata.cash_universe import min_turnover_for
    from backend.marketdata.instruments import spot_instrument
    from backend.signals.cash_swing import avg_turnover
    from backend.signals.regime import current_regime

    cfg = cfg or settings()
    smap = sectors.stock_map()
    idx_bars, idx_regime = {}, {}
    for name, token in sectors.index_tokens():
        bars = get_candles(token, "day", limit=400)
        idx_bars[name] = closes_by_date(bars)
        idx_regime[name] = current_regime(bars[-300:])["regime"] if bars else None
    nifty = spot_instrument("NIFTY")
    nifty_by_date = closes_by_date(get_candles(nifty["instrument_token"], "day", limit=400)) if nifty else {}

    raw: dict[str, dict] = {}
    for stock in universe:
        info = smap.get(stock["symbol"]) or {}
        ctx = {"industry": info.get("industry"), "sector_index": info.get("sector_index"),
               "size_gates": [{"index": g, "regime": idx_regime.get(g)} for g in info.get("size_indices") or []]}
        raw[stock["symbol"]] = ctx
        if not ctx["sector_index"] or not stock.get("spot_token"):
            continue
        ctx["sector_regime"] = idx_regime.get(ctx["sector_index"])
        bars = get_candles(stock["spot_token"], "day", limit=cfg["rs_days"] + 40)
        if len(bars) <= cfg["rs_days"]:
            continue
        t = len(bars) - 1
        ctx["rs_sector"] = rs_at(bars, t, cfg["rs_days"], idx_bars.get(ctx["sector_index"]))
        ctx["rs_nifty"] = rs_at(bars, t, cfg["rs_days"], nifty_by_date)
        ctx["liquid"] = avg_turnover(bars) >= min_turnover_for(stock, cfg["min_turnover"])
    by_sector: dict[str, dict[str, float]] = {}
    for sym, ctx in raw.items():
        if ctx.get("rs_sector") is not None and ctx.get("liquid"):
            by_sector.setdefault(ctx["sector_index"], {})[sym] = ctx["rs_sector"]
    for sector, values in by_sector.items():
        for sym, r in rank(values).items():
            raw[sym]["rank"] = r
    summary = []
    for name, reg in sorted(idx_regime.items()):
        values = by_sector.get(name, {})
        top = sorted(values, key=lambda s: values[s], reverse=True)[:cfg["top_per_sector"]]
        summary.append({"index": name, "regime": reg, "trending": reg in cfg["trend_regimes"],
                        "stocks_ranked": len(values), "size_gate": name in [g["index"] for g in sectors._cfg()["size_gates"]],
                        "leaders": [{"symbol": s, "rs_sector_pct": round(values[s], 1)} for s in top]})
    return raw, summary


def _reason(r: dict) -> str:
    return r.get("reject_reason") or ""


def _eligibility_fail(r: dict) -> bool:
    st = r.get("stages") or []
    return bool(st) and st[0].get("stage") == "eligibility" and st[0].get("decision") == "fail"


def _size_gate(r: dict) -> bool:
    why = _reason(r)
    return "not trending up" in why and not why.startswith("sector ")


# 10 Dec 2026: the scan's checks in the order they run (daily_cash_scan, then detect_at / _build).
FUNNEL_STEPS = [
    ("not on NSE surveillance", lambda r: _reason(r).startswith("on NSE surveillance")),
    ("enough clean daily data", lambda r: (_eligibility_fail(r) and not _reason(r).startswith("turnover"))
        or _reason(r).startswith("only ")),
    ("turnover above the floor", lambda r: _reason(r).startswith("turnover")),
    ("closed above the previous day's high", lambda r: _reason(r) == "no close above the previous bar's high"),
    ("sector index trending up", lambda r: _reason(r).startswith(("sector ", "no sector index", "industry not known"))),
    ("Midcap / Smallcap index up (members)", _size_gate),
    ("leader in its sector (stronger, top 3)", lambda r: _reason(r).startswith(("weaker than", "rank ", "strength vs sector"))),
    ("stock in an uptrend", lambda r: _reason(r).startswith("stock not in an uptrend")),
    ("pullback to the 20-day average", lambda r: _reason(r).startswith(("no pullback", "pullback closed", "already triggered", "ATR not"))),
    ("stop within limits", lambda r: _reason(r).startswith("stop ")),
]


def run_scan(now: datetime | None = None, force: bool = False,
             results_fetch: Callable[[str], date | None] | None = None) -> dict:
    """Daily scan after the NSE close (with the other cash scans)."""
    from backend.marketdata import sectors
    from backend.marketdata.cash_universe import cash_universe
    from backend.signals.daily_cash_scan import run_daily_scan

    cfg = settings()
    if not cfg["enabled"]:
        return {"status": "skipped", "reason": "sector leaders disabled in config"}
    try:   # index names / daily history still missing (first run after a deploy): fetch them now
        from backend.marketdata.jobs import sector_index_data_job
        data = sector_index_data_job()
    except Exception as exc:  # noqa: BLE001 — the scan still runs on what is stored
        data = {"status": "error", "reason": type(exc).__name__}
    ctx, summary = live_context(cash_universe(), cfg)
    missing = sectors.resolve()["missing"]
    return run_daily_scan(SEGMENT, SETUP, cfg, candidate, "Sector leaders scan", now=now, force=force,
                          results_fetch=results_fetch, context_fn=lambda sym: ctx.get(sym), funnel_steps=FUNNEL_STEPS,
                          extra_detail={"sectors": summary, "index_data": {k: data.get(k) for k in ("status", "reason", "missing", "short")},
                                        **({"missing_indices": missing} if missing else {})})
