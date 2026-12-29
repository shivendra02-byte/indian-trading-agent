"""The stocks of the book strategies (NIFTY 200, or ``wide`` = F&O + NIFTY 500) and their daily prices."""

from __future__ import annotations

import bisect
from datetime import date

from backend.books import config as bcfg
from backend.db import get_db


def refresh(fetch=None, today: date | None = None) -> dict:
    """Download NSE's NIFTY 200 list when the stored one is older than ``refresh_days`` (morning refresh)."""
    from backend.marketdata.cash_universe import _download, ensure_tables, parse_index_csv
    from backend.marketdata.sectors import _store, list_status
    ensure_tables()
    u, today = bcfg.load()["universe"], today or date.today()
    st = list_status(u["index"])
    if st["symbols"] >= u["min_symbols"] and (today - date.fromisoformat(st["refreshed_on"])).days < u["refresh_days"]:
        return {"status": "fresh", **st}
    errors = []
    for url in u["urls"]:
        try:
            rows = parse_index_csv((fetch or _download)(url))
            if len(rows) < u["min_symbols"]:
                raise ValueError(f"only {len(rows)} symbols")
        except Exception as exc:       # keep the old list
            errors.append(f"{url.split('/')[2]}: {type(exc).__name__}")
            continue
        _store(u["index"], rows, today)
        return {"status": "ok", **list_status(u["index"])}
    return {"status": "error", "errors": errors, **st}


def members(kind: str | None = None) -> dict:
    """{source: "list" | "most_traded", refreshed_on, stocks: [{symbol, token}]}. Until NSE's list could be
    downloaded: the 200 most traded of the stored F&O + NIFTY 500 stocks, and the page says so."""
    from backend.marketdata.cash_universe import cash_universe, ensure_tables
    ensure_tables()
    if kind == "wide":                 # 29 Dec 2026: more stocks instead of looser rules
        return {"source": "wide", "refreshed_on": None, "stocks": [{"symbol": s["symbol"], "token": s["spot_token"]}
                                                                  for s in cash_universe() if s.get("spot_token")]}
    u = bcfg.load()["universe"]
    with get_db() as conn:
        rows = conn.execute("SELECT symbol, refreshed_on FROM index_constituents WHERE index_name = ?", (u["index"],)).fetchall()
    tokens = {s["symbol"]: s["spot_token"] for s in cash_universe() if s.get("spot_token")}
    listed = sorted(r["symbol"] for r in rows if r["symbol"] in tokens)
    if len(listed) >= u["min_symbols"]:
        return {"source": "list", "refreshed_on": rows[0]["refreshed_on"], "stocks": [{"symbol": s, "token": tokens[s]} for s in listed]}
    from backend.marketdata.candles import get_candles
    traded = {}
    for s, tok in tokens.items():
        bars = get_candles(tok, "day", limit=20)
        if bars:
            traded[s] = sum(b["close"] * (b["volume"] or 0) for b in bars) / len(bars)
    top = sorted(sorted(traded, key=lambda s: -traded[s])[:200])
    return {"source": "most_traded", "refreshed_on": None, "stocks": [{"symbol": s, "token": tokens[s]} for s in top]}


def nifty_token() -> int | None:
    from backend.marketdata.instruments import spot_instrument
    inst = spot_instrument("NIFTY")
    return inst["instrument_token"] if inst else None


def recent(token: int) -> list[dict]:
    from backend.marketdata.candles import get_candles
    return get_candles(token, "day", limit=5000)


def long_history(token: int) -> list[dict]:
    """Daily prices for backtests: the older download (from 2015) where it exists, continued with the daily
    bars when both agree on the last common day; else the daily bars alone."""
    from backend.marketdata.candles import get_candles
    day = recent(token)
    old = [b for b in get_candles(token, "day_long") if min(b["open"], b["low"], b["close"]) > 0]
    if not old or (day and day[0]["ts"][:10] <= old[0]["ts"][:10]):
        return day
    end = old[-1]["ts"][:10]
    i = bisect.bisect_left([b["ts"][:10] for b in day], end)
    if i < len(day) and day[i]["ts"][:10] == end and abs(day[i]["close"] / old[-1]["close"] - 1) < 0.005:
        return [*old, *day[i + 1:]]
    return old
