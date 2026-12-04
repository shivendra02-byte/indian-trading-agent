"""NR7 breakout book — daily shortlist, 1H trigger, stock futures (asked 4 Dec 2026).

**Shadow since 4 Dec 2026** (``nr7`` in ``global.shadow_strategies``: journal-tracked, no AI review,
no Telegram — not even the watchlist — until the ``nr7_proxy`` backtest shows an edge). Journal
segment ``stock_futures``, setup ``nr7`` — shares the F&O book limits, the
futures AI-review share and the Telegram alerts with the hourly futures scan (like ORB).
All numbers come from ``strategies.nr7`` in config/decision_engine.yaml; switch:
``instruments.stock_futures.nr7_enabled``.

1. **Shortlist** (``run_shortlist``, after the NSE close with the cash swing scan): every F&O
   stock whose last daily bar has the narrowest high–low range of the last ``lookback`` (7)
   days. Hard: turnover ≥ ``min_turnover_cr``, range ≤ ``max_range_atr`` × daily ATR, data
   quality. Scored 0–100 (``score_weights``): tightness (range vs ATR), inside bar, volume
   dry-up, daily trend (20/50 EMA aligned) and liquidity. The best ``shortlist_size`` with a
   score ≥ ``min_score`` go on the watchlist (table ``nr7_watch``) for the next
   ``watch_sessions`` (2) sessions; the list is sent on Telegram (``alert_watchlist``).
2. **Trigger** (``run_trigger``, after each completed NSE 1H bar): a watched stock triggers on
   the first 1H **spot** close above the NR7 high (long) or below the NR7 low (short); the other
   side is then cancelled. Hard: not more than ``max_extension_atr`` daily ATR beyond the level
   (no chasing), F&O ban, a valid stop, 1-lot risk (``lots_within_risk``), contract not expiring
   today, bid-ask ≤ ``max_spread_pct``, no entry in the first 15 / last 30 minutes.
   The stop is the other side of the NR7 bar ± ``stop_buffer_atr`` daily ATR (≤ ``max_stop_atr``),
   carried to the active future in % terms; target ``min_rr`` R; entry = limit at the future's
   trigger-bar close for ``entry_valid_bars`` 1H bars; exits as every stock future (breakeven at
   1R, 1.5 ATR trail on 1H bars) and at the latest ``max_hold_trading_days`` sessions (never past
   the session before expiry). The record is journaled and goes to the AI panel / Telegram.
"""

from __future__ import annotations

import html
import json
import logging
from datetime import date, datetime, timedelta
from typing import Sequence

from backend.db import get_db
from backend.decision.config import get_config
from backend.signals.indicators import atr, ema
from backend.signals.setups import stage

log = logging.getLogger(__name__)

SETUP = "nr7"
SEGMENT = "stock_futures"
DAILY_SCAN = "nr7_daily"
TRIGGER_SCAN = "nr7_1h"

DEFAULT_WEIGHTS = {"tightness": 30, "inside_bar": 20, "volume_dryup": 15, "trend": 20, "liquidity": 15}


def settings() -> dict:
    cfg = get_config()
    st = cfg.strategies.get(SETUP)
    x = (st.model_extra or {}) if st else {}
    inst = cfg.instrument(SEGMENT)
    ix = inst.model_extra or {}
    return {
        "enabled": bool(ix.get("nr7_enabled", False)) and inst.enabled and st is not None,
        "lookback": int(st.lookback) if st else 7,
        "atr_period": int(st.atr_period) if st else 14,
        "min_rr": float(st.min_rr) if st else 2.0,
        "ema_fast": int(st.ema_fast) if st else 20, "ema_slow": int(st.ema_slow) if st else 50,
        "shortlist_size": int(x.get("shortlist_size", 10)),
        "min_score": float(x.get("min_score", 50)),
        "watch_sessions": int(x.get("watch_sessions", 2)),
        "min_turnover_cr": float(x.get("min_turnover_cr", 50)),
        "full_liquidity_cr": float(x.get("full_liquidity_cr", 500)),
        "max_range_atr": float(x.get("max_range_atr", 1.0)),
        "tight_range_atr": float(x.get("tight_range_atr", 0.35)),
        "loose_range_atr": float(x.get("loose_range_atr", 0.8)),
        "volume_days": int(x.get("volume_days", 20)),
        "stop_buffer_atr": float(x.get("stop_buffer_atr", 0.1)),
        "max_stop_atr": float(x.get("max_stop_atr", 1.5)),
        "max_extension_atr": float(x.get("max_extension_atr", 0.75)),
        "entry_valid_bars": int(x.get("entry_valid_bars", 2)),
        "max_hold_trading_days": int(x.get("max_hold_trading_days", 5)),
        "alert_watchlist": bool(x.get("alert_watchlist", True)),
        "weights": {**DEFAULT_WEIGHTS, **(x.get("score_weights") or {})},
    }


