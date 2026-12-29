"""Trend books that count as live paper books (17 Dec 2026, "make EWMA 20/250 live").

A strategy with ``live: {enabled: true, from: <day>}`` in config/research.yaml still runs, is stored
(``research_trades``) and alerts exactly as before; its trades are also counted in Today's P&L and in the
weekly review's live total. Live = still open on ``from``, or opened later.

₹ are at 1% risk: R after costs × 1R in rupees. One GOLDM or SILVERM lot can risk many times that at a
5 ATR stop, so one-lot rupees would swamp every other book. Read-only: nothing here changes a trade.
"""

from __future__ import annotations

LABELS = {"trend_ewma": "EWMA 20/250 trend",
          "tsmom_metals": "Time-series momentum, gold + silver"}   # live 21 Dec 2026
# trend_4h was live 21–23 Dec 2026; research only again since (failed its backtest bar)


def live_from(key: str) -> str | None:
    """The day the book went live, or None when it is research only."""
    from backend.research import config as rcfg
    try:
        p = rcfg.strategy(key)
    except KeyError:
        return None
    x = p.get("live") or {}
    return str(x["from"]) if p.get("enabled", True) and x.get("enabled") and x.get("from") else None


def trades(key: str) -> list[dict]:
    """The book's open and closed live trades, with ``pnl_1r`` = ₹ at 1% risk."""
    from backend.research import config as rcfg, journal
    start = live_from(key)
    if not start:
        return []
    one_r = rcfg.one_r_rupees()
    return [{**t, "pnl_1r": round(t["pnl_r"] * one_r, 2) if t.get("pnl_r") is not None else None}
            for t in journal.list_trades(key)
            if t["status"] == "open" or (t["status"] == "closed" and str(t.get("exit_date") or "") >= start)]


def open_contracts() -> dict[str, tuple[int, str]]:
    """contract → (instrument token, exchange) of the open trades (29 Dec 2026), so Today can show a live price."""
    from backend.db import get_db
    names = {str((t.get("extra") or {}).get("contract") or "") for _, t in all_trades() if t["status"] == "open"} - {""}
    if not names:
        return {}
    with get_db() as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'instruments'").fetchone():
            return {}
        rows = conn.execute(f"SELECT tradingsymbol, instrument_token, exchange FROM instruments WHERE tradingsymbol IN "
                            f"({', '.join('?' for _ in names)})", sorted(names)).fetchall()
    return {r[0]: (int(r[1]), r[2]) for r in rows}


def all_trades() -> list[tuple[str, dict]]:
    return [(key, t) for key in LABELS for t in trades(key)]
