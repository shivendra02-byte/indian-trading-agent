"""Chart patterns as trades (asked 7 Dec 2026).

Every new signal of the daily chart-pattern scan (``chart_patterns.run_scan``) is also
written to the trade journal in each book of ``global.chart_patterns.trades.books``:

- ``cash``: a delivery trade in the stock (journal segment ``cash_swing``), long only by
  default; the spot levels of the signal; tracked like cash swing (next-day hourly entry,
  then daily bars, its breakeven/trail exit).
- ``stock_futures``: the stock's active future; the spot stop distance carried over in %
  terms (``nr7.futures_levels``); sized at 1% risk per trade; out before expiry.
- ``mcx``: the active mini contract the pattern was found on (its own daily bars).

The setup is the pattern name (``trendline_bounce`` / ``trendline_break`` /
``triangle_breakout``). These setups are listed in ``global.shadow_strategies`` until the
history study and the live record support them, so the records are tracked but never sent
to the AI and never alerted. Entry: a limit at the signal close, valid for
``entry_sessions`` sessions; exit: the book's own exit (stop, target, breakeven/trail),
at the latest after ``max_hold_trading_days`` (futures and MCX: before expiry).
Index signals (NIFTY, BANKNIFTY) are not traded here.
"""

from __future__ import annotations

import logging
from datetime import date, datetime

log = logging.getLogger(__name__)

BOOK_SEGMENT = {"cash": "cash_swing", "stock_futures": "stock_futures", "mcx": "mcx"}


def settings():
    from backend.signals.chart_patterns import settings as cp
    return cp().trades


def _sessions(exchange: str, after: date, n: int) -> list[date]:
    from backend.signals.fno import exchange_days_after
    return exchange_days_after(exchange, after, n)


def _close_time(exchange: str, day: date) -> str:
    from tradingagents.utils.market_calendar import session_windows
    windows = session_windows(exchange, day)
    return (windows[-1][1] if windows else datetime.strptime("15:30", "%H:%M").time()).strftime("%H:%M:%S")


def _stages(sig: dict, book: str, **extra) -> list[dict]:
    from backend.signals.setups import stage
    return [stage("eligibility", "pass"),
            stage("setup", "pass", f"{sig['pattern']} {sig['direction']} (daily chart pattern)",
                  **{k: v for k, v in (sig.get("detail") or {}).items() if isinstance(v, (int, float, str, bool))}),
            stage("sizing", "pass", book=book, **extra),
            stage("ai_panel", "not_sent", "shadow: chart-pattern trades are tracked, not reviewed"),
            stage("final_approval", "not_applicable")]


def _base(sig: dict, cfg, regime: str | None) -> dict:
    return {"setup": sig["pattern"], "direction": sig["direction"], "regime": regime, "score": cfg.score,
            "factors": None, "soft_checks": None, "atr": sig.get("atr")}


def _levels(direction: str, entry: float, stop: float, target_r: float) -> dict:
    s = 1 if direction == "long" else -1
    risk = abs(entry - stop)
    return {"entry": round(entry, 2), "stop": round(stop, 2), "target": round(entry + s * target_r * risk, 2),
            "rr": round(target_r, 2)}


def _open_symbols(segment: str) -> set[str]:
    """Symbols with a pattern trade still pending/open in this book (one at a time per symbol)."""
    from backend.journal.store import list_records
    names = ("trendline_bounce", "trendline_break", "triangle_breakout")
    rows = list_records(f"segment = ? AND setup IN ({', '.join('?' * len(names))}) "
                        "AND track_status IN ('pending', 'open')", (segment, *names))
    return {r["symbol"] for r in rows}


def cash_record(sig: dict, inst: dict, cfg, today: date, regime: str | None) -> dict | None:
    from backend.signals import events
    from tradingagents.utils.market_calendar import NSE
    if sig["direction"] not in cfg.cash_directions:
        return None
    days = _sessions(NSE, date.fromisoformat(sig["signal_date"]), max(cfg.entry_sessions, cfg.max_hold_trading_days))
    first, last = days[0], days[cfg.max_hold_trading_days - 1]
    if first < today:
        return None
    fill_day = days[cfg.entry_sessions - 1]
    lv = _levels(sig["direction"], sig["close"], sig["stop"], sig["target_r"])
    note = events.results_note(inst["symbol"], first, last)
    return {**_base(sig, cfg, regime), **lv,
            "segment": "cash_swing", "symbol": inst["symbol"], "instrument_token": inst["token"], "exchange": "NSE",
            "signal_date": sig["signal_date"], "signal_ts": f"{sig['signal_date']}T15:30:00",
            "decision": "shortlisted", "reject_reason": None,
            "entry_date": first.isoformat(), "fill_until": f"{fill_day.isoformat()}T15:30:00",
            "time_stop_date": last.isoformat(),
            "extra": {"pattern": sig["pattern"], "chart_pattern": True, "pattern_signal_id": sig.get("id"),
                      "token": inst["token"], **({"event_note": note} if note else {})},
            "stages": _stages(sig, "cash")}


