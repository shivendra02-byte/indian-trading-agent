"""Trades of the live strategies kept outside the trade journal, as one shape (29 Dec 2026): the trend books
(``research.live_book``) and the strategies from the books (``books.live``). Both are after costs. Read-only.

``duplicate_of`` names the book that already has the same trade: it counts in its own strategy's results,
never again in a total.
"""

from __future__ import annotations


def labels() -> dict[str, str]:
    """strategy key → name on every page."""
    from backend.books import live as books
    from backend.research.live_book import LABELS
    return {**LABELS, **books.LABELS}


def rows() -> list[dict]:
    from backend.books import live as books
    from backend.research.live_book import all_trades
    names = labels()
    out = [{"key": key, "id": f"t{t['id']}", "symbol": t["symbol"], "direction": t["direction"],
            "status": t["status"], "entry_date": str(t["entry_date"])[:10], "entry_at": t.get("entry_ts") or t["entry_date"],
            "exit_date": t.get("exit_date"), "exit_at": t.get("exit_ts") or t.get("exit_date"), "reason": t.get("exit_reason"),
            "r": t.get("pnl_r"), "pnl": t.get("pnl_1r"), "option": None, "expiry": None, "duplicate_of": t.get("duplicate_of")}
           for key, t in all_trades()]
    out += [{"key": key, "id": f"b{t['id']}", "symbol": t["symbol"], "direction": t["direction"],
             "status": t["status"], "entry_date": t["entry_date"] or t["signal_date"], "entry_at": t["entry_date"],
             "exit_date": t["exit_date"], "exit_at": t["exit_date"], "reason": t["exit_reason"], "r": t["pnl_r"],
             "pnl": t["pnl_rupees"], "option": "spread" if t["plan"].get("legs") else None, "expiry": t["plan"].get("expiry"),
             "duplicate_of": t["duplicate_of"]} for key, t in books.all_trades()]
    return [{**r, "label": names.get(r["key"], r["key"])} for r in out]