# --- pure: the NR7 bar and its score ------------------------------------------------------

def _lin(value: float, full_at: float, zero_at: float) -> float:
    """1.0 at ``full_at``, 0.0 at ``zero_at``, linear in between (either direction)."""
    if full_at == zero_at:
        return 1.0 if value == full_at else 0.0
    t = (value - zero_at) / (full_at - zero_at)
    return max(0.0, min(1.0, t))


def find_nr7(daily: Sequence[dict], cfg: dict, turnover_cr: float | None = None) -> dict:
    """Is the last daily bar an NR7? Returns {'nr7': bool, 'reason'?, levels, factors, score}."""
    n = cfg["lookback"]
    if len(daily) < max(n, cfg["ema_slow"], cfg["atr_period"] + 1, cfg["volume_days"] + 1):
        return {"nr7": False, "reason": f"only {len(daily)} daily bars"}
    last = daily[-1]
    rng = [b["high"] - b["low"] for b in daily[-n:]]
    today = rng[-1]
    if today <= 0:
        return {"nr7": False, "reason": "no range on the last bar"}
    if not today < min(rng[:-1]):
        return {"nr7": False, "reason": f"not the narrowest range of {n} days"}
    a = atr(list(daily), cfg["atr_period"])[-1]
    if not a:
        return {"nr7": False, "reason": "daily ATR not available"}
    range_atr = today / a
    prev = daily[-2]
    inside = last["high"] <= prev["high"] and last["low"] >= prev["low"]
    vols = [b.get("volume") or 0 for b in daily[-cfg["volume_days"] - 1:-1]]
    avg_vol = sum(vols) / len(vols) if vols else 0
    vol_ratio = (last.get("volume") or 0) / avg_vol if avg_vol > 0 else None
    closes = [b["close"] for b in daily]
    ef, es = ema(closes, cfg["ema_fast"])[-1], ema(closes, cfg["ema_slow"])[-1]
    trend = "up" if (ef and es and last["close"] > es and ef > es) else \
        "down" if (ef and es and last["close"] < es and ef < es) else "none"
    w = cfg["weights"]
    parts = {
        "tightness": w["tightness"] * _lin(range_atr, cfg["tight_range_atr"], cfg["loose_range_atr"]),
        "inside_bar": w["inside_bar"] * (1.0 if inside else 0.0),
        "volume_dryup": w["volume_dryup"] * (_lin(vol_ratio, 0.6, 1.0) if vol_ratio is not None else 0.5),
        "trend": w["trend"] * (1.0 if trend != "none" else 0.4),
        "liquidity": w["liquidity"] * (_lin(turnover_cr, cfg["full_liquidity_cr"], cfg["min_turnover_cr"])
                                       if turnover_cr is not None else 0.5),
    }
    total = sum(w.values()) or 100
    score = round(100 * sum(parts.values()) / total, 1)
    out = {"nr7": True, "high": last["high"], "low": last["low"], "close": last["close"],
           "range": round(today, 4), "range_pct": round(100 * today / last["close"], 2),
           "atr": round(a, 4), "range_atr": round(range_atr, 3), "inside_bar": inside,
           "vol_ratio": round(vol_ratio, 2) if vol_ratio is not None else None, "trend": trend,
           "factors": {k: round(v, 1) for k, v in parts.items()}, "score": score}
    if range_atr > cfg["max_range_atr"]:
        out.update(nr7=False, reason=f"range {range_atr:.2f} ATR > {cfg['max_range_atr']:g} ATR (not a squeeze)")
    return out


