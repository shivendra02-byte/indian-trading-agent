"""Low-volatility momentum — a monthly cash portfolio on NIFTY 500 + F&O stocks (live, rules only).

Asked 8 Dec 2026 as a second cash book next to the dip-in-a-winner swing setup. The NSE runs this
very construction as an index (NIFTY Alpha Low-Volatility 30); the evidence: 12-1 momentum
(Jegadeesh & Titman 1993) and the low-volatility anomaly (Blitz & van Vliet 2007) both hold in
India (e.g. Agarwalla, Jacob & Varma's Indian factor data), and combining them keeps most of the
momentum return with smaller crashes. All numbers come from ``instruments.lowvol_mom`` in
config/decision_engine.yaml.

* **When**: after the close on the last NSE trading day of each month (``is_rebalance_day``).
* **Rank**: every cash-universe stock with clean data and enough turnover gets 12-1 momentum
  (close ``skip_days`` ago ÷ close ``mom_days`` ago − 1) and 1-year volatility (stdev of daily
  log returns over ``vol_days``, annualised). Keep the top ``top_pct`` % by momentum with
  momentum > 0, then the ``shortlist_per_scan`` with the lowest volatility.
* **Trade**: each pick is a journal record — a marketable limit ``entry_buffer_pct`` above the
  signal close for the next session, a disaster stop ``stop_atr`` ATR below (capped at
  ``max_stop_pct``), target ``target_r`` R, fixed exit; time stop at the close of the trading day
  after the next rebalance. A pick already held is kept: its time stop moves to the new date
  instead of a new record. ≈ ₹1L a stock (``max_position_value``).
* **Review**: ``rules_only`` — the AI panel approves it without an AI call and sends a Telegram
  alert; ``count_in_trade_limits: false`` keeps the monthly picks out of the daily/weekly trade
  limits of the other books (its own book limit still applies).

``rank()`` / ``picks()`` are pure (the backtest uses them per month); ``run_scan()`` is the live
monthly run. "Run now" on any other day shows the current ranking without journaling anything.
"""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta
from typing import Sequence

from backend.decision.config import get_config, instrument_or_live
from backend.signals.indicators import atr as atr_series
from backend.signals.setups import stage
from tradingagents.utils.market_calendar import is_trading_day

SEGMENT = "lowvol_mom"
SETUP = "lowvol_mom"


def settings() -> dict:
    inst = instrument_or_live(SEGMENT)
    x = inst.model_extra or {}
    g = lambda k, d: float(x.get(k, d))  # noqa: E731
    return {
        "inst": inst, "enabled": inst.enabled, "size": inst.shortlist_per_scan, "min_bars": inst.min_primary_bars,
        "mom_days": int(g("mom_days", 252)), "skip_days": int(g("skip_days", 21)), "top_pct": g("top_pct", 20),
        "vol_days": int(g("vol_days", 252)), "stop_atr": g("stop_atr", 3.0), "max_stop_pct": g("max_stop_pct", 15) / 100,
        "target_r": g("target_r", 6.0), "entry_buffer": g("entry_buffer_pct", 1.0) / 100,
        "min_turnover": g("min_turnover_cr", 50) * 1e7,
        "entry_window": x.get("entry_window", ["09:15", "15:15"]),
    }


# --- calendar --------------------------------------------------------------------------------

def next_trading_day(d: date) -> date:
    d += timedelta(days=1)
    while not is_trading_day(d):
        d += timedelta(days=1)
    return d


def is_rebalance_day(d: date) -> bool:
    """The last NSE trading day of its month."""
    return is_trading_day(d) and next_trading_day(d).month != d.month


def next_rebalance(d: date) -> date:
    """The last trading day of the month after ``d``'s month."""
    first = (d.replace(day=1) + timedelta(days=32)).replace(day=1)
    end = (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    while not is_trading_day(end):
        end -= timedelta(days=1)
    return end


def hold_until(signal_date: date) -> date:
    """Time stop: the close of the trading day after the next rebalance (so the next run can
    still keep a stock it picks again)."""
    return next_trading_day(next_rebalance(signal_date))


# --- ranking (pure) --------------------------------------------------------------------------

def metrics(bars: Sequence[dict], cfg: dict, t: int | None = None) -> dict | None:
    """12-1 momentum, annualised volatility and ATR on bar ``t`` (default: the last), or None."""
    t = len(bars) - 1 if t is None else t
    if t < max(cfg["mom_days"], cfg["vol_days"]) or t < 15:
        return None
    past, recent = bars[t - cfg["mom_days"]]["close"], bars[t - cfg["skip_days"]]["close"]
    if past <= 0:
        return None
    rets = [math.log(bars[i]["close"] / bars[i - 1]["close"]) for i in range(t - cfg["vol_days"] + 1, t + 1)
            if bars[i - 1]["close"] > 0 and bars[i]["close"] > 0]
    if len(rets) < 20:
        return None
    mean = sum(rets) / len(rets)
    vol = math.sqrt(sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)) * math.sqrt(252)
    a = atr_series(list(bars[max(0, t - 60):t + 1]), 14)[-1]
    return {"momentum": recent / past - 1, "vol": vol, "atr": a, "close": bars[t]["close"]}


