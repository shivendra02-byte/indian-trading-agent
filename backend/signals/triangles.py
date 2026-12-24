"""Ascending and descending triangles on daily bars, NIFTY 500 (asked 24 Dec 2026). On trial (shadow).

Rules from the StockCharts ChartSchool and Vantage guides; every number is ours and is in
``instruments.triangle`` (config/decision_engine.yaml), fixed before the first backtest.

* **Line**: at least ``min_touches`` separate highs within ``flat_tol_pct`` of the highest of them, a
  pullback of at least ``min_pullback_atr`` ATR between two touches (less = one touch).
* **Lows**: the lowest low after each touch; at least ``min_lows``, every one above the one before.
  One low at or below the previous one ends the pattern.
* **Narrowing**: the last low is at most ``max_last_gap`` of the triangle's height below the line.
* **Length** ``min_bars``-``max_bars`` from the first touch, after a rise of at least ``prior_move_pct``
  in the ``prior_bars`` before it.
* **Forming**: all of that with no close beyond the line yet → the shortlist on the Today page.
* **Breakout**: the first daily close beyond the line → a trade for the next session: a limit up to
  ``entry_buffer_pct`` beyond the close, stop ``stop_buffer_atr`` ATR beyond the last low (or the breakout
  bar's own low), target = the line plus the triangle's height, skipped when that is under ``min_rr`` R.
  Volume is recorded and scored, never required.

Descending triangles are the mirror image, for shorts. A share can't be held short overnight, so only F&O
stocks get a trade (the active future, out before it expires); in others the pattern is shown as a warning.
A broken ascending triangle is not a descending one: each needs its own shape.

Since 24 Dec 2026 ``trades: false``: the evening scan only lists forming triangles and breakouts. Auto-Tune run 5
lost money after costs with every version but one (that one on 48 later trades, and not without its best stock).

``signals()`` is pure and point in time; the backtest (``backend/backtest/triangles.py``) uses it too.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from types import SimpleNamespace
from typing import Sequence

SEGMENT = "triangle"
ASC, DESC = "asc_triangle", "desc_triangle"
SETUPS = (ASC, DESC)
BOOK = {ASC: SEGMENT, DESC: "stock_futures"}     # journal segment of each side


def settings() -> dict:
    from backend.decision.config import instrument_or_live
    inst = instrument_or_live(SEGMENT)
    x = inst.model_extra or {}
    g = lambda k, d: type(d)(x.get(k, d))  # noqa: E731
    return {"inst": inst, "enabled": inst.enabled, "trades": bool(x.get("trades", True)), "per_scan": inst.shortlist_per_scan,
            "min_history": inst.min_primary_bars, "max_hold": inst.max_hold_trading_days,
            "swing_bars": g("swing_bars", 3), "min_touches": g("min_touches", 2), "min_lows": g("min_lows", 2),
            "flat_tol": g("flat_tol_pct", 1.5) / 100, "min_pullback_atr": g("min_pullback_atr", 1.0),
            "max_last_gap": g("max_last_gap", 0.75), "min_bars": g("min_bars", 20), "max_bars": g("max_bars", 126),
            "prior_move": g("prior_move_pct", 10.0) / 100, "prior_bars": g("prior_bars", 60),
            "stop_buffer_atr": g("stop_buffer_atr", 0.25), "max_stop_pct": g("max_stop_pct", 10.0) / 100,
            "min_rr": g("min_rr", 1.5), "entry_buffer": g("entry_buffer_pct", 0.5) / 100,
            "short_max_hold": g("short_max_hold_days", 20), "volume_avg_days": g("volume_avg_days", 50),
            "min_turnover": g("min_turnover_cr", 50.0) * 1e7, "watch_max": g("watch_max", 40),
            "watch_within": g("watch_within_pct", 8.0) / 100,
            "retest_bars": g("retest_bars", 15), "false_breakout_bars": g("false_breakout_bars", 10),
            "plain_lookback": g("plain_lookback", 40),
            # tested by Auto-Tune (24 Dec 2026), off in the live settings: 0 = off
            "min_volume_ratio": g("min_volume_ratio", 0.0),      # breakout volume at least this many times normal
            "stop_line_atr": g("stop_line_atr", 0.0),            # stop this many ATR inside the line, not under the last low
            "target_r": g("target_r", 0.0),                      # fixed target in R instead of line + height
            "entry": g("entry", "breakout")}                     # backtest only: "retest" waits for the return to the line


class Side:
    """One direction's view of the bars: for shorts prices are negated, so "high" is always the side of the
    line and every rule is written once."""

    def __init__(self, bars: Sequence[dict], long: bool, cfg: dict, atr: Sequence[float | None]):
        self.bars, self.long, self.s, self.cfg, self.atr = bars, long, 1 if long else -1, cfg, atr
        self.high = [b["high"] if long else -b["low"] for b in bars]
        self.low = [b["low"] if long else -b["high"] for b in bars]
        self.close = [self.s * b["close"] for b in bars]
        k = cfg["swing_bars"]
        self.peaks = [i for i in range(k, len(bars) - k)      # known only k bars later
                      if self.high[i] == max(self.high[i - k:i + k + 1]) and self.high[i] > self.high[i - 1]]

    def triangle(self, t: int) -> dict | None:
        """The widest valid triangle made of bars before ``t`` (its line and lows), or None."""
        cfg, hi, lo, a = self.cfg, self.high, self.low, self.atr[t - 1] if t else None
        if not a:
            return None
        first_ok = max(t - cfg["max_bars"], cfg["swing_bars"])
        for f in self.peaks:
            if f < first_ok:
                continue
            if f > t - cfg["min_bars"]:
                break
            line = max(hi[f:t])
            tol = cfg["flat_tol"] * abs(line)
            if hi[f] < line - tol:
                continue
            if hi[f] - min(lo[max(0, f - cfg["prior_bars"]):f + 1]) < cfg["prior_move"] * abs(line):
                continue
            touches, lows, last = [f], [], f
            for p in [p for p in self.peaks if f < p <= t - 1 - cfg["swing_bars"] and hi[p] >= line - tol]:
                between = min(lo[last + 1:p], default=line)
                if line - between >= cfg["min_pullback_atr"] * a:
                    touches.append(p)
                    lows.append(between)
                last = p                                  # a shallow dip: still the same touch
            after = min(lo[last + 1:t], default=line)
            if line - after >= cfg["min_pullback_atr"] * a:
                lows.append(after)
            if max(self.close[f + 1:t]) > max(hi[p] for p in touches):
                continue                                  # it already broke out: only the first close counts
            if len(touches) < cfg["min_touches"] or len(lows) < cfg["min_lows"]:
                continue
            if any(b <= x for x, b in zip(lows, lows[1:])):
                continue
            height = line - lows[0]
            if line - lows[-1] > cfg["max_last_gap"] * height:
                continue
            return {"line": line, "height": height, "last_low": lows[-1], "first": f, "touches": len(touches),
                    "lows": len(lows), "bars": t - f}
        return None

    def broke_out(self, t: int) -> bool:
        """Cheap test before the shape: a close beyond every high of the last ``min_bars`` bars."""
        n = self.cfg["min_bars"]
        return t > n and self.close[t] > max(self.high[t - n:t])

    def trade(self, t: int, tri: dict) -> dict:
        """Levels of a trade placed after bar ``t``'s close (real prices), or ``{"reject": why}``."""
        cfg, a, s = self.cfg, self.atr[t], self.s
        if not a:
            return {"reject": "ATR not available"}
        entry = self.close[t] + cfg["entry_buffer"] * abs(self.close[t])
        stop = (tri["line"] - cfg["stop_line_atr"] * a if cfg["stop_line_atr"]
                else min(tri["last_low"], self.low[t]) - cfg["stop_buffer_atr"] * a)
        risk = entry - stop
        target = entry + cfg["target_r"] * risk if cfg["target_r"] else tri["line"] + tri["height"]
        rr = (target - entry) / risk
        levels = {"entry": round(s * entry, 2), "stop": round(s * stop, 2), "target": round(s * target, 2),
                  "rr": round(rr, 2), "atr": round(a, 4)}
        if risk > cfg["max_stop_pct"] * abs(entry):
            return {**levels, "reject": f"stop {100 * risk / abs(entry):.1f}% away (max {100 * cfg['max_stop_pct']:g}%)"}
        if cfg["min_volume_ratio"]:
            v = volume_ratio(self.bars, t, cfg["volume_avg_days"])
            if not v or v < cfg["min_volume_ratio"]:
                return {**levels, "reject": f"volume only {v or 0:.1f}x normal (min {cfg['min_volume_ratio']:g}x)"}
        if rr < cfg["min_rr"]:
            return {**levels, "reject": f"target only {rr:.1f}R away (min {cfg['min_rr']:g}R): too late or too small"}
        return levels

    def pattern(self, t: int, tri: dict) -> dict:
        """The triangle in real prices, as stored and shown."""
        s = self.s
        return {"kind": ASC if self.long else DESC, "line": round(s * tri["line"], 2), "height": round(tri["height"], 2),
                "last_low": round(s * tri["last_low"], 2), "since": self.bars[tri["first"]]["ts"][:10],
                "touches": tri["touches"], "lows": tri["lows"], "bars": tri["bars"],
                "volume_ratio": volume_ratio(self.bars, t, self.cfg["volume_avg_days"])}