def trigger(watch: dict, bar: dict, earlier: Sequence[dict], cfg: dict) -> dict:
    """Check one completed 1H spot bar against a watched NR7 stock.

    ``earlier``: the stock's 1H spot bars after the NR7 day and before ``bar``.
    Returns {'status': 'none'} or {'status': 'trigger', direction, entry_spot, stop_spot, risk_pct}
    or {'status': 'reject'|'expired', 'reason'}."""
    hi, lo, a = watch["high"], watch["low"], watch["atr"]
    for b in earlier:
        if b["close"] > hi or b["close"] < lo:
            side = "above the high" if b["close"] > hi else "below the low"
            return {"status": "expired", "reason": f"earlier 1H close {side} at {b['ts'][:16]} (not traded)"}
    c = bar["close"]
    if c > hi:
        s, direction, level = 1, "long", hi
    elif c < lo:
        s, direction, level = -1, "short", lo
    else:
        return {"status": "none"}
    ext = s * (c - level) / a
    if ext > cfg["max_extension_atr"]:
        return {"status": "reject", "direction": direction,
                "reason": f"1H close {ext:.2f} ATR beyond the NR7 {'high' if s > 0 else 'low'} "
                          f"(> {cfg['max_extension_atr']:g} ATR, chasing)"}
    stop = (lo - cfg["stop_buffer_atr"] * a) if s > 0 else (hi + cfg["stop_buffer_atr"] * a)
    risk = s * (c - stop)
    if risk <= 0:
        return {"status": "reject", "direction": direction, "reason": "no valid stop"}
    if risk > cfg["max_stop_atr"] * a:
        return {"status": "reject", "direction": direction,
                "reason": f"stop {risk / a:.2f} ATR away (> {cfg['max_stop_atr']:g} ATR)"}
    return {"status": "trigger", "direction": direction, "entry_spot": c, "stop_spot": round(stop, 4),
            "risk_pct": risk / c, "extension_atr": round(ext, 3), "level": level}


def futures_levels(direction: str, fut_close: float, risk_pct: float, min_rr: float) -> dict:
    """Entry / stop / target on the future: the spot stop distance carried over in % terms."""
    s = 1 if direction == "long" else -1
    risk = fut_close * risk_pct
    return {"entry": round(fut_close, 2), "stop": round(fut_close - s * risk, 2),
            "target": round(fut_close + s * min_rr * risk, 2), "risk_per_unit": risk, "rr": min_rr}


# --- storage ---------------------------------------------------------------------------------

