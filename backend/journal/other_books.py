"""Option spreads, the momentum book and the EWMA trend book in the weekly post-mortem (asked 15 Dec 2026).

Both books keep their trades in their own tables (``option_spreads``: 2–4 legs per trade;
``momentum_positions``: a ranked book), so the review, which reads ``trade_journal``, never saw them
and its "paper" line was not the whole live result. Read-only: their closed trades are turned into rows
``postmortem._stats`` understands and grouped into

* ``option_spreads`` — spreads you were told about (AI-approved or a rules-only alert);
* ``option_spreads_tracked`` — spreads only tracked (rejected, not sent);
* ``momentum`` — positions opened while the book was live;
* ``momentum_trial`` — positions opened while it was a shadow book (up to 10 Dec 2026, or now if it is again);
* every live trend book (``research.live_book``) and live strategy from the books (``books.live``), after costs;
  trend books in ₹ at 1% risk;
* ``live_total`` — the journal's paper book + all of these; a trade two books of the same rules share counts once.

₹ of spreads and momentum are before costs; the journal's are after charges. 1R also differs (momentum risks 0.5%
of capital, a spread's 1R is its loss at the stop), so the total is best read in ₹. The research shadow
spreads (``option_spreads_shadow``) are not included.
"""

from __future__ import annotations

from datetime import date
from typing import Callable

from backend.books.live import LABELS as BOOKS
from backend.db import get_db
from backend.decision.config import get_config
from backend.research.live_book import LABELS as TREND

MOMENTUM_LIVE_FROM = "2026-12-11"      # the book went live on the evening of 10 Dec 2026

LABELS = {
    "option_spreads": "Option spreads (you were told)",
    "option_spreads_tracked": "Option spreads (tracked only)",
    "momentum": "Momentum book (live)",
    "momentum_trial": "Momentum book (on trial, before 11 Dec)",
    **{key: f"{name} (live)" for key, name in {**TREND, **BOOKS}.items()},      # 29 Dec 2026: every live strategy
    "live_total": "All live strategies together",
}
LIVE = ("option_spreads", "momentum", *TREND, *BOOKS)
NOTE = ("Option spreads and momentum are before costs; the other books are after charges. Trend-book rupees are at 1% "
        "risk, not one lot. A trade that two books of the same rules share counts once in the total. 1R is a different "
        "amount in each book, so compare the total in rupees.")


def spread_row(sp: dict) -> dict:
    from backend.options.spreads import was_alerted
    return {"book": "option_spreads" if was_alerted(sp) else "option_spreads_tracked", "segment": "option_spreads",
            "symbol": sp["symbol"], "setup": sp["strategy"], "direction": sp.get("direction") or "",
            "signal_date": str(sp["signal_date"])[:10], "exit_ts": sp.get("exit_date"),
            "exit_reason": sp.get("exit_reason"), "regime": sp.get("regime"), "status": sp["status"],
            "pnl_r": sp.get("pnl_r"), "pnl_rupees": sp.get("pnl_inr")}


def momentum_row(p: dict, shadow_now: bool | None = None) -> dict:
    """``shadow_now`` None = judged on the position's own entry day (21 Dec 2026: the book went back to
    shadow; positions opened while it was live stay live)."""
    day = str(p.get("entry_ts") or "")[:10]
    if shadow_now is None:
        shadow_now = get_config().global_.is_shadow("momentum", on=day)
    live = day >= MOMENTUM_LIVE_FROM and not shadow_now
    return {"book": "momentum" if live else "momentum_trial", "segment": "momentum", "symbol": p["symbol"],
            "setup": "momentum", "direction": p["side"], "signal_date": day, "exit_ts": p.get("exit_ts"),
            "exit_reason": p.get("exit_reason"), "regime": None, "status": p["status"],
            "pnl_r": p.get("pnl_r"), "pnl_rupees": p.get("pnl_inr")}


def live_row(r: dict) -> dict:
    """A trend book or book strategy trade (``backend/live_trades.py``)."""
    return {"book": r["key"], "segment": r["key"], "symbol": r["symbol"], "setup": r["key"], "direction": r["direction"],
            "signal_date": r["entry_date"], "exit_ts": r["exit_date"], "exit_reason": r["reason"], "regime": None,
            "status": r["status"], "pnl_r": r["r"], "pnl_rupees": r["pnl"], "duplicate_of": r["duplicate_of"]}


def load_rows() -> list[dict]:
    """Every open and closed trade of these books."""
    from backend.momentum import book
    from backend.options import spreads
    from backend import live_trades
    spreads.ensure_table()
    with get_db() as conn:              # not spreads.spreads(): that one stops at the last 200
        raw = [dict(r) for r in conn.execute("SELECT * FROM option_spreads ORDER BY id").fetchall()]
    return [spread_row(r) for r in raw] + [momentum_row(p) for p in book.positions()] \
        + [live_row(r) for r in live_trades.rows()]


def closed_between(rows: list[dict], first: date, last: date) -> list[dict]:
    return [r for r in rows if r["status"] == "closed" and r.get("pnl_r") is not None
            and first.isoformat() <= str(r.get("exit_ts") or "")[:10] <= last.isoformat()]


def groups(rows: list[dict], paper: list[dict], stats: Callable[[list[dict]], dict]) -> dict:
    out = {k: stats([r for r in rows if r["book"] == k]) for k in LABELS if k != "live_total"}
    out["live_total"] = stats(paper + [r for r in rows if r["book"] in LIVE and not r.get("duplicate_of")])
    for s in out.values():              # none of these books records how far a trade went: no MFE / MAE
        for k in ("avg_mfe_r", "avg_mae_r"):
            if k in s:
                s[k] = None
    return out


def by_kind(rows: list[dict], stats: Callable[[list[dict]], dict]) -> dict:
    """Spreads by strategy, momentum and the trend book by side."""
    parts: dict[str, list[dict]] = {}
    for r in rows:
        kind = r["direction"] if r["segment"] != "option_spreads" else r["setup"].replace("_", " ")
        parts.setdefault(f"{LABELS[r['book']]}: {kind}", []).append(r)
    return {k: {**stats(v), "avg_mfe_r": None, "avg_mae_r": None} for k, v in sorted(parts.items())}


def summary(week: tuple[date, date], rolling: tuple[date, date], week_paper: list[dict], rolling_paper: list[dict],
            stats: Callable[[list[dict]], dict], rows: list[dict] | None = None) -> dict:
    """The ``other_books`` block of the weekly summary; ``{"error": …}`` if a book can't be read."""
    try:
        rows = load_rows() if rows is None else rows
        this_week, recent = closed_between(rows, *week), closed_between(rows, *rolling)
        return {
            "labels": LABELS, "note": NOTE,
            "week": groups(this_week, week_paper, stats),
            "rolling": groups(recent, rolling_paper, stats),
            "rolling_by_kind": by_kind(recent, stats),
            "open_now": {k: sum(1 for r in rows if r["status"] == "open" and r["book"] == k)
                         for k in LABELS if k != "live_total"},
            "trades": sorted(recent, key=lambda r: str(r["exit_ts"]), reverse=True),
        }
    except Exception as exc:            # the post-mortem never fails because of these books
        return {"error": f"{type(exc).__name__}: {exc}"[:200]}