def volume_ratio(bars: Sequence[dict], t: int, n: int) -> float | None:
    past = [b.get("volume") or 0 for b in bars[max(0, t - n):t]]
    avg = sum(past) / len(past) if past else 0
    return round((bars[t].get("volume") or 0) / avg, 2) if avg else None


def sides(bars: Sequence[dict], cfg: dict) -> tuple[Side, Side]:
    from backend.signals.indicators import atr
    a = atr(list(bars), 14)
    return Side(bars, True, cfg, a), Side(bars, False, cfg, a)


def score(p: dict, rr: float) -> dict:
    """Ranks breakouts of one evening; it blocks nothing."""
    v = p.get("volume_ratio") or 0
    factors = {"volume": 35 if v >= 2 else 27 if v >= 1.5 else 17 if v >= 1 else 8,
               "touches": 25 if p["touches"] >= 4 else 20 if p["touches"] == 3 else 12,
               "rr": 25 if rr >= 3 else 20 if rr >= 2 else 12,
               "length": 15 if 21 <= p["bars"] <= 63 else 10}
    return {"factors": factors, "score": float(sum(factors.values()))}


def check(bars: Sequence[dict], cfg: dict) -> list[dict]:
    """What the last bar shows, per side: ``state`` forming or breakout (with its trade)."""
    t, out = len(bars) - 1, []
    for side in sides(bars, cfg):
        tri = side.triangle(t) if side.broke_out(t) else None
        if tri and side.close[t] > tri["line"]:
            p = side.pattern(t, tri)
            tr = side.trade(t, tri)
            out.append({"state": "breakout", "pattern": p, **tr, **score(p, tr.get("rr") or 0)})
            continue
        tri = side.triangle(t + 1)                        # today's bar is part of a triangle still forming
        if tri and side.close[t] <= tri["line"]:
            p = side.pattern(t, tri)
            away = (tri["line"] - side.close[t]) / abs(side.close[t])
            if away <= cfg["watch_within"]:
                out.append({"state": "forming", "pattern": p, "away_pct": round(100 * away, 2),
                            "target": round(side.s * (tri["line"] + tri["height"]), 2),
                            "stop": round(side.s * (tri["last_low"] - cfg["stop_buffer_atr"] * side.atr[t]), 2)})
    return out