def ensure_table() -> None:
    with get_db() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS nr7_watch (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL, signal_date TEXT NOT NULL, watch_until TEXT NOT NULL,
            high REAL, low REAL, close REAL, atr REAL, range_atr REAL, inside_bar INTEGER,
            vol_ratio REAL, trend TEXT, score REAL, factors TEXT, rank INTEGER,
            status TEXT NOT NULL DEFAULT 'watching',   -- watching / triggered / rejected / expired
            direction TEXT, trigger_ts TEXT, reason TEXT, journal_decision TEXT,
            created_at TEXT DEFAULT (datetime('now', 'localtime')),
            UNIQUE (symbol, signal_date))""")


def watchlist(day: date | None = None, limit: int = 120) -> list[dict]:
    ensure_table()
    with get_db() as conn:
        if day:
            rows = conn.execute("SELECT * FROM nr7_watch WHERE signal_date < ? AND watch_until >= ? "
                                "ORDER BY signal_date DESC, rank", (day.isoformat(), day.isoformat())).fetchall()
        else:
            rows = conn.execute("SELECT * FROM nr7_watch ORDER BY signal_date DESC, rank LIMIT ?", (limit,)).fetchall()
    out = []
    for r in rows:
        item = dict(r)
        item["factors"] = json.loads(item["factors"]) if item["factors"] else None
        item["inside_bar"] = bool(item["inside_bar"])
        out.append(item)
    return out


def _update(watch_id: int, **fields) -> None:
    cols = ", ".join(f"{k} = ?" for k in fields)
    with get_db() as conn:
        conn.execute(f"UPDATE nr7_watch SET {cols} WHERE id = ?", (*fields.values(), watch_id))


def expire_old(today: date) -> int:
    ensure_table()
    with get_db() as conn:
        cur = conn.execute("UPDATE nr7_watch SET status = 'expired', reason = COALESCE(reason, ?) "
                           "WHERE status = 'watching' AND watch_until < ?",
                           ("no 1H close beyond the NR7 range in the watch window", today.isoformat()))
        return cur.rowcount


# --- live: shortlist after the close -------------------------------------------------------

def _now() -> datetime:
    from tradingagents.utils.market_calendar import IST
    return datetime.now(IST).replace(tzinfo=None)


def run_shortlist(now: datetime | None = None, force: bool = False, notify: bool = True) -> dict:
    from backend.marketdata.candles import get_candles
    from backend.marketdata.instruments import fno_universe
    from backend.signals.cash_swing import (_finish_run, _save, _start_run, avg_turnover, data_quality,
                                            ensure_scan_tables, expected_last_daily_bar)
    from backend.signals.fno import exchange_days_after
    from backend.system_state import is_paused
    from tradingagents.utils.market_calendar import NSE

    ensure_table()
    ensure_scan_tables()
    now = now or _now()
    cfg = settings()
    if not cfg["enabled"]:
        return {"status": "skipped", "reason": "NR7 disabled in config"}
    if is_paused():
        return {"status": "skipped", "reason": "paused"}
    signal_day = expected_last_daily_bar(now)
    expire_old(now.date())
    run_id = _start_run(signal_day.isoformat(), now, segment=DAILY_SCAN)
    watch_days = exchange_days_after(NSE, signal_day, cfg["watch_sessions"])
    rows, found = [], []
    for stock in fno_universe(now.date()):
        sym = stock["symbol"]
        base = {"symbol": sym, "setup": SETUP}
        if not stock["spot_token"]:
            rows.append({**base, "valid": False, "reject_reason": "no spot instrument"})
            continue
        daily = get_candles(stock["spot_token"], "day", limit=120)
        daily = [b for b in daily if b["ts"][:10] <= signal_day.isoformat()]
        problem = data_quality(daily, signal_day, min_bars=60)
        if problem:
            rows.append({**base, "valid": False, "reject_reason": f"daily data: {problem}"})
            continue
        turnover_cr = avg_turnover(daily) / 1e7
        if turnover_cr < cfg["min_turnover_cr"]:
            rows.append({**base, "valid": False, "reject_reason":
                         f"turnover ₹{turnover_cr:.0f} cr < ₹{cfg['min_turnover_cr']:g} cr"})
            continue
        res = find_nr7(daily, cfg, turnover_cr)
        if not res["nr7"]:
            if res.get("high") is not None:      # an NR7, but too wide to count
                rows.append({**base, "valid": False, "reject_reason": res["reason"], "score": res["score"],
                             "factors": res["factors"], "range_atr": res["range_atr"]})
            continue
        item = {**base, **res, "turnover_cr": round(turnover_cr, 1), "valid": True,
                "entry": res["high"], "stop": res["low"],
                "pattern": f"NR7{'-ID' if res['inside_bar'] else ''} · {res['trend']} trend · "
                           f"long above {res['high']:g} / short below {res['low']:g}"}
        if res["score"] < cfg["min_score"]:
            item.update(valid=False, reject_reason=f"score {res['score']:.0f} < {cfg['min_score']:g}")
        rows.append(item)
        if item["valid"]:
            found.append(item)
    found.sort(key=lambda r: r["score"], reverse=True)
    chosen = found[:cfg["shortlist_size"]]
    for i, r in enumerate(chosen, 1):
        r["shortlisted"] = True
        r["rank"] = i
    for r in found[cfg["shortlist_size"]:]:
        r["reject_reason"] = f"ranked below the top {cfg['shortlist_size']}"
    _save(run_id, signal_day.isoformat(), [r for r in rows if r.get("setup")], segment=DAILY_SCAN)
    with get_db() as conn:
        for r in chosen:
            conn.execute(
                """INSERT OR IGNORE INTO nr7_watch (symbol, signal_date, watch_until, high, low, close, atr,
                   range_atr, inside_bar, vol_ratio, trend, score, factors, rank) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (r["symbol"], signal_day.isoformat(), watch_days[-1].isoformat(), r["high"], r["low"], r["close"],
                 r["atr"], r["range_atr"], int(r["inside_bar"]), r["vol_ratio"], r["trend"], r["score"],
                 json.dumps(r["factors"]), r["rank"]))
    alert = None
    shadow = get_config().global_.is_shadow(SEGMENT, SETUP)    # shadow: watchlist not sent either
    if chosen and notify and cfg["alert_watchlist"] and not shadow:
        alert = send_watchlist(chosen, signal_day, watch_days)
    return _finish_run(run_id, "ok", {
        "signal_date": signal_day.isoformat(), "nr7_found": len(found) + sum(
            1 for r in rows if r.get("range_atr") and not r.get("valid")),
        "shortlisted": [r["symbol"] for r in chosen], "watch_until": watch_days[-1].isoformat(),
        "alert": alert, "rule_version": get_config().rule_version})


