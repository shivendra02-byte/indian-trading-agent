"""NIFTY's daily engine regime on a given day, for books that don't need it to decide
(ORB, NIFTY option buying) but whose records should still say which market they were
taken in (asked 5 Dec 2026: 55 of 56 post-mortem trades had regime "n/a").

``nifty_regime_on(day)`` uses only NIFTY daily bars that closed *before* ``day``, so it
is the regime known at the open, the same as the hourly futures scan uses. Never raises:
a missing instrument or too little history gives None.
"""

from __future__ import annotations

import logging
from datetime import date

log = logging.getLogger(__name__)

_cache: dict[str, str | None] = {}


def nifty_regime_on(day: date | str) -> str | None:
    key = day.isoformat() if isinstance(day, date) else str(day)[:10]
    if key in _cache:
        return _cache[key]
    label = None
    try:
        from backend.marketdata.candles import get_candles
        from backend.marketdata.instruments import spot_instrument
        from backend.signals.regime import current_regime

        nifty = spot_instrument("NIFTY")
        if nifty:
            bars = [b for b in get_candles(nifty["instrument_token"], "day", limit=400) if b["ts"][:10] < key]
            if bars:
                label = current_regime(bars[-300:])["regime"]
    except Exception as exc:   # context only: never stops a scan or a report
        log.debug("NIFTY regime for %s unavailable: %s", key, exc)
        return None            # not cached: the data may arrive later
    if label is not None:      # an empty answer may just be missing data: ask again next time
        _cache[key] = label
    return label


def clear_cache() -> None:
    _cache.clear()
