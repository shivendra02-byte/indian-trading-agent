"""Splits and bonuses in the stored prices (31 Dec 2026).

Kite's history is adjusted for a split or bonus, but the candle sync only adds new bars: the bars stored before the
event stayed at the old price, so a 1:1 bonus read as a 50% crash (TECHM, 30 Nov 2026: a false short in the 4H book).
Every scan that reads a stock's own bars was affected.

After each sync of the NSE stocks, ``check()`` looks for a price jump between two neighbouring bars and downloads that
stock's stored series again. If the old bars come back at a different price, it was a split or bonus (``adjusted``;
the ratio is measured, never guessed). If they come back the same, the move was real (PATANJALI, 30 Dec 2026). Until
Kite has adjusted its history the jump is ``checking``: tried again on every sync that day, then once a day.

The futures contracts keep their own prices at Kite, so their stored bars before the event are scaled by the same ratio.
A trade opened before the event keeps its own entry, stop and target: ``in_old_prices()`` turns the bars back for it.
"""

from __future__ import annotations

import logging
import math
import statistics
import time as _time
from datetime import date, datetime, timedelta
from typing import Callable, Sequence

from backend.db import get_db
from backend.marketdata.candles import INTERVALS, REQUEST_GAP_SECONDS, _naive_ist, completed, ensure_marketdata_tables
from tradingagents.utils.market_calendar import NSE

log = logging.getLogger(__name__)

MIN_MOVE = 0.15          # |ln(open / previous close)| that is looked at; a 1:5 bonus is 0.18
SAME = 0.05              # the old bars came back within this of the stored ones: not adjusted
GIVE_UP_DAYS = 10        # still not adjusted after this many days: a real move
PER_RUN = 10             # stocks downloaded again in one sync; the rest follow in the next one
MIN_KEEP = 0.9           # a new download with fewer bars than this share of the stored ones is not used
USUAL = (1 / 2, 1 / 3, 2 / 3, 1 / 4, 3 / 4, 1 / 5, 2 / 5, 3 / 5, 4 / 5, 1 / 6, 5 / 6, 1 / 10, 1 / 20)
SPOT = {"60minute": "60minute", "day": "day", "10minute": "10minute", "15minute": "15minute", "day_long": "day"}   # stored as -> Kite's


