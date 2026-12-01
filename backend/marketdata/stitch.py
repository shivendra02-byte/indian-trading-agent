"""Stitched hourly history for MCX futures across contract rolls (1 Dec 2026).

The scan trades the active contract, and right after a roll that contract has only the few
days of bars Kite returns for a thinly traded far month (1 Dec 2026: GOLDM "only 45 4H bars
(need 50)", reversal "only 169 bars (need 212)"). ``stitched_hourly()`` puts the earlier
contracts' stored 1H bars in front of the active contract's bars, shifted by the price
difference at the last hour both contracts traded (back-adjusted), so EMAs, ATR, ADX and the
2H/4H resamples see one continuous series. Older contracts come from ``mcx_contracts`` (every
MCX contract seen in the instrument master, kept after expiry).

* The active contract's own bars are never changed; only older bars are shifted.
* Volume and OI of older bars are kept as they were (the liquid contract of that period).
* No overlapping hour between two contracts → the older bars are not used (no blind join).
* Each bar carries ``contract`` (its tradingsymbol) so a reader can tell what was stitched.
"""

from __future__ import annotations

from backend.db import get_db
from backend.marketdata.candles import get_candles
from backend.marketdata.store import ensure_marketdata_tables

PRICE_FIELDS = ("open", "high", "low", "close")


def contracts_before(name: str, expiry: str) -> list[dict]:
    """Earlier MCX contracts of ``name`` (newest first), from the master and the history table."""
    ensure_marketdata_tables()
    with get_db() as conn:
        rows = conn.execute(
            """SELECT instrument_token, tradingsymbol, expiry FROM mcx_contracts WHERE name = ? AND expiry < ?
               UNION
               SELECT instrument_token, tradingsymbol, expiry FROM instruments
               WHERE segment = 'MCX-FUT' AND name = ? AND expiry < ?
               ORDER BY expiry DESC""",
            (name, expiry, name, expiry),
        ).fetchall()
    seen, out = set(), []
    for r in rows:
        if r["instrument_token"] not in seen:
            seen.add(r["instrument_token"])
            out.append(dict(r))
    return out


def join(newer: list[dict], older: list[dict], older_symbol: str = "") -> tuple[list[dict], float | None]:
    """``older`` bars (shifted) + ``newer`` bars. The join is the last hour both have a bar:
    older bars strictly before it are shifted by newer.close − older.close at that hour; from it
    on the newer contract's own bars are used. Returns (bars, shift) — shift None = no overlap,
    nothing joined."""
    if not newer or not older:
        return newer, None
    new_close = {b["ts"]: b["close"] for b in newer}
    common = [b for b in older if b["ts"] in new_close]
    if not common:
        return newer, None
    junction = common[-1]["ts"]
    shift = new_close[junction] - common[-1]["close"]
    head = [{**b, **{f: round(b[f] + shift, 4) for f in PRICE_FIELDS}, "contract": b.get("contract") or older_symbol}
            for b in older if b["ts"] < junction]
    tail = [b for b in newer if b["ts"] >= junction]
    return head + tail, shift


def stitched_hourly(name: str, contract: dict, limit: int = 400, max_contracts: int = 3) -> list[dict]:
    """The active contract's 1H bars, with earlier contracts stitched in front until ``limit`` bars
    (at most ``max_contracts`` older ones). Oldest first, at most ``limit`` bars."""
    sym = contract.get("tradingsymbol") or ""
    bars = [{**b, "contract": sym} for b in get_candles(contract["instrument_token"], "60minute", limit=limit)]
    if len(bars) >= limit:
        return bars
    for old in contracts_before(name, contract["expiry"])[:max_contracts]:
        older = get_candles(old["instrument_token"], "60minute", limit=limit)
        joined, shift = join(bars, older, old["tradingsymbol"])
        if shift is None:
            break
        bars = joined
        if len(bars) >= limit:
            break
    return bars[-limit:]
