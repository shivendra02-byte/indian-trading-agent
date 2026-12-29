"""Exposure by market across the research books (asked 22 Dec 2026).

The same bet often sits in several research books at once (gold short in ``tsmom``,
``tsmom_metals`` and ``ma_cross_1h``), and books can hold one market both ways (crude short
in ``donchian_squeeze`` while ``tsmom`` is long). This module turns the open trades of the
enabled research strategies into one row per market: which books are long, which short,
the net count, open R and ₹ marked at the last close, and flags for overlap / conflict.
Read-only.
"""

from __future__ import annotations

from typing import Iterable


def _live_books() -> set[str]:
    try:
        from backend.research.live_book import LABELS
        return set(LABELS)
    except Exception:
        return set()


def comparison_copies() -> set[str]:
    """Strategies that repeat another book's rules for comparison (``compare_to`` in research.yaml):
    the same bet on paper, so they don't count as another book holding the market."""
    from backend.research import config as rcfg
    return {k for k, s in (rcfg.load().get("strategies") or {}).items() if (s or {}).get("compare_to")}


def market_of(trade: dict) -> str:
    """The market a trade is on (its symbol; legs of a spread / pair are listed separately)."""
    return str(trade.get("symbol") or "?").strip().upper()


def by_market(open_trades: Iterable[dict], enabled: set[str] | None = None) -> dict:
    """{"markets": [...], "overlaps": n, "conflicts": n, "singles": n}. ``enabled``: strategies
    to count (None = all). A market is an overlap when 2+ books hold it, a conflict when
    books hold it both ways."""
    live = _live_books()
    rows: dict[str, dict] = {}
    for t in open_trades:
        if t.get("status") != "open":
            continue
        strategy = t.get("strategy") or "?"
        if enabled is not None and strategy not in enabled:
            continue
        legs = t.get("legs") or []
        items = ([(str(leg.get("symbol") or "?").upper(), "long" if leg.get("side") in ("long", "buy") else "short")
                  for leg in legs] if legs else [(market_of(t), t.get("direction") or "long")])
        for market, side in items:
            m = rows.setdefault(market, {"market": market, "long": [], "short": [], "open_r": 0.0,
                                         "rupees": 0.0, "live_books": []})
            m[side if side in ("long", "short") else "long"].append(strategy)
            if not legs:   # a leg's R/₹ belongs to the whole pair: count it once, on the trade
                m["open_r"] += float(t.get("pnl_r") or 0.0)
                m["rupees"] += float(t.get("pnl_rupees") or 0.0)
            if strategy in live and strategy not in m["live_books"]:
                m["live_books"].append(strategy)
    out = []
    for m in rows.values():
        n_long, n_short = len(m["long"]), len(m["short"])
        m.update(books=n_long + n_short, net=n_long - n_short,
                 overlap=n_long + n_short >= 2, conflict=n_long > 0 and n_short > 0,
                 open_r=round(m["open_r"], 2), rupees=round(m["rupees"]))
        m["side"] = "both ways" if m["conflict"] else ("long" if n_long else "short")
        out.append(m)
    out.sort(key=lambda m: (not m["conflict"], -m["books"], m["market"]))
    return {"markets": out,
            "overlaps": sum(1 for m in out if m["overlap"]),
            "conflicts": sum(1 for m in out if m["conflict"]),
            "singles": sum(1 for m in out if not m["overlap"]),
            "note": ("Open research trades only, enabled strategies. Books sized at one lot, so ₹ is per lot; "
                     "R is each trade's own R. A market held in several books is one bet, not several.")}


def current() -> dict:
    """Exposure of the enabled research strategies right now."""
    from backend.research.journal import list_trades
    from backend.research.registry import all_entries
    from backend.research.live_book import bet, live_from, shared_bets
    copies = comparison_copies()   # 22 Dec 2026: ewma_long would double every EWMA long
    live = {k for k in copies if live_from(k)}     # 29 Dec 2026: a live copy counts for the trades its original lacks
    shared = {k: shared_bets(k) for k in live}
    enabled = {k for k, e in all_entries().items() if e["enabled"] and (k not in copies or k in live)}
    rows = [t for t in list_trades(status="open", limit=100_000) if t.get("legs") or bet(t) not in shared.get(t["strategy"], {})]
    return by_market(rows, enabled)
