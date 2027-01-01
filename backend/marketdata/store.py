"""SQLite tables for the market data layer."""

from __future__ import annotations

from backend.db import get_db

INDEX_UNDERLYINGS = ("NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50")
# Index underlyings we scan (futures 1h, options 10m).
SCANNED_INDICES = ("NIFTY", "BANKNIFTY")
# MCX mini contracts we scan (Kite instrument "name"). ZINCMINI added 3 Dec 2026 (the late-Nov/Dec zinc
# moves were never scanned); it gets every MCX rule, sync, history repair, divergence, research and the replay.
MCX_UNDERLYINGS = ("GOLDM", "SILVERM", "CRUDEOILM", "NATGASMINI", "ZINCMINI")
# More MCX futures kept in the master for My futures trades only — never scanned (asked 30 Nov 2026).
MCX_MY_TRADES_ONLY = ("COPPER", "ZINC")
# BSE index futures kept in the master (Kite segment BFO-FUT) — for My futures trades (asked 24 Nov 2026).
BFO_INDICES = ("SENSEX",)
# Kite tradingsymbols of the spot indices (segment INDICES; SENSEX is on BSE).
INDEX_SPOT_SYMBOLS = {"NIFTY": "NIFTY 50", "BANKNIFTY": "NIFTY BANK", "FINNIFTY": "NIFTY FIN SERVICE",
                      "SENSEX": "SENSEX"}


def ensure_marketdata_tables() -> None:
    with get_db() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS instruments (
                instrument_token INTEGER PRIMARY KEY,
                exchange TEXT NOT NULL,
                segment TEXT NOT NULL,
                tradingsymbol TEXT NOT NULL,
                name TEXT,
                instrument_type TEXT,
                expiry TEXT,
                strike REAL,
                lot_size INTEGER,
                tick_size REAL,
                refreshed_on TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_instruments_name ON instruments (segment, name, expiry);
            CREATE INDEX IF NOT EXISTS idx_instruments_symbol ON instruments (exchange, tradingsymbol);

            CREATE TABLE IF NOT EXISTS candles (
                instrument_token INTEGER NOT NULL,
                interval TEXT NOT NULL,
                ts TEXT NOT NULL,
                open REAL NOT NULL,
                high REAL NOT NULL,
                low REAL NOT NULL,
                close REAL NOT NULL,
                volume INTEGER,
                oi INTEGER,
                PRIMARY KEY (instrument_token, interval, ts)
            ) WITHOUT ROWID;

            CREATE TABLE IF NOT EXISTS fo_ban_list (
                trade_date TEXT NOT NULL,
                symbol TEXT NOT NULL,
                PRIMARY KEY (trade_date, symbol)
            );

            -- every MCX futures contract seen in the master, kept after it expires so the scan can
            -- stitch the previous contract's bars in front of a freshly rolled one (1 Dec 2026)
            CREATE TABLE IF NOT EXISTS mcx_contracts (
                instrument_token INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                tradingsymbol TEXT NOT NULL,
                expiry TEXT NOT NULL,
                first_seen TEXT NOT NULL
            );

            -- NIFTY / BANKNIFTY futures seen in the master, kept after expiry (1 Jan 2027): their volume is the
            -- yardstick for the next contract's first sessions (signals/fno.usable_volume)
            CREATE TABLE IF NOT EXISTS index_contracts (
                instrument_token INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                expiry TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS marketdata_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job TEXT NOT NULL,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                status TEXT,
                detail TEXT
            );
        """)