def futures_record(sig: dict, inst: dict, cfg, today: date, regime: str | None, ban: dict) -> dict | None:
    from backend.decision.config import get_config, lots_within_risk
    from backend.marketdata.candles import get_candles
    from backend.marketdata.instruments import active_future
    from backend.signals import events
    from backend.signals.fno import last_session_before
    from backend.signals.nr7 import futures_levels
    from tradingagents.utils.market_calendar import NSE

    sym = inst["symbol"]
    days = _sessions(NSE, date.fromisoformat(sig["signal_date"]), max(cfg.entry_sessions, cfg.max_hold_trading_days))
    first = days[0]
    if first < today:
        return None
    fut = active_future(sym, today=first)
    if not fut:
        return None
    expiry = date.fromisoformat(fut["expiry"])
    last = min(days[cfg.max_hold_trading_days - 1], last_session_before(NSE, expiry, first))
    hourly = [b for b in get_candles(fut["instrument_token"], "60minute", limit=60)
              if b["ts"][:10] == sig["signal_date"]]
    reject = None
    if not hourly:
        reject = f"no 1H bar of {fut['tradingsymbol']} on {sig['signal_date']}"
    fut_close = hourly[-1]["close"] if hourly else sig["close"]
    risk_pct = sig["risk"] / sig["close"]
    lv = futures_levels(sig["direction"], fut_close, risk_pct, sig["target_r"])
    lot_risk = lv["risk_per_unit"] * fut["lot_size"]
    lots, size_note = lots_within_risk("stock_futures", lot_risk, sym)
    if not reject and ban.get("status") != "ok":
        reject = "F&O ban list not verified today"
    if not reject and sym in set(ban.get("symbols") or []):
        reject = "in F&O ban"
    if not reject and lots < 1:
        reject = size_note or f"1 lot risks ₹{lot_risk:,.0f}, more than the per-trade limit"
    if not reject and expiry <= first:
        reject = "contract expires before the entry session"
    fill_day = days[cfg.entry_sessions - 1]
    note = events.results_note(sym, first, last)
    return {**_base(sig, cfg, regime), "entry": lv["entry"], "stop": round(lv["stop"], 2),
            "target": round(lv["target"], 2), "rr": lv["rr"],
            "atr": round(sig["atr"] * fut_close / sig["close"], 2) if sig.get("atr") else None,
            "segment": "stock_futures", "symbol": sym, "instrument_token": fut["instrument_token"], "exchange": "NFO",
            "signal_date": sig["signal_date"], "signal_ts": f"{sig['signal_date']}T23:59:00",
            "decision": "soft_rejected" if reject else "shortlisted", "reject_reason": reject,
            "entry_date": first.isoformat(), "fill_until": f"{fill_day.isoformat()}T{_close_time(NSE, fill_day)}",
            "time_stop_date": last.isoformat(),
            "extra": {"pattern": sig["pattern"], "chart_pattern": True, "pattern_signal_id": sig.get("id"),
                      "tradingsymbol": fut["tradingsymbol"], "expiry": fut["expiry"], "lots": max(lots, 1),
                      "value_per_point": fut["lot_size"], "size_note": size_note,
                      "lot_risk_pct": round(100 * lot_risk / get_config().global_.capital, 2),
                      "stop_type": "spot pattern stop carried over in % terms",
                      **({"event_note": note} if note else {})},
            "stages": _stages(sig, "stock_futures", lots=lots)}