def picks(rows: list[dict], cfg: dict, exclude: set[str] = frozenset()) -> list[dict]:
    """``rows``: {symbol, momentum, vol, ...}. Top ``top_pct`` % by momentum (momentum > 0),
    then the ``size`` lowest-volatility ones, skipping ``exclude`` (held in another cash book).
    Each pick gets ``rank_mom`` / ``rank_vol``."""
    ranked = sorted(rows, key=lambda r: -r["momentum"])
    for i, r in enumerate(ranked, 1):
        r["rank_mom"] = i
    keep = max(1, math.ceil(len(ranked) * cfg["top_pct"] / 100)) if ranked else 0
    top = [r for r in ranked[:keep] if r["momentum"] > 0]
    calm = sorted(top, key=lambda r: r["vol"])
    out = []
    for i, r in enumerate(calm, 1):
        r["rank_vol"] = i
        if r["symbol"] in exclude:
            r["skip"] = "held in another cash book"
            continue
        if len(out) < cfg["size"]:
            out.append(r)
    return out


def levels(m: dict, cfg: dict) -> dict:
    """Entry (marketable limit), stop and target from the signal close."""
    entry = m["close"] * (1 + cfg["entry_buffer"])
    risk = min(cfg["stop_atr"] * (m["atr"] or 0), cfg["max_stop_pct"] * entry) or cfg["max_stop_pct"] * entry
    return {"entry": round(entry, 2), "stop": round(entry - risk, 2), "target": round(entry + cfg["target_r"] * risk, 2),
            "risk_per_unit": round(risk, 2), "rr": cfg["target_r"]}


# --- live monthly run --------------------------------------------------------------------------

def _held() -> list[dict]:
    from backend.journal.store import list_records
    return list_records("segment = ? AND decision = 'approved' AND track_status IN ('pending', 'open')",
                        (SEGMENT,), limit=100)


