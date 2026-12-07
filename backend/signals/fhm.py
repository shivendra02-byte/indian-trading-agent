"""First-half-hour momentum (FHM) — NIFTY / BANKNIFTY futures and the MCX minis, live.

Asked 7 Dec 2026 after the evidence review. Gao, Han, Li & Zhou (Journal of Financial Economics,
2018): the market's return over the first half hour, measured from the previous close, predicts
the return over the last half hour of the same day — significant out of sample, stronger on
volatile days. Wen et al. (2021) found the same pattern in crude oil, and Jin et al. (2020) across
commodity futures. All numbers come from ``instruments.fhm`` in config/decision_engine.yaml.

* **Signal**: move from the previous session's close to the close of the opening window
  (NSE: the first ``nse_first_minutes`` (30) — three 10-minute index bars; MCX: the first hourly
  bar, because MCX is synced in 1-hour bars). The move must be at least ``min_move_atr`` × the
  daily ATR. Direction = the sign of that move.
* **Entry**: a marketable limit ``entry_buffer_atr`` × daily ATR beyond the traded contract's close of
  the bar ending at the entry time (NSE
  ``nse_signal_end`` 15:05 on 10-minute futures bars; MCX the hourly bar before the session's last
  bar, 23:00), valid for one bar.
* **Exit**: the session close (time stop the same day), or the stop ``stop_atr`` × daily ATR away,
  or the target ``target_r`` R. No overnight risk.
* **Score**: 60 + up to 40 for a larger opening move (in daily ATR); all candidates reach the
  shortlist threshold, the best one per scan goes to the AI.

``signal()`` is pure (backtests); ``run_scan(group)`` is the live scan.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Sequence

from backend.decision.config import get_config
from backend.signals.indicators import atr as atr_series
from backend.signals.setups import stage

SETUP = "fhm"
SCAN_SEGMENTS = {"nse": "fhm_nse", "mcx": "fhm_mcx"}


def settings() -> dict:
    cfg = get_config()
    inst = cfg.instruments.get("fhm")
    x = (inst.model_extra or {}) if inst else {}
    return {
        "enabled": bool(inst and inst.enabled),
        "nse_enabled": bool(x.get("nse_enabled", True)), "mcx_enabled": bool(x.get("mcx_enabled", True)),
        "nse_symbols": list(x.get("nse_symbols", ["NIFTY", "BANKNIFTY"])),
        "mcx_symbols": list(x.get("mcx_symbols", ["GOLDM", "SILVERM", "CRUDEOILM", "NATGASMINI", "ZINCMINI"])),
        "nse_first_minutes": int(x.get("nse_first_minutes", 30)),
        "nse_signal_end": x.get("nse_signal_end", "15:05"),
        "min_move_atr": float(x.get("min_move_atr", 0.2)), "atr_period": int(x.get("atr_period", 14)),
        "stop_atr": float(x.get("stop_atr", 0.3)), "target_r": float(x.get("target_r", 1.5)),
        "full_score_move_atr": float(x.get("full_score_move_atr", 1.0)),
        "entry_buffer_atr": float(x.get("entry_buffer_atr", 0.05)),
    }


def signal(prev_daily: Sequence[dict], first_close: float, entry: float, cfg: dict | None = None) -> dict:
    """One FHM candidate. ``prev_daily``: completed daily bars before today (its last close is the
    reference); ``first_close``: close of the opening window; ``entry``: the contract's price at the
    entry time. Levels are in the contract's prices; the move is measured on ``prev_daily``'s
    series (index spot for NSE, the contract for MCX)."""
    cfg = cfg or settings()
    base = {"setup": SETUP, "valid": False, "trackable": False}
    if len(prev_daily) <= cfg["atr_period"]:
        why = f"only {len(prev_daily)} daily bars"
        return {**base, "direction": None, "reject_reason": why, "stages": [stage("setup", "fail", why)]}
    a = atr_series(list(prev_daily), cfg["atr_period"])[-1]
    prev_close = prev_daily[-1]["close"]
    move = first_close - prev_close
    if not a or move == 0:
        why = "no opening move" if a else "daily ATR not available"
        return {**base, "direction": None, "reject_reason": why, "stages": [stage("setup", "fail", why)]}
    s = 1 if move > 0 else -1
    direction = "long" if s > 0 else "short"
    move_atr = abs(move) / a
    pct = 100 * move / prev_close
    if move_atr < cfg["min_move_atr"]:
        why = f"opening move {move_atr:.2f} ATR ({pct:+.2f}%) < {cfg['min_move_atr']:g} ATR"
        return {**base, "direction": direction, "reject_reason": why, "first_move_pct": round(pct, 3),
                "stages": [stage("setup", "fail", why)]}
    # the daily ATR is on the reference series; the contract moves the same in % terms
    scale = a * entry / prev_close
    # a marketable limit: a little beyond the signal close, so a market that keeps going still fills
    entry = entry + s * cfg["entry_buffer_atr"] * scale
    risk = cfg["stop_atr"] * scale
    stop, target = entry - s * risk, entry + s * cfg["target_r"] * risk
    span = max(1e-9, cfg["full_score_move_atr"] - cfg["min_move_atr"])
    score = round(60 + 40 * min(1.0, (move_atr - cfg["min_move_atr"]) / span), 1)
    min_score = get_config().global_.scoring.min_shortlist_score
    return {**base, "direction": direction, "valid": True, "trackable": True, "reject_reason": None,
            "entry": round(entry, 2), "stop": round(stop, 2), "target": round(target, 2),
            "risk_per_unit": round(risk, 4), "rr": cfg["target_r"], "atr": round(a * entry / prev_close, 4),
            "score": score, "factors": {"opening_move": round(score - 60, 1), "base": 60},
            "first_move_pct": round(pct, 3), "first_move_atr": round(move_atr, 2), "soft_checks": {},
            "rule_version": get_config().rule_version,
            "stages": [stage("setup", "pass", first_move_pct=round(pct, 3), first_move_atr=round(move_atr, 2)),
                       stage("construction", "pass", entry=round(entry, 2), stop=round(stop, 2),
                             target=round(target, 2), rr=cfg["target_r"]),
                       stage("scoring", "pass" if score >= min_score else "below_threshold", score=score)]}


def mcx_signal_end(d: date) -> datetime | None:
    """End of the hourly bar before the session's last bar (23:00), or None on a closed day."""
    from backend.scheduler import bar_ends
    from tradingagents.utils.market_calendar import MCX
    ends = list(bar_ends(MCX, "60minute", d))
    return ends[-2] if len(ends) >= 2 else None