def mcx_record(sig: dict, inst: dict, cfg, today: date, regime: str | None) -> dict | None:
    from backend.decision.config import get_config, lots_within_risk
    from backend.marketdata.instruments import active_future
    from backend.signals.fno import last_session_before, mcx_value_per_point
    from tradingagents.utils.market_calendar import MCX

    sym = inst["symbol"]
    days = _sessions(MCX, date.fromisoformat(sig["signal_date"]), max(cfg.entry_sessions, cfg.max_hold_trading_days))
    first = days[0]
    if first < today:
        return None
    fut = active_future(sym, segment="MCX-FUT", today=first)
    if not fut or fut["instrument_token"] != inst["token"]:
        return None   # rolled since the signal: the pattern was on the old contract's chart
    expiry = date.fromisoformat(fut["expiry"])
    last = min(days[cfg.max_hold_trading_days - 1], last_session_before(MCX, expiry, first))
    lv = _levels(sig["direction"], sig["close"], sig["stop"], sig["target_r"])
    per_point = float(mcx_value_per_point().get(sym) or 0)
    lot_risk = abs(lv["entry"] - lv["stop"]) * per_point
    lots, size_note = lots_within_risk("mcx", lot_risk, sym) if per_point else (0, "no ₹ value per point")
    reject = None if lots >= 1 else (size_note or f"1 lot risks ₹{lot_risk:,.0f}, more than the per-trade limit")
    fill_day = days[cfg.entry_sessions - 1]
    return {**_base(sig, cfg, regime), **lv,
            "segment": "mcx", "symbol": sym, "instrument_token": fut["instrument_token"], "exchange": "MCX",
            "signal_date": sig["signal_date"], "signal_ts": f"{sig['signal_date']}T23:59:00",
            "decision": "soft_rejected" if reject else "shortlisted", "reject_reason": reject,
            "entry_date": first.isoformat(), "fill_until": f"{fill_day.isoformat()}T{_close_time(MCX, fill_day)}",
            "time_stop_date": last.isoformat(),
            "extra": {"pattern": sig["pattern"], "chart_pattern": True, "pattern_signal_id": sig.get("id"),
                      "tradingsymbol": fut["tradingsymbol"], "expiry": fut["expiry"], "lots": max(lots, 1),
                      "value_per_point": per_point, "size_note": size_note,
                      "lot_risk_pct": round(100 * lot_risk / get_config().global_.capital, 2) if per_point else None},
            "stages": _stages(sig, "mcx", lots=lots)}


def _mcx_regime(token: int, signal_date: str) -> str | None:
    from backend.marketdata.candles import get_candles
    from backend.signals.regime import current_regime
    bars = [b for b in get_candles(token, "day", limit=300) if b["ts"][:10] <= signal_date]
    return current_regime(bars, high_vol_trend=True)["regime"] if bars else None


def journal_signals(new: list[dict], group: str, today: date) -> dict:
    """Journal records for the new pattern signals of one scan. Never raises."""
    from backend.journal.store import add_records
    from backend.marketdata.instruments import ban_status
    from backend.signals.market_context import nifty_regime_on

    cfg = settings()
    if not cfg.enabled or not new:
        return {"journaled": 0}
    books = set(cfg.books)
    ban = {}
    if "stock_futures" in books and any(s.get("segment") == "stock" for s in new):
        try:
            ban = ban_status(today)
        except Exception as exc:   # no ban list stored: futures records become soft rejects
            log.warning("ban list unavailable: %s", exc)
    busy = {seg: _open_symbols(seg) for seg in ("cash_swing", "stock_futures", "mcx")}
    records, skipped = [], {}
    for sig in new:
        try:
            builders = []
            if sig["segment"] == "stock":
                regime = nifty_regime_on(sig["signal_date"])
                if "cash" in books:
                    builders.append(("cash_swing", lambda: cash_record(sig, sig, cfg, today, regime)))
                if "stock_futures" in books:
                    builders.append(("stock_futures", lambda: futures_record(sig, sig, cfg, today, regime, ban)))
            elif sig["segment"] == "mcx" and "mcx" in books:
                regime = _mcx_regime(sig["token"], sig["signal_date"])
                builders.append(("mcx", lambda: mcx_record(sig, sig, cfg, today, regime)))
            for segment, build in builders:
                if sig["symbol"] in busy[segment]:
                    skipped[f"{segment}: pattern trade already open"] = skipped.get(
                        f"{segment}: pattern trade already open", 0) + 1
                    continue
                rec = build()
                if rec:
                    records.append(rec)
                    busy[segment].add(sig["symbol"])
        except Exception as exc:   # one bad signal never stops the rest (or the alert)
            log.warning("chart-pattern trade for %s failed: %s", sig.get("symbol"), exc)
            skipped["error"] = skipped.get("error", 0) + 1
    added = add_records(records) if records else 0
    by_book: dict[str, int] = {}
    for r in records:
        by_book[r["segment"]] = by_book.get(r["segment"], 0) + 1
    return {"journaled": added, "by_book": by_book, "skipped": skipped}