def build_watchlist_alert(chosen: Sequence[dict], signal_day: date, watch_days: Sequence[date]) -> str:
    lines = [f"<b>NR7 watchlist</b> (NR7 on {signal_day:%d %b}; watched on 1H "
             f"{watch_days[0]:%d %b}–{watch_days[-1]:%d %b})",
             "Trade only on a 1H close beyond the level — you'll get a separate trade alert."]
    for r in chosen:
        tag = "NR7-ID" if r["inside_bar"] else "NR7"
        lines.append(f"{r['rank']}. <b>{html.escape(r['symbol'])}</b> {tag} · {r['trend']} trend · "
                     f"long above {r['high']:g} / short below {r['low']:g} · range {r['range_atr']:.2f} ATR · "
                     f"score {r['score']:.0f}")
    return "\n".join(lines)


def send_watchlist(chosen: Sequence[dict], signal_day: date, watch_days: Sequence[date]) -> str:
    from backend.notifications.telegram import TelegramConfigError, TelegramSendError, send_html_message
    try:
        send_html_message(build_watchlist_alert(chosen, signal_day, watch_days))
        return "sent"
    except TelegramConfigError as exc:
        return f"not sent: {exc}"
    except TelegramSendError as exc:
        log.warning("NR7 watchlist alert failed: %s", exc)
        return f"failed: {exc}"


# --- live: 1H trigger ----------------------------------------------------------------------

