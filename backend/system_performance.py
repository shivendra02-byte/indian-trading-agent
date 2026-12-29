"""How the trading system has done so far, for the Today page (asked 17 Dec 2026). Read-only.

Closed paper trades you were told about, in ₹ on the day each one closed: the trade journal's alerted records
(as in Today's P&L), option spreads, the momentum book, the live trend books and the live strategies from the books. A trade that two
books of the same rules share counts in each book, and once in the total.
Shadow trades, near misses and your own My futures trades are not in it. ₹ are after charges, except option
spreads and momentum (before costs). Trades closed because their book was retired count too: you held them.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta

MIN_TRADES = 30                     # fewer closed trades than this = too early to judge, as in the weekly review
ALL = "all"


def load() -> tuple[list[dict], dict[str, int]]:
    """(closed trades, open trades per book)."""
    from backend.journal import other_books
    from backend.journal.panel import was_alerted
    from backend.journal.store import list_records
    from backend.pnl_today import SEGMENT_LABELS
    rows = [{"book": SEGMENT_LABELS.get(r["segment"], r["segment"]), "symbol": r["symbol"], "setup": r["setup"],
             "direction": r["direction"], "exit": str(r.get("exit_ts") or "")[:10], "reason": r.get("exit_reason"),
             "r": r.get("pnl_r"), "pnl": r.get("pnl_rupees"), "status": r["track_status"]}
            for r in list_records("decision IN ('approved', 'shortlisted') AND track_status IN ('open', 'closed')", limit=100_000)
            if was_alerted(r)]
    names = {"option_spreads": "Option spreads", "momentum": "Momentum"}
    rows += [{"book": names[r["book"]], "symbol": r["symbol"], "setup": r["setup"], "direction": r["direction"],
              "exit": str(r.get("exit_ts") or "")[:10], "reason": r.get("exit_reason"), "r": r.get("pnl_r"),
              "pnl": r.get("pnl_rupees"), "status": r["status"]}
             for r in other_books.load_rows() if r["book"] in names]
    from backend import live_trades
    rows += [{"book": r["label"], "symbol": r["symbol"], "setup": r["key"], "direction": r["direction"],
              "exit": str(r["exit_date"] or "")[:10], "reason": r["reason"], "r": r["r"], "pnl": r["pnl"],
              "status": r["status"], "duplicate_of": r["duplicate_of"]} for r in live_trades.rows()]
    still_open: dict[str, int] = defaultdict(int)
    for r in rows:
        still_open[r["book"]] += r["status"] == "open"
        still_open[ALL] += r["status"] == "open" and not r.get("duplicate_of")
    return [r for r in rows if r["status"] == "closed" and r["exit"] and r["pnl"] is not None], still_open


def block(rows: list[dict], capital: float) -> dict:
    """Numbers, the running total and the months of one book."""
    rows = sorted(rows, key=lambda r: r["exit"])
    days: dict[str, list[float]] = defaultdict(list)
    months: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        days[r["exit"]].append(r["pnl"])
        months[r["exit"][:7]].append(r["pnl"])
    total = peak = drop = won = lost = 0.0
    wins = losses = 0
    curve = []
    for day, pnls in sorted(days.items()):
        won += sum(x for x in pnls if x > 0)
        lost -= sum(x for x in pnls if x < 0)
        wins += sum(x > 0 for x in pnls)
        losses += sum(x < 0 for x in pnls)
        total = won - lost
        peak = max(peak, total)
        drop = max(drop, peak - total)
        curve.append({"date": day, "pnl": round(sum(pnls)), "total": round(total), "won": round(won), "lost": round(lost),
                      "wins": wins, "losses": losses})
    if curve:                       # the line starts at zero
        before = date.fromisoformat(curve[0]["date"]) - timedelta(days=1)
        curve.insert(0, {"date": before.isoformat(), "pnl": 0, "total": 0, "won": 0, "lost": 0, "wins": 0, "losses": 0})
    rs = [r["r"] for r in rows if r["r"] is not None]
    n = len(rows)
    return {"trades": n, "win_rate": round(100 * wins / n, 1) if n else None,
            "wins": wins, "losses": losses, "won": round(won), "lost": round(lost),
            "pnl": round(total), "pnl_pct": round(100 * total / capital, 2), "avg_r": round(sum(rs) / len(rs), 3) if rs else None,
            "profit_factor": round(won / lost, 2) if lost else None, "max_drawdown": round(drop),
            "max_drawdown_pct": round(100 * drop / capital, 2), "enough": n >= MIN_TRADES, "curve": curve,
            "months": [{"month": m, "trades": len(v), "pnl": round(sum(v))} for m, v in sorted(months.items(), reverse=True)]}


def performance(days: int | None = None, today: date | None = None) -> dict:
    from backend.decision.config import get_config
    capital = float(get_config().global_.capital)
    rows, still_open = load()
    if days:
        first = ((today or date.today()) - timedelta(days=days)).isoformat()
        rows = [r for r in rows if r["exit"] >= first]
    once = [r for r in rows if not r.get("duplicate_of")]       # a trade two books share counts once in the total
    names = sorted({r["book"] for r in rows} | {b for b, n in still_open.items() if n and b != ALL})
    books = [{"key": ALL, "label": "All live strategies", "open": still_open[ALL], **block(once, capital)}]
    books += sorted(({"key": b, "label": b, "open": still_open.get(b, 0), **block([r for r in rows if r["book"] == b], capital)}
                     for b in names), key=lambda b: -b["pnl"])
    latest = sorted(once, key=lambda r: r["exit"], reverse=True)[:10]
    return {"capital": capital, "min_trades": MIN_TRADES, "books": books,
            "latest": [{k: r[k] for k in ("book", "symbol", "setup", "direction", "exit", "reason", "r", "pnl")} for r in latest]}
