"""Research strategies that are live paper books (17 Dec 2026, "make EWMA 20/250 live"; eight since 29 Dec 2026).

A strategy with ``live: {enabled: true, from: <day>}`` in config/research.yaml still runs, is stored
(``research_trades``) and alerts exactly as before; its trades are also counted in Today's P&L, the weekly
review's live total and System performance. Live = still open on ``from``, or opened later.

₹ are at 1% risk: R after costs × 1R in rupees. One GOLDM or SILVERM lot can risk many times that at a
5 ATR stop, so one-lot rupees would swamp every other book. Read-only: nothing here changes a trade.

**One bet counts once** (29 Dec 2026): a strategy with ``compare_to`` repeats another book's rules with a few
settings changed, so most of its trades are that book's trades. When a book earlier in ``LABELS`` with the same
root already has the trade (market, side and entry day), ``duplicate_of`` names it: the trade counts in its own
strategy's results, but not again in a total, and is not alerted twice.
"""

from __future__ import annotations

# The order decides which book keeps a shared trade; registry.py runs them in this order too.
LABELS = {"trend_ewma": "EWMA 20/250 trend",
          "tsmom_metals": "Time-series momentum, gold + silver",   # live 21 Dec 2026
          "donchian_squeeze": "Donchian squeeze breakout",         # these six live from 30 Dec 2026
          "ewma_micro": "EWMA in micro contracts",
          "ewma_both": "EWMA, buys and sells",
          "ewma_base_metals": "EWMA with zinc and copper",
          "tsmom_metals_stop3": "Gold + silver momentum, 3 ATR stop",
          "donchian_1h": "Donchian 20/10-day, 1H bars"}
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


def earlier_books(key: str) -> list[str]:
    """Live books before ``key`` in ``LABELS`` that trade the same rules (the same ``compare_to`` root)."""
    from backend.research import config as rcfg

    def root(k: str) -> str:
        return (rcfg.strategy(k) or {}).get("compare_to") or k
    try:
        order = list(LABELS)
        return [k for k in order[:order.index(key)] if live_from(k) and root(k) == root(key)]
    except (KeyError, ValueError):
        return []


def bet(t: dict) -> tuple:
    return t["symbol"], t["direction"], str(t.get("entry_date") or "")[:10]


def shared_bets(key: str) -> dict[tuple, str]:
    """Trades (``bet``) that an earlier book of the same rules has too → that book."""
    from backend.research import journal
    out: dict[tuple, str] = {}
    for k in earlier_books(key):
        for t in journal.list_trades(k, limit=100_000):
            out.setdefault(bet(t), k)
    return out


def trades(key: str) -> list[dict]:
    """The book's open and closed live trades, with ``pnl_1r`` = ₹ at 1% risk and ``duplicate_of``."""
    from backend.research import config as rcfg, journal
    start = live_from(key)
    if not start:
        return []
    one_r = rcfg.one_r_rupees()
    shared = shared_bets(key)
    return [{**t, "pnl_1r": round(t["pnl_r"] * one_r, 2) if t.get("pnl_r") is not None else None,
             "duplicate_of": LABELS.get(shared.get(bet(t)))}
            for t in journal.list_trades(key, limit=100_000)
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
