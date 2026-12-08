"""Watchlist CRUD endpoints.

8 Dec 2026: adding a stock no longer waits on Yahoo Finance (Yahoo throttles cloud servers, so the
company-name lookup could hang or fail and the add with it). The name comes from the Kite instrument
master, and prices from the stored daily candles; Yahoo is only a short, time-limited fallback for
a stock whose daily bars are not stored.
"""

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout

from fastapi import APIRouter, HTTPException

from backend.db import add_to_watchlist, get_db, get_watchlist, remove_from_watchlist
from backend.models import WatchlistItem
from tradingagents.utils.ticker import InvalidTickerError, normalize_ticker

router = APIRouter(prefix="/api/watchlist", tags=["watchlist"])
YAHOO_TIMEOUT_SECONDS = 4
INDEX_SYMBOLS = {"NIFTY", "BANKNIFTY", "SENSEX"}


def _instrument(ticker: str) -> dict | None:
    """The stock's (or index's) NSE row in the Kite instrument master, or None."""
    try:
        if ticker in INDEX_SYMBOLS:
            from backend.marketdata.instruments import spot_instrument
            inst = spot_instrument(ticker)
            return dict(inst) if inst else None
        with get_db() as conn:
            row = conn.execute("SELECT instrument_token, tradingsymbol, name FROM instruments "
                               "WHERE exchange = 'NSE' AND tradingsymbol = ? LIMIT 1", (ticker,)).fetchone()
        return dict(row) if row else None
    except Exception:   # no instrument master yet (Kite never logged in)
        return None


def _master_loaded() -> bool:
    try:
        with get_db() as conn:
            return bool(conn.execute("SELECT 1 FROM instruments WHERE exchange = 'NSE' LIMIT 1").fetchone())
    except Exception:
        return False


def _stored_price(token: int) -> dict | None:
    try:
        from backend.marketdata.candles import get_candles
        bars = get_candles(token, "day", limit=2)
    except Exception:
        return None
    if not bars:
        return None
    price = bars[-1]["close"]
    prev = bars[-2]["close"] if len(bars) > 1 else price
    change = price - prev
    return {"price": round(price, 2), "change": round(change, 2),
            "change_percent": round(change / prev * 100, 2) if prev else 0, "price_date": bars[-1]["ts"][:10]}


def _yahoo_price(symbol: str) -> dict | None:
    def fetch():
        import yfinance as yf
        hist = yf.Ticker(symbol).history(period="5d")
        if hist.empty:
            return None
        price = float(hist.iloc[-1]["Close"])
        prev = float(hist.iloc[-2]["Close"]) if len(hist) > 1 else price
        return {"price": round(price, 2), "change": round(price - prev, 2),
                "change_percent": round((price - prev) / prev * 100, 2) if prev else 0}
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        return pool.submit(fetch).result(timeout=YAHOO_TIMEOUT_SECONDS)
    except (FutureTimeout, Exception):
        return None
    finally:
        pool.shutdown(wait=False)


@router.get("")
def list_watchlist():
    """Watchlist items with the last stored close (Yahoo only when no daily bars are stored)."""
    out = []
    for item in get_watchlist():
        ticker = item["ticker"]
        try:
            symbol = normalize_ticker(ticker)
        except InvalidTickerError:
            symbol = ticker
        inst = _instrument(ticker)
        quote = _stored_price(inst["instrument_token"]) if inst else None
        if quote is None and symbol != ticker:
            quote = _yahoo_price(symbol)
        out.append({**item, "symbol": symbol,
                    **(quote or {"price": None, "change": None, "change_percent": None})})
    return out


@router.post("")
def add_watchlist_item(item: WatchlistItem):
    """Add a stock or index to the watchlist by its NSE trading symbol."""
    ticker = item.ticker.strip().upper()
    if not ticker:
        raise HTTPException(400, "Enter a ticker, e.g. RELIANCE")
    try:
        normalize_ticker(ticker)
    except InvalidTickerError:
        raise HTTPException(400, f"'{ticker}' is not a valid symbol. Use the NSE trading symbol without "
                                 f"spaces, e.g. TATAMOTORS, M&M, BAJAJ-AUTO.")
    inst = _instrument(ticker)
    if inst is None and _master_loaded():
        raise HTTPException(400, f"'{ticker}' is not an NSE trading symbol in the instrument list. "
                                 f"Check the spelling (e.g. TATAMOTORS, not TATA MOTORS).")
    name = item.name or (inst or {}).get("name") or ticker
    add_to_watchlist(ticker, item.exchange, name)
    return {"status": "added", "ticker": ticker, "name": name}


@router.delete("/{ticker}")
def delete_watchlist_item(ticker: str):
    """Remove a ticker from the watchlist."""
    remove_from_watchlist(ticker)
    return {"status": "removed", "ticker": ticker.upper()}
