"""Futures contracts the system's own open trades are on (17 Dec 2026).

The sync plan used to follow only the *active* contract of each underlying, which rolls to the
next month three trading days before expiry. A trade opened on the old contract then stopped
getting prices: its stop, target and time exit were never checked and it stayed "open" (two
CRUDEOILM December shorts had no bar after 14 Dec and missed their 15 Dec exit). ``contracts()``
keeps those contracts in the sync plan; ``warn_missing_prices()`` sends one Telegram message when
a trade you were told about gets no new bars although its exchange's bars were downloaded.
"""

from __future__ import annotations

import html
import logging
from datetime import date, datetime, timedelta

log = logging.getLogger(__name__)

FUTURES_SEGMENTS = ("stock_futures", "index_futures", "mcx")
MISSED_BARS = 2             # hourly bars in a row without a price before a message
MISSED_BARS_SHORT = 6       # the same for shorter bars (10-minute)


def _journal_trades() -> list[dict]:
    from backend.journal.panel import was_alerted
    from backend.journal.store import list_records
    marks = ", ".join("?" * len(FUTURES_SEGMENTS))
    out = []
    for r in list_records(f"track_status IN ('pending', 'open') AND segment IN ({marks})", FUTURES_SEGMENTS, limit=5000):
        extra = r.get("extra") or {}
        action = r.get("user_action")
        told = action == "taken" or (action != "skipped" and was_alerted(r))
        out.append({"contract": extra.get("tradingsymbol") or r["symbol"], "token": r["instrument_token"],
                    "interval": extra.get("bar_interval") or "60minute",
                    "exchange": "MCX" if r["exchange"] == "MCX" else "NSE", "expiry": extra.get("expiry"),
                    "since": r["signal_ts"], "direction": r["direction"], "book": "Trade Journal",
                    "told": told and not r.get("user_exit_price")})
    return out


def _momentum_trades() -> list[dict]:
    from backend.momentum.book import positions, settings
    if not settings()["enabled"]:
        return []
    from backend.db import get_db
    from backend.decision.config import get_config
    from backend.marketdata.store import ensure_marketdata_tables
    ensure_marketdata_tables()
    live = not get_config().global_.is_shadow("momentum", "momentum")
    held = [p for p in positions("open") if p.get("token")]
    with get_db() as conn:
        expiry = {r["instrument_token"]: r["expiry"] for r in conn.execute(
            "SELECT instrument_token, expiry FROM instruments WHERE segment = 'NFO-FUT'")}

    def ends(p: dict) -> str | None:
        """The table has no expiry; a contract gone from the daily Kite list expired after its last bar."""
        if p["token"] in expiry or not expiry:
            return expiry.get(p["token"])
        return (p["last_ts"] or p["entry_ts"])[:10]
    return [{"contract": p["tradingsymbol"] or p["symbol"], "token": p["token"], "interval": "60minute",
             "exchange": "NSE", "expiry": ends(p), "since": p["entry_ts"], "direction": p["side"],
             "book": "Momentum book", "told": live} for p in held]


def _my_trades() -> list[dict]:
    from backend.db import get_db
    from backend.my_trades import ensure_table
    ensure_table()
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM my_trades WHERE status = 'open'").fetchall()
    return [{"contract": r["contract"], "token": r["instrument_token"], "interval": r["interval"],
             "exchange": "MCX" if r["exchange"] == "MCX" else "NSE", "expiry": r["expiry"],
             "since": r["entry_time"], "direction": r["direction"], "book": "My futures trades", "told": True}
            for r in rows]


def _collect(*sources) -> list[dict]:
    out = []
    for source in sources:
        try:
            out += source()
        except Exception:   # one book never hides the others
            log.exception("open trades of %s could not be read", source.__name__)
    return out


def expired(trade: dict, day: date) -> bool:
    return bool(trade.get("expiry")) and date.fromisoformat(str(trade["expiry"])[:10]) < day


def contracts(today: date) -> list[dict]:
    """One row per (token, interval) of every pending or open system futures trade, live and shadow,
    until the contract expires (Kite no longer serves it after that)."""
    seen, out = set(), []
    for t in _collect(_journal_trades, _momentum_trades):
        key = (t["token"], t["interval"])
        if key not in seen and not expired(t, today):
            seen.add(key)
            out.append(t)
    return out


# --- warning -------------------------------------------------------------------------------

def missed_bars(exchange: str, interval: str, last_start: datetime, synced: datetime) -> int:
    """Bars of ``exchange`` that closed up to ``synced`` after the stored bar starting at ``last_start``."""
    from backend.scheduler import bar_ends
    n, d = 0, last_start.date()
    while d <= synced.date():
        n += sum(1 for end in bar_ends(exchange, interval, d) if last_start < end <= synced)
        d += timedelta(days=1)
    return max(0, n - 1)     # the first bar end after ``last_start`` is that bar's own


def missing_prices(exchange: str, interval: str, synced: datetime) -> list[dict]:
    """Trades you were told about (alerted, Taken, momentum, My futures trades) whose contract has no
    recent bar although ``exchange``'s ``interval`` bars were downloaded up to ``synced``."""
    from backend.marketdata.candles import last_stored
    limit = MISSED_BARS if interval == "60minute" else MISSED_BARS_SHORT
    out: dict[int, dict] = {}
    for t in _collect(_journal_trades, _momentum_trades, _my_trades):
        if not t["told"] or t["exchange"] != exchange or t["interval"] != interval:
            continue
        since = datetime.fromisoformat(t["since"]).replace(tzinfo=None)
        last = last_stored(t["token"], interval)
        missed = missed_bars(exchange, interval, max(last, since) if last else since, synced)
        if missed < limit:
            continue
        row = out.setdefault(t["token"], {**t, "last": last, "missed": missed, "books": []})
        if t["book"] not in row["books"]:
            row["books"].append(t["book"])
    return list(out.values())


def _message(t: dict, day: date) -> str:
    e = html.escape
    arrow = "↑ long" if t["direction"] == "long" else "↓ short"
    last = f"Last price: {t['last']:%d %b %H:%M}." if t["last"] else "No price has been stored yet."
    if expired(t, day):
        why = (f"The contract expired on {date.fromisoformat(str(t['expiry'])[:10]):%d %b}, so the missing prices "
               "probably can't be downloaded any more.")
    else:
        why = f"{t['missed']} bars are missing. The system keeps trying after every bar."
    return "\n".join([
        "<b>⚠️ No prices for an open trade</b>",
        f"<b>{e(t['contract'])}</b> {arrow} · {e(', '.join(t['books']))}",
        f"{last} {why}",
        "Its stop, target and exit are not being checked. If you hold it, manage it in Kite yourself.",
    ])


def warn_missing_prices(exchange: str, interval: str, synced: datetime) -> dict:
    """One Telegram message per contract per day (one in total once it has expired); a failed send is
    tried again after the next bar."""
    from backend.journal.panel import send_once
    sent = {}
    for t in missing_prices(exchange, interval, synced):
        day = synced.date()
        if expired(t, day):
            day = date.fromisoformat(str(t["expiry"])[:10]) + timedelta(days=1)
        status = send_once(day, f"no prices: {t['token']}", _message(t, synced.date()))
        if status:
            sent[t["contract"]] = status
    return {"status": "ok", "warned": sent}