# --- evening scan -----------------------------------------------------------------------------------

def _universe(today: date) -> list[dict]:
    from backend.marketdata.cash_universe import cash_universe, nifty500_symbols
    members = set(nifty500_symbols())
    return [s for s in cash_universe(today) if s.get("spot_token") and (not members or s["symbol"] in members)]


def _open(setup: str) -> set[str]:
    from backend.journal.store import list_records
    return {r["symbol"] for r in list_records("setup = ? AND track_status IN ('pending', 'open')", (setup,), limit=5000)}


def _cash_record(c: dict, signal_date: date, days: list[date], cfg: dict, regime: str | None) -> dict:
    from backend.signals import events
    from backend.signals.setups import stage
    first, last = days[0], days[cfg["max_hold"] - 1]
    note = events.results_note(c["symbol"], first, last)
    return {"segment": SEGMENT, "symbol": c["symbol"], "instrument_token": c["token"], "exchange": "NSE",
            "signal_date": signal_date.isoformat(), "setup": ASC, "direction": "long", "regime": regime,
            "entry": c["entry"], "stop": c["stop"], "target": c["target"], "rr": c["rr"], "atr": c["atr"],
            "entry_date": first.isoformat(), "fill_until": f"{first.isoformat()}T15:30:00",
            "time_stop_date": last.isoformat(),
            "extra": {"token": c["token"], **({"event_note": note} if note else {})},
            "stages": [stage("eligibility", "pass"), stage("setup", "pass", "first close above the triangle"),
                       stage("ai_panel", "not_sent", "on trial: rules only"), stage("final_approval", "not_applicable")]}