def run_scan(now: datetime | None = None, force: bool = False) -> dict:
    """The monthly rebalance after the close (scheduler: with the other cash scans; it does
    nothing on other days). ``force`` on another day = a preview of today's ranking, not journaled."""
    from backend.journal.store import add_records, update_record
    from backend.marketdata.candles import get_candles
    from backend.marketdata.cash_universe import cash_universe, min_turnover_for
    from backend.signals.cash_swing import (IST, _finish_run, _save, _start_run, avg_turnover, data_quality,
                                            ensure_scan_tables, expected_last_daily_bar)
    from backend.signals.daily_cash_scan import CASH_BOOKS, journal_row
    from backend.signals.selection import open_positions
    from backend.system_state import is_paused

    cfg = settings()
    ensure_scan_tables()
    now = now or datetime.now(IST).replace(tzinfo=None)
    if not cfg["enabled"]:
        return {"status": "skipped", "reason": "low-vol momentum disabled in config"}
    if is_paused():
        return {"status": "skipped", "reason": "paused"}
    signal_date = expected_last_daily_bar(now)
    rebalance = is_rebalance_day(signal_date) and signal_date == now.date()
    if not rebalance and not force:
        nxt = signal_date if is_rebalance_day(signal_date) else next_rebalance(signal_date.replace(day=1) - timedelta(days=1))
        return {"status": "skipped", "reason": f"not a rebalance day (next: {nxt.isoformat()})"}

    run_id = _start_run(signal_date.isoformat(), now, segment=SEGMENT)
    universe = cash_universe(now.date())
    if not universe:
        return _finish_run(run_id, "blocked", {"reason": "cash universe is empty (instrument master missing)"})
    rows, ranked = [], []
    for stock in universe:
        sym = stock["symbol"]
        if not stock.get("spot_token"):
            continue
        if stock.get("surveillance"):
            rows.append({"symbol": sym, "valid": False, "reject_reason": f"on NSE surveillance (ASM/GSM): {stock['surveillance']}"})
            continue
        bars = get_candles(stock["spot_token"], "day", limit=400)
        problem = data_quality(bars, signal_date, min_bars=cfg["min_bars"])
        if problem:
            rows.append({"symbol": sym, "valid": False, "reject_reason": problem})
            continue
        turnover = avg_turnover(bars)
        floor = min_turnover_for(stock, cfg["min_turnover"])
        if turnover < floor:
            rows.append({"symbol": sym, "valid": False, "reject_reason": f"turnover ₹{turnover / 1e7:.0f} cr < ₹{floor / 1e7:.0f} cr"})
            continue
        m = metrics(bars, cfg)
        if not m:
            rows.append({"symbol": sym, "valid": False, "reject_reason": "not enough history for 12-month momentum"})
            continue
        ranked.append({**m, "symbol": sym, "token": stock["spot_token"], "turnover_cr": round(turnover / 1e7, 1)})

    other_books = tuple(b for b in CASH_BOOKS if b != SEGMENT)
    elsewhere = {sym for _, sym in open_positions(other_books)}
    chosen = picks(ranked, cfg, exclude=elsewhere)
    chosen_syms = {r["symbol"] for r in chosen}
    held = {r["symbol"]: r for r in _held()}
    until = hold_until(signal_date)
    first = next_trading_day(signal_date)
    for r in ranked:
        why = r.get("skip") or ("" if r["symbol"] in chosen_syms else
                                f"momentum rank {r['rank_mom']}" + (f", volatility rank {r['rank_vol']} in the top {cfg['top_pct']:g}%"
                                                                    if r.get("rank_vol") else f" (outside the top {cfg['top_pct']:g}%)"))
        pick = r["symbol"] in chosen_syms
        lv = levels(r, cfg) if pick else {}
        score = round(100 - 4 * (r["rank_vol"] - 1), 1) if pick else None
        rows.append({"symbol": r["symbol"], "setup": SETUP, "direction": "long", "valid": pick, "trackable": pick,
                     "shortlisted": pick, "reject_reason": None if pick else why, "score": score,
                     "factors": {"momentum_pct": round(100 * r["momentum"], 1), "volatility_pct": round(100 * r["vol"], 1)},
                     "token": r["token"], "turnover_cr": r["turnover_cr"], "atr": round(r["atr"] or 0, 4), **lv,
                     "pattern": {"momentum_pct": round(100 * r["momentum"], 1), "volatility_pct": round(100 * r["vol"], 1),
                                 "rank_momentum": r["rank_mom"], "rank_volatility": r.get("rank_vol"),
                                 "kept": r["symbol"] in held},
                     "rule_version": get_config().rule_version,
                     "stages": [stage("setup", "pass" if pick else "fail", why or "picked",
                                      momentum_pct=round(100 * r["momentum"], 1), volatility_pct=round(100 * r["vol"], 1))]})
    _save(run_id, signal_date.isoformat(), rows, segment=SEGMENT)
    if not rebalance:
        return _finish_run(run_id, "ok", {"preview": True, "signal_date": signal_date.isoformat(),
                                          "note": "ranking preview: trades are only made on the last trading day of the month",
                                          "picks": sorted(chosen_syms), "stocks": len(universe), "ranked": len(ranked)})
    kept, new = [], []
    for r in rows:
        if not r.get("shortlisted"):
            continue
        if r["symbol"] in held:   # still picked: keep the position, move its time stop
            rec = held[r["symbol"]]
            update_record(rec["id"], {"time_stop_date": until.isoformat(),
                                      "extra": {**(rec.get("extra") or {}), "kept_on": signal_date.isoformat()}})
            kept.append(r["symbol"])
            continue
        new.append(journal_row(r, SEGMENT, SETUP, signal_date, first, until, cfg["entry_window"][1]))
    add_records(new)
    from backend.journal.panel import review_after_scan
    panel = review_after_scan(now)
    return _finish_run(run_id, "ok", {
        "signal_date": signal_date.isoformat(), "entry_day": first.isoformat(), "time_stop": until.isoformat(),
        "stocks": len(universe), "ranked": len(ranked), "picks": sorted(chosen_syms), "kept": kept,
        "new": [r["symbol"] for r in new], "dropped": sorted(set(held) - chosen_syms),
        "ai_panel": panel, "rule_version": get_config().rule_version,
    })