def ensure_tables() -> None:
    ensure_marketdata_tables()
    with get_db() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS price_jumps (
            token INTEGER NOT NULL, symbol TEXT NOT NULL, day TEXT NOT NULL, ratio REAL NOT NULL,
            verdict TEXT NOT NULL, ex_day TEXT, checked_at TEXT NOT NULL, PRIMARY KEY (token, day))""")
        conn.execute("CREATE TABLE IF NOT EXISTS price_jump_scans (token INTEGER PRIMARY KEY, upto TEXT NOT NULL)")


def _bars(conn, token: int, interval: str, since: str = "") -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT ts, open, close FROM candles WHERE instrument_token = ? AND interval = ? "
                                          "AND ts >= ? ORDER BY ts", (int(token), interval, since))]


def jumps(bars: Sequence[dict]) -> list[tuple[str, float]]:
    """(time of the bar, open ÷ previous close) of every jump of ``MIN_MOVE`` or more."""
    out = []
    for a, b in zip(bars, bars[1:]):
        if a["close"] > 0 and b["open"] > 0 and abs(math.log(b["open"] / a["close"])) >= MIN_MOVE:
            out.append((b["ts"], b["open"] / a["close"]))
    return out


def _usual(ratio: float) -> bool:
    return any(abs(ratio / u - 1) <= 0.02 or abs(ratio * u - 1) <= 0.02 for u in USUAL)


def _download(client, token: int, stored: str, now: datetime, sleep: Callable[[float], None]) -> tuple[dict, dict] | None:
    """(old closes, new closes) by time after replacing one stored series; None when nothing usable came back."""
    kite = SPOT[stored]
    with get_db() as conn:
        old = {b["ts"]: b["close"] for b in _bars(conn, token, stored)}
    if not old:
        return None
    rows, cursor = {}, datetime.fromisoformat(min(old))
    end = min(now, datetime.fromisoformat(max(old)) + timedelta(days=1)) if stored == "day_long" else now
    while cursor < end:
        stop = min(cursor + timedelta(days=INTERVALS[kite][1]), end)
        for r in client.historical_data(token, cursor, stop, kite, continuous=False, oi=False) or []:
            rows[_naive_ist(r["date"]).isoformat(timespec="seconds")] = r
        cursor = stop
        sleep(REQUEST_GAP_SECONDS)
    done = completed(rows.values(), kite, NSE, now)
    if len(done) < MIN_KEEP * len(old):
        return None
    values = [(int(token), stored, _naive_ist(r["date"]).isoformat(timespec="seconds"), float(r["open"]), float(r["high"]),
               float(r["low"]), float(r["close"]), int(r.get("volume") or 0)) for r in done]
    with get_db() as conn:                      # one transaction: never half a series
        conn.execute("DELETE FROM candles WHERE instrument_token = ? AND interval = ?", (int(token), stored))
        conn.executemany("INSERT INTO candles (instrument_token, interval, ts, open, high, low, close, volume) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", values)
    return old, {v[2]: v[6] for v in values}


def _change(old: dict, new: dict, jump_ts: str) -> tuple[float, str] | None:
    """(ratio, first day at the new price) when the bars before the jump came back changed, else None."""
    common = sorted(ts for ts in old if ts in new and old[ts] > 0)
    before = [new[ts] / old[ts] for ts in common if ts < jump_ts][-5:]
    if not before:
        return None
    ratio = statistics.median(before)
    if abs(ratio - 1) <= SAME:
        return None
    # the last sync may already have stored the final old bar at its new price, so the jump can sit one bar early:
    # the event is at the first bar of a day
    first = {}
    for ts in common:
        first.setdefault(ts[:10], ts)
    ex = next((d for d in sorted(first) if first[d] >= jump_ts), jump_ts[:10])
    return ratio, ex


def _scale_contracts(symbol: str, ratio: float, ex_day: str) -> None:
    """Futures of the stock: stored bars before the event at the new price (contract volume and OI are in shares)."""
    lo, hi = ((date.fromisoformat(ex_day) + timedelta(days=d)).isoformat() for d in (-1, 5))
    with get_db() as conn:
        tokens = [r[0] for r in conn.execute("SELECT instrument_token FROM instruments WHERE segment = 'NFO-FUT' AND name = ?", (symbol,))]
        for token in tokens:
            for (interval,) in conn.execute("SELECT DISTINCT interval FROM candles WHERE instrument_token = ?", (token,)).fetchall():
                at = next((ts for ts, r in jumps(_bars(conn, token, interval)) if lo <= ts[:10] <= hi and abs(math.log(r / ratio)) < 0.1), None)
                if at:
                    conn.execute("UPDATE candles SET open = open * ?, high = high * ?, low = low * ?, close = close * ?, "
                                 "volume = volume / ?, oi = oi / ? WHERE instrument_token = ? AND interval = ? AND ts < ?",
                                 (ratio, ratio, ratio, ratio, ratio, ratio, token, interval, at))


def _due(known: dict | None, now: datetime) -> bool:
    if known is None:
        return True
    if known["verdict"] != "checking":
        return False
    return known["day"] == now.date().isoformat() or known["checked_at"][:10] < now.date().isoformat()


def check(client, stocks: list[tuple[str, int]], now: datetime, sleep: Callable[[float], None] = _time.sleep) -> dict:
    """``stocks``: (symbol, spot token). Returns ``{adjusted: [...], checking: [...], real: n}`` of this run."""
    ensure_tables()
    out: dict = {"adjusted": [], "checking": [], "real": 0, "left": 0}
    used, today = 0, now.date().isoformat()
    for symbol, token in stocks:
        with get_db() as conn:
            row = conn.execute("SELECT upto FROM price_jump_scans WHERE token = ?", (token,)).fetchone()
            known = {r["day"]: dict(r) for r in conn.execute("SELECT * FROM price_jumps WHERE token = ?", (token,))}
            since = (date.fromisoformat(row[0]) - timedelta(days=GIVE_UP_DAYS + 5)).isoformat() if row else ""
            found: dict[str, tuple[str, float]] = {}
            for interval in ("day", "60minute"):            # the hourly bar last: it knows the exact time
                for ts, ratio in jumps(_bars(conn, token, interval, since)):
                    found[ts[:10]] = (ts, ratio)
        due = {d: v for d, v in found.items() if _due(known.get(d), now)}
        if due:
            if used >= PER_RUN:
                out["left"] += 1
                continue                                    # not marked as looked at: next sync
            used += 1
            changes, got = {}, False
            for stored in SPOT:
                series = _download(client, token, stored, now, sleep)
                if not series or stored == "day_long":
                    continue
                got = True
                for d, (ts, _) in due.items():
                    at = ts if stored != "day" else f"{d}T00:00:00"
                    if change := _change(*series, at):
                        changes.setdefault(d, change)
            if not got:
                log.warning("%s: price jump on %s, but its history could not be downloaded again", symbol, ", ".join(due))
                continue
            done: set[str] = set()
            for d, (ts, ratio) in sorted(due.items(), reverse=True):
                verdict, ex = "real", None
                if d in changes:
                    verdict, (ratio, ex) = "adjusted", changes[d]
                    later = math.prod(changes[e][0] for e in done)      # two events: the earlier bars carry both
                    ratio /= later
                    if abs(ratio - 1) <= SAME:
                        verdict, ex = "real", None
                    else:
                        done.add(d)
                        changes[d] = (ratio, ex)
                elif (now.date() - date.fromisoformat(d)).days <= GIVE_UP_DAYS:
                    verdict = "checking"
                with get_db() as conn:
                    conn.execute("INSERT OR REPLACE INTO price_jumps VALUES (?, ?, ?, ?, ?, ?, ?)",
                                 (token, symbol, d, ratio, verdict, ex, now.isoformat(timespec="seconds")))
                if verdict == "adjusted":
                    _scale_contracts(symbol, ratio, ex)
                    out["adjusted"].append(f"{symbol} {ex} x{ratio:.3g}")
                elif verdict == "checking":
                    out["checking"].append(symbol)
                else:
                    out["real"] += 1
        with get_db() as conn:
            conn.execute("INSERT OR REPLACE INTO price_jump_scans VALUES (?, ?)", (token, today))
    return out


def adjusted_days(symbol: str) -> list[tuple[str, float]]:
    """(first day at the new price, ratio) of every split / bonus found in the stock's stored prices."""
    ensure_tables()
    with get_db() as conn:
        return [(r["ex_day"], r["ratio"]) for r in conn.execute(
            "SELECT ex_day, ratio FROM price_jumps WHERE symbol = ? AND verdict = 'adjusted' ORDER BY ex_day", (symbol,))]


def waiting(symbol: str) -> str | None:
    """Why a scan should leave the stock out for now: a jump that looks like a split and isn't settled yet."""
    ensure_tables()
    with get_db() as conn:
        for r in conn.execute("SELECT day, ratio FROM price_jumps WHERE symbol = ? AND verdict = 'checking'", (symbol,)):
            if _usual(r["ratio"]):
                return f"price jump on {r['day']} looks like a split or bonus: waiting for adjusted prices"
    return None


def factor(symbol: str, opened: str) -> float:
    """New price ÷ old price for a trade signalled at ``opened`` (1.0: no split or bonus since)."""
    return math.prod(r for day, r in adjusted_days(symbol) if day > opened[:10])


def in_old_prices(symbol: str, opened: str, bars: list[dict]) -> tuple[list[dict], float]:
    """The bars at the price level of a trade opened before a split or bonus, and the factor."""
    f = factor(symbol, opened)
    if f == 1.0:
        return bars, f
    return [{**b, **{k: b[k] / f for k in ("open", "high", "low", "close")}} for b in bars], f