def _futures_record(c: dict, signal_date: date, today: date, cfg: dict, regime: str | None, ban: dict) -> dict | None:
    from backend.signals.pattern_trades import futures_record
    buffer = cfg["entry_buffer"]
    close = c["entry"] / (1 - buffer)
    sig = {"pattern": DESC, "direction": "short", "signal_date": signal_date.isoformat(), "close": close,
           "stop": c["stop"], "risk": c["stop"] - close, "target_r": (close - c["target"]) / (c["stop"] - close),
           "atr": c["atr"], "detail": {}}
    rec = futures_record(sig, {"symbol": c["symbol"], "token": c["token"]},
                         SimpleNamespace(entry_sessions=1, max_hold_trading_days=cfg["short_max_hold"], score=c["score"]),
                         today, regime, ban)
    if rec:   # the same limit as the cash side: a little beyond the close, so an open near it still fills
        rec["entry"] = round(rec["entry"] * (1 - buffer), 2)
        rec["rr"] = c["rr"]
        rec["signal_ts"] = f"{signal_date.isoformat()}T15:30:00"
    return rec


def run_scan(now: datetime | None = None, force: bool = False) -> dict:
    """Evening scan: the shortlist of forming triangles and a trade for every confirmed breakout."""
    from backend.decision.config import get_config
    from backend.journal.store import add_records
    from backend.marketdata.candles import get_candles
    from backend.marketdata.cash_universe import min_turnover_for
    from backend.marketdata.instruments import ban_status
    from backend.signals import events
    from backend.signals.cash_swing import (IST, _finish_run, _save, _start_run, avg_turnover, data_quality,
                                            ensure_scan_tables, expected_last_daily_bar)
    from backend.signals.market_context import nifty_regime_on
    from backend.system_state import is_paused
    from tradingagents.utils.market_calendar import is_trading_day

    ensure_scan_tables()
    now = now or datetime.now(IST).replace(tzinfo=None)
    cfg = settings()
    if not cfg["enabled"]:
        return {"status": "skipped", "reason": "triangles disabled in config"}
    if is_paused():
        return {"status": "skipped", "reason": "paused"}
    if not is_trading_day(now.date()) and not force:
        return {"status": "skipped", "reason": "not an NSE trading day"}
    signal_date = expected_last_daily_bar(now)
    run_id = _start_run(signal_date.isoformat(), now, segment=SEGMENT)
    universe = _universe(now.date())
    if not universe:
        return _finish_run(run_id, "blocked", {"reason": "NIFTY 500 list or instrument master missing"})

    watch, hits, dropped = [], [], {"surveillance": 0, "data": 0, "turnover": 0}
    for stock in universe:
        if stock.get("surveillance"):
            dropped["surveillance"] += 1
            continue
        bars = get_candles(stock["spot_token"], "day", limit=300)
        if data_quality(bars, signal_date, min_bars=cfg["min_history"]):
            dropped["data"] += 1
            continue
        if avg_turnover(bars) < min_turnover_for(stock, cfg["min_turnover"]):
            dropped["turnover"] += 1
            continue
        for c in check(bars, cfg):
            row = {**c, "symbol": stock["symbol"], "token": stock["spot_token"], "fno": bool(stock.get("fno", True)),
                   "close": round(bars[-1]["close"], 2), "setup": c["pattern"]["kind"],
                   "direction": "long" if c["pattern"]["kind"] == ASC else "short"}
            row["tradeable"] = row["direction"] == "long" or row["fno"]
            (watch if c["state"] == "forming" else hits).append(row)
    watch.sort(key=lambda r: r["away_pct"])
    hits.sort(key=lambda r: -r["score"])

    regime = nifty_regime_on(signal_date.isoformat())
    days = events.trading_days_after(signal_date, max(cfg["max_hold"], 1))
    try:
        ban = ban_status(now.date())
    except Exception:       # no list stored: futures shorts are only tracked
        ban = {}
    busy = {s: _open(s) for s in SETUPS}
    records, given = [], {s: 0 for s in SETUPS}
    for r in hits:
        r["regime"], r["valid"], r["reject_reason"] = regime, False, r.get("reject")
        if not cfg["trades"]:               # 24 Dec 2026: shortlist only, no trades and no Telegram
            r["reject_reason"] = r["reject_reason"] or "shortlist only"
            continue
        if not r["reject_reason"] and not r["tradeable"]:
            r["reject_reason"] = "no futures in this stock: a short can't be held overnight"
        if not r["reject_reason"] and r["symbol"] in busy[r["setup"]]:
            r["reject_reason"] = "a triangle trade is already open in this stock"
        if r["reject_reason"]:
            continue
        rec = (_cash_record(r, signal_date, days, cfg, regime) if r["direction"] == "long"
               else _futures_record(r, signal_date, now.date(), cfg, regime, ban))
        if rec is None:
            r["reject_reason"] = "no active future"
            continue
        if rec.get("decision") == "soft_rejected":
            r["reject_reason"] = rec["reject_reason"]
        elif given[r["setup"]] >= cfg["per_scan"]:
            rec["decision"], rec["reject_reason"] = "not_selected", f"best {cfg['per_scan']} of the evening only"
            r["reject_reason"] = rec["reject_reason"]
        else:
            rec["decision"] = "shortlisted"
            r["valid"] = r["shortlisted"] = True
            given[r["setup"]] += 1
        rec.update(score=r["score"], factors=r["factors"], soft_checks=None, rule_version=get_config().rule_version)
        rec["extra"] = {**(rec.get("extra") or {}), "pattern": r["pattern"], "exit_rule": exit_rule()}
        records.append(rec)
    _save(run_id, signal_date.isoformat(), hits, segment=SEGMENT)
    if records:
        add_records(records)
    from backend.journal.panel import review_after_scan
    panel = review_after_scan(now)
    keep = ("symbol", "direction", "setup", "close", "away_pct", "stop", "target", "tradeable", "pattern")
    return _finish_run(run_id, "ok", {
        "signal_date": signal_date.isoformat(), "stocks": len(universe), "dropped": dropped, "forming": len(watch),
        "watch": [{k: r[k] for k in keep} for r in watch[:cfg["watch_max"]]],
        "breakouts": len(hits), "shortlisted": [r["symbol"] for r in hits if r.get("shortlisted")],
        "refused": [{"symbol": r["symbol"], "direction": r["direction"], "reason": r["reject_reason"]}
                    for r in hits if r.get("reject_reason")][:20],
        "ai_panel": panel, "rule_version": get_config().rule_version})