def nse_signal_end(d: date) -> datetime | None:
    from tradingagents.utils.market_calendar import NSE, session_windows
    if not session_windows(NSE, d):
        return None
    hh, mm = settings()["nse_signal_end"].split(":")
    return datetime.combine(d, datetime.min.time()).replace(hour=int(hh), minute=int(mm))


def run_scan(group: str, now: datetime | None = None, client=None) -> dict:
    """Live scan at the entry time (scheduler ``scan:fhm_nse`` / ``scan:fhm_mcx``)."""
    from backend.journal.store import add_records as journal_add, list_records
    from backend.marketdata.candles import get_candles
    from backend.marketdata.instruments import active_future, spot_instrument
    from backend.signals import events
    from backend.signals.cash_swing import IST, _finish_run, _save, _start_run, ensure_scan_tables
    from backend.signals.fno import _journal_row, check_spreads, mcx_value_per_point
    from backend.signals.regime import current_regime
    from backend.signals.selection import choose_shortlist
    from backend.decision.config import lots_within_risk
    from backend.system_state import is_paused
    from tradingagents.utils.market_calendar import MCX, NSE

    ensure_scan_tables()
    now = now or datetime.now(IST).replace(tzinfo=None)
    cfg = settings()
    if not cfg["enabled"] or not cfg[f"{group}_enabled"]:
        return {"status": "skipped", "reason": "first-half-hour momentum disabled in config"}
    if is_paused():
        return {"status": "skipped", "reason": "paused"}
    today = now.date()
    exchange = NSE if group == "nse" else MCX
    signal_end = nse_signal_end(today) if group == "nse" else mcx_signal_end(today)
    if signal_end is None:
        return {"status": "skipped", "reason": f"{exchange} closed today"}
    bar_minutes = 10 if group == "nse" else 60
    bar_start = signal_end - timedelta(minutes=bar_minutes)
    run_id = _start_run(today.isoformat(), now, segment=SCAN_SEGMENTS[group])
    if group == "nse":
        market = events.market_events_between(today, today, kinds=("RBI", "BUDGET"))
        if not market["verified"] or market["events"]:
            why = "event calendar not verified" if not market["verified"] else \
                ", ".join(f"{e['event']} today" for e in market["events"])
            return _finish_run(run_id, "blocked", {"reason": why})
    already = {r["symbol"] for r in list_records("setup = ? AND signal_date = ?", (SETUP, today.isoformat()))}
    rows = []
    symbols = cfg["nse_symbols"] if group == "nse" else cfg["mcx_symbols"]
    for sym in symbols:
        seg = "index_futures" if group == "nse" else "mcx"
        fut = active_future(sym, today=today) if group == "nse" else active_future(sym, segment="MCX-FUT", today=today)
        if not fut:
            rows.append({"symbol": sym, "valid": False, "reject_reason": "no active contract"})
            continue
        base = {"symbol": sym, "segment": seg, "token": fut["instrument_token"], "tradingsymbol": fut["tradingsymbol"],
                "expiry": fut["expiry"]}

        def reject(why: str) -> None:
            rows.append({**base, "valid": False, "reject_reason": why, "stages": [stage("eligibility", "fail", why)]})

        if sym in already:
            reject("first-half-hour trade already taken today")
            continue
        if date.fromisoformat(fut["expiry"]) <= today:
            reject("contract expires today")
            continue
        if group == "mcx":
            blocked, why = events.mcx_event_block(sym, signal_end)
            if blocked:
                reject(why)
                continue
            ref_daily = get_candles(fut["instrument_token"], "day", limit=300)
            hourly = [b for b in get_candles(fut["instrument_token"], "60minute", limit=40) if b["ts"][:10] == today.isoformat()]
            first_close = hourly[0]["close"] if hourly else None
            entry_bars = [b for b in hourly if b["ts"] == bar_start.isoformat(timespec="seconds")]
            value_per_point = mcx_value_per_point()[sym]
        else:
            ref = spot_instrument(sym)
            if not ref:
                reject("no index spot instrument")
                continue
            ref_daily = get_candles(ref["instrument_token"], "day", limit=300)
            spot10 = [b for b in get_candles(ref["instrument_token"], "10minute", limit=60) if b["ts"][:10] == today.isoformat()]
            n_first = cfg["nse_first_minutes"] // 10
            first_close = spot10[n_first - 1]["close"] if len(spot10) >= n_first else None
            entry_bars = [b for b in get_candles(fut["instrument_token"], "10minute", limit=60)
                          if b["ts"] == bar_start.isoformat(timespec="seconds")]
            value_per_point = fut["lot_size"]
        prev_daily = [b for b in ref_daily if b["ts"][:10] < today.isoformat()]
        if first_close is None:
            reject("opening-window bars missing")
            continue
        if not entry_bars:
            reject(f"contract bar ending {signal_end:%H:%M} not synced")
            continue
        c = signal(prev_daily, first_close, entry_bars[-1]["close"], cfg)
        c["stages"] = [stage("eligibility", "pass"), *c.get("stages", [])]
        try:   # context only: the regime never decides an FHM trade
            c["regime"] = current_regime(prev_daily)["regime"]
        except Exception:
            c["regime"] = None
        if c.get("trackable"):
            lots, note = lots_within_risk(seg, c["risk_per_unit"] * value_per_point, sym)
            if lots < 1:
                c.update(trackable=False, valid=False, reject_reason=note or "1 lot risks more than the per-trade limit")
            else:
                c.update(lots=lots, value_per_point=value_per_point, **({"size_note": note} if note else {}))
        rows.append({**base, **c})

    tracked = [r for r in rows if r.get("trackable")]
    if tracked:
        prefix = "NFO" if group == "nse" else "MCX"
        try:
            from backend.brokers.kite import get_authenticated_client
            client = client or get_authenticated_client()
            spreads = check_spreads(client, sorted({f"{prefix}:{r['tradingsymbol']}" for r in tracked}))
        except Exception:
            spreads = {}
        inst = get_config().instrument("index_futures" if group == "nse" else "mcx")
        max_spread = float((inst.model_extra or {}).get("max_spread_pct", 0.1))
        for r in tracked:
            spread = spreads.get(f"{prefix}:{r['tradingsymbol']}")
            r["spread_pct"] = spread
            if spread is None or spread > max_spread:
                r.update(trackable=False, valid=False, reject_reason="liquidity not verified" if spread is None
                         else f"bid-ask spread {spread:.2f}% > {max_spread}%")
                r["stages"].append(stage("eligibility", "fail", r["reject_reason"]))
    ranked = sorted((r for r in rows if r.get("valid") and r.get("trackable")), key=lambda r: r["score"], reverse=True)
    ranked = choose_shortlist(ranked, None, lambda r: r["segment"])
    for r in rows:
        if r.get("trackable"):
            r["shortlisted"] = r in ranked
            r["stages"] += [stage("ai_panel", "pending" if r["shortlisted"] else "not_sent"),
                            stage("final_approval", "pending" if r["shortlisted"] else "not_applicable")]
    _save(run_id, today.isoformat(), rows, segment=SCAN_SEGMENTS[group])
    fill_until = signal_end + timedelta(minutes=bar_minutes)
    records = []
    for r in rows:
        if r.get("trackable"):
            rec = _journal_row(r, today, bar_start, fill_until, today, exchange)
            rec["extra"].update({"first_move_pct": r.get("first_move_pct"), "first_move_atr": r.get("first_move_atr")})
            if group == "nse":
                rec["extra"].update({"bar_interval": "10minute", "bar_minutes": 10})
            records.append(rec)
    journal_add(records)
    from backend.journal.panel import review_after_scan
    panel = review_after_scan(now)
    return _finish_run(run_id, "ok", {
        "ai_panel": panel, "signal_bar": bar_start.isoformat(timespec="minutes"),
        "instruments": len(rows), "signals": len(tracked), "shortlisted": [r["symbol"] for r in ranked],
        "journal_records": len(records), "rule_version": get_config().rule_version,
    })