def run_trigger(now: datetime | None = None, client=None, force: bool = False) -> dict:
    from backend.decision.config import lots_within_risk
    from backend.journal.store import add_records as journal_add
    from backend.marketdata.candles import get_candles
    from backend.marketdata.instruments import active_future, ban_status, spot_instrument
    from backend.signals import events
    from backend.signals.cash_swing import _finish_run, _save, _start_run, ensure_scan_tables
    from backend.signals.fno import (_journal_row, _x, check_spreads, exchange_days_after,
                                     last_session_before, latest_hourly_bar_start)
    from backend.signals.regime import current_regime
    from backend.signals.selection import choose_shortlist, open_positions
    from backend.system_state import is_paused
    from tradingagents.utils.market_calendar import NSE, session_windows

    ensure_table()
    ensure_scan_tables()
    now = now or _now()
    cfg = settings()
    if not cfg["enabled"]:
        return {"status": "skipped", "reason": "NR7 disabled in config"}
    if is_paused():
        return {"status": "skipped", "reason": "paused"}
    today = now.date()
    windows = session_windows(NSE, today)
    if not windows:
        return {"status": "skipped", "reason": "NSE closed today"}
    watched = [w for w in watchlist(today) if w["status"] == "watching"]
    if not watched:
        return {"status": "skipped", "reason": "no NR7 stock on the watchlist today"}
    bar_start = latest_hourly_bar_start(NSE, now)
    if bar_start is None:
        return {"status": "skipped", "reason": "no completed 1H bar yet"}
    close_dt = datetime.combine(today, windows[-1][1])
    signal_end = min(bar_start + timedelta(hours=1), close_dt)
    last_min = int(_x(SEGMENT, "no_entry_last_minutes", 30))
    first_min = int(_x(SEGMENT, "no_entry_first_minutes", 15))
    cutoff = close_dt - timedelta(minutes=last_min)
    if signal_end >= cutoff and not force:
        return {"status": "skipped", "reason": f"entry window would start in the last {last_min} minutes"}
    if signal_end < datetime.combine(today, windows[0][0]) + timedelta(minutes=first_min):
        return {"status": "skipped", "reason": f"inside the first {first_min} minutes"}

    run_id = _start_run(today.isoformat(), now, segment=TRIGGER_SCAN)
    nifty = spot_instrument("NIFTY")
    nifty_daily = get_candles(nifty["instrument_token"], "day", limit=300) if nifty else []
    regime = current_regime([b for b in nifty_daily if b["ts"][:10] < today.isoformat()])["regime"] \
        if nifty_daily else None
    hold = exchange_days_after(NSE, today - timedelta(days=1), cfg["max_hold_trading_days"])
    market = events.market_events_between(hold[0], hold[-1], kinds=("RBI", "BUDGET"))
    market_note = (", ".join(f"{e['event']} {e['date']}" for e in market["events"]) + " inside the holding window") \
        if market.get("events") else None
    ban = ban_status(today)
    banned = set(ban["symbols"])
    rows, results = [], {}
    for w in watched:
        sym = w["symbol"]
        spot = spot_instrument(sym)
        fut = active_future(sym, today=today)
        base = {"symbol": sym, "segment": SEGMENT, "setup": SETUP, "score": w["score"], "factors": w["factors"],
                "regime": regime}
        if not spot or not fut:
            results[sym] = "no spot or active future"
            continue
        hourly = get_candles(spot["instrument_token"], "60minute", limit=60)
        after = [b for b in hourly if b["ts"][:10] > w["signal_date"]]
        bar = next((b for b in after if b["ts"][:16] == bar_start.isoformat()[:16]), None)
        if not bar:
            results[sym] = f"no 1H spot bar at {bar_start:%H:%M} yet"
            continue
        earlier = [b for b in after if b["ts"] < bar["ts"]]
        t = trigger(w, bar, earlier, cfg)
        if t["status"] == "none":
            results[sym] = f"inside the NR7 range ({w['low']:g}–{w['high']:g})"
            continue
        if t["status"] == "expired":
            _update(w["id"], status="expired", reason=t["reason"])
            results[sym] = t["reason"]
            continue
        trig_ts = bar_start.isoformat(timespec="seconds")
        if t["status"] == "reject":
            _update(w["id"], status="rejected", direction=t.get("direction"), trigger_ts=trig_ts, reason=t["reason"])
            rows.append({**base, "direction": t.get("direction"), "valid": False, "reject_reason": t["reason"]})
            results[sym] = t["reason"]
            continue

        def reject(reason: str, direction=t["direction"]) -> None:
            _update(w["id"], status="rejected", direction=direction, trigger_ts=trig_ts, reason=reason)
            rows.append({**base, "direction": direction, "valid": False, "reject_reason": reason,
                         "tradingsymbol": fut["tradingsymbol"]})
            results[sym] = reason

        if ban["status"] != "ok":
            reject("F&O ban list not verified today")
            continue
        if sym in banned:
            reject("in F&O ban")
            continue
        expiry = date.fromisoformat(fut["expiry"])
        if expiry <= today:
            reject("contract expires today")
            continue
        fut_hourly = get_candles(fut["instrument_token"], "60minute", limit=200)
        fbar = next((b for b in fut_hourly if b["ts"][:16] == bar_start.isoformat()[:16]), None)
        if not fbar:
            reject(f"no 1H bar of {fut['tradingsymbol']} at {bar_start:%H:%M}")
            continue
        lv = futures_levels(t["direction"], fbar["close"], t["risk_pct"], cfg["min_rr"])
        fut_atr = atr([b for b in fut_hourly if b["ts"] <= fbar["ts"]], 14)[-1]
        lot_risk = lv["risk_per_unit"] * fut["lot_size"]
        lots, size_note = lots_within_risk(SEGMENT, lot_risk, sym)
        if lots < 1:
            reject(size_note or f"1 lot risks ₹{lot_risk:,.0f}, more than the per-trade limit")
            continue
        notes = [n for n in (market_note, events.results_note(sym, hold[0], hold[-1])) if n]
        row = {**base, **lv, "direction": t["direction"], "valid": True, "trackable": True,
               "token": fut["instrument_token"], "tradingsymbol": fut["tradingsymbol"], "expiry": fut["expiry"],
               "lots": lots, "value_per_point": fut["lot_size"], "atr": fut_atr,
               "lot_risk_pct": round(100 * lot_risk / get_config().global_.capital, 2),
               "size_note": size_note, "event_note": "; ".join(notes) or None,
               "stop_type": f"other side of the NR7 bar ± {cfg['stop_buffer_atr']:g} daily ATR",
               "pattern": f"NR7{'-ID' if w['inside_bar'] else ''} of {w['signal_date']}: 1H close "
                          f"{t['entry_spot']:g} {'above' if t['direction'] == 'long' else 'below'} "
                          f"{t['level']:g} (spot)",
               "watch_id": w["id"],
               "stages": [stage("eligibility", "pass"),
                          stage("setup", "pass", f"NR7 {t['direction']} trigger",
                                nr7_high=w["high"], nr7_low=w["low"], extension_atr=t["extension_atr"]),
                          stage("sizing", "pass", lots=lots)]}
        rows.append(row)
        results[sym] = f"{t['direction']} trigger at {t['entry_spot']:g}"

    tracked = [r for r in rows if r.get("trackable")]
    if tracked:
        from backend.brokers.kite import get_authenticated_client
        try:
            client = client or get_authenticated_client()
            spreads = check_spreads(client, sorted({f"NFO:{r['tradingsymbol']}" for r in tracked}))
        except Exception:
            spreads = {}
        max_spread = float(_x(SEGMENT, "max_spread_pct", 0.1))
        for r in tracked:
            spread = spreads.get(f"NFO:{r['tradingsymbol']}")
            r["spread_pct"] = spread
            if spread is None or spread > max_spread:
                reason = "liquidity not verified" if spread is None else f"bid-ask spread {spread:.2f}% > {max_spread}%"
                r.update(trackable=False, valid=False, reject_reason=reason)
                _update(r["watch_id"], status="rejected", direction=r["direction"],
                        trigger_ts=bar_start.isoformat(timespec="seconds"), reason=reason)
                results[r["symbol"]] = reason
            else:
                r["stages"].append(stage("liquidity", "pass", spread_pct=spread))
    ranked = sorted((r for r in rows if r.get("valid") and r.get("trackable")), key=lambda r: r["score"], reverse=True)
    g = get_config().global_
    busy = open_positions({SEGMENT}, live_only=True) if g.limits.one_open_trade_per_instrument else set()
    choose_shortlist(ranked, None, lambda r: SEGMENT, busy=busy)
    fill_until = min(signal_end + timedelta(hours=cfg["entry_valid_bars"]), cutoff)
    records = []
    for r in rows:
        if not r.get("trackable"):
            continue
        selected = bool(r.get("shortlisted"))
        r["stages"] += [stage("ai_panel", "pending" if selected else "not_sent"),
                        stage("final_approval", "pending" if selected else "not_applicable")]
        exit_by = min(hold[-1], last_session_before(NSE, date.fromisoformat(r["expiry"]), today))
        rec = _journal_row(r, today, bar_start, fill_until, exit_by, NSE)
        rec["extra"].update({"nr7_signal_date": next(w["signal_date"] for w in watched if w["id"] == r["watch_id"]),
                             "watch_id": r["watch_id"]})
        records.append(rec)
        _update(r["watch_id"], status="triggered", direction=r["direction"],
                trigger_ts=bar_start.isoformat(timespec="seconds"), journal_decision=rec["decision"],
                reason=r.get("reject_reason"))
    _save(run_id, today.isoformat(), rows, segment=TRIGGER_SCAN)
    journal_add(records)
    panel = None
    if records:
        from backend.journal.panel import review_after_scan
        panel = review_after_scan(now)    # AI review + Telegram alert for the triggered trades
    return _finish_run(run_id, "ok", {
        "signal_bar": bar_start.isoformat(timespec="minutes"), "watched": len(watched), "results": results,
        "triggers": [r["symbol"] for r in rows if r.get("trackable")], "journal_records": len(records),
        "ai_panel": panel, "rule_version": get_config().rule_version})