def exit_rule() -> dict:
    """The triangle's own exit, stored on every trade (shorts live in the stock-futures book, whose 1H trail
    and early exit don't fit a daily pattern)."""
    inst = settings()["inst"]
    return inst.exit_management.model_dump() if inst.exit_management else {"mode": "fixed"}


def today_view() -> dict:
    """The Today page: the last scan's shortlist and every triangle trade that is waiting or open."""
    from backend.db import get_db
    from backend.journal.store import list_records
    from backend.journal.tracker import _size
    from backend.marketdata.candles import get_candles
    from backend.signals.cash_swing import ensure_scan_tables, latest_run
    ensure_scan_tables()
    with get_db() as conn:
        ok = conn.execute("SELECT detail FROM scan_runs WHERE segment = ? AND status = 'ok' ORDER BY id DESC LIMIT 1",
                          (SEGMENT,)).fetchone()
    last = latest_run(segment=SEGMENT)
    detail = json.loads(ok[0] or "{}") if ok else {}      # a scan that failed keeps the last good shortlist
    trades = []
    for r in list_records("setup IN (?, ?) AND decision IN ('shortlisted', 'approved') "
                          "AND track_status IN ('pending', 'open')", SETUPS, limit=100):
        extra, s = r.get("extra") or {}, 1 if r["direction"] == "long" else -1
        fill = r.get("fill_price")
        ref = fill or r["entry"]
        risk = s * (ref - r["stop"])
        qty = _size(r, ref, risk)[0] if risk > 0 else 0
        bars = get_candles(r["instrument_token"], "day" if r["segment"] == SEGMENT else "60minute", limit=1)
        price = bars[-1]["close"] if bars and r["track_status"] == "open" else None
        trades.append({"id": r["id"], "symbol": r["symbol"], "contract": extra.get("tradingsymbol"),
                       "direction": r["direction"], "status": r["track_status"], "signal_date": r["signal_date"],
                       "entry": r["entry"], "valid_until": r["fill_until"], "fill_price": fill, "stop": r["stop"],
                       "target": r["target"], "rr": r["rr"], "qty": qty,
                       "unit": "shares" if r["segment"] == SEGMENT else "lots", "price": price,
                       "price_at": bars[-1]["ts"] if price is not None else None,
                       "r": round(s * (price - fill) / risk, 2) if price is not None and fill and risk > 0 else None,
                       "line": (extra.get("pattern") or {}).get("line"), "user_action": r.get("user_action"),
                       "note": extra.get("event_note")})
    return {"trades_on": settings()["trades"], "signal_date": detail.get("signal_date"), "stocks": detail.get("stocks"), "watch": detail.get("watch") or [],
            "forming": detail.get("forming", 0), "refused": detail.get("refused") or [], "trades": trades,
            "last_run": {"status": last["status"], "reason": last["detail"].get("reason"),
                         "at": last.get("started_at")} if last else None}
