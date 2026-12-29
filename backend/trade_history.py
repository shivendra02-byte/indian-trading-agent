"""Every closed trade as one flat list, for the Trade History page (asked 27 Dec 2026). Read-only.

Three books, never mixed:

* ``live`` — the paper trades you were told about; the same trades and ₹ as System performance
  (``system_performance.load``), with entry time, charges and, for options, the expiry and side;
* ``shadow`` — "Research" on the page: closed trades of the research strategies (tracked, never alerted), with
  same-signal duplicates counted once;
* ``mine`` — My futures trades plus journal trades you marked Taken and closed with your own exit price.

₹ are what each book stores: journal, trend books and book strategies after charges, option spreads, momentum and your own
trades before costs (``after_costs`` false; the page says so). The page does the arithmetic.
"""

from __future__ import annotations

from datetime import date

BOOKS = ("live", "shadow", "mine")


def _row(key: str, book: str, *, symbol, setup, direction, entry, exit_, pnl, r=None, charges=None,
         reason=None, expiry=None, option=None, after_costs=False) -> dict:
    """``entry`` / ``exit`` keep their time when it is known, else are a plain date. ``option``: CE, PE or spread."""
    entry, exit_ = str(entry or "") or None, str(exit_)
    dte = None
    if expiry and entry:
        try:
            dte = (date.fromisoformat(str(expiry)[:10]) - date.fromisoformat(entry[:10])).days
        except ValueError:
            pass
    return {"key": key, "book": book, "symbol": symbol, "setup": setup or "", "direction": direction or "",
            "entry": entry.replace(" ", "T")[:19] if entry else None, "exit": exit_.replace(" ", "T")[:19],
            "pnl": round(float(pnl), 2), "charges": None if charges is None else round(float(charges), 2),
            "r": None if r is None else round(float(r), 3), "reason": reason, "option": option, "dte": dte, "after_costs": after_costs}


def _journal(rec: dict) -> dict:
    from backend.pnl_today import SEGMENT_LABELS
    x = rec.get("extra") or {}
    return _row(f"j{rec['id']}", SEGMENT_LABELS.get(rec["segment"], rec["segment"]), symbol=rec["symbol"],
                setup=rec["setup"], direction=rec["direction"], entry=rec.get("fill_ts") or rec["signal_ts"],
                exit_=rec["exit_ts"], pnl=rec["pnl_rupees"], r=rec.get("pnl_r"), charges=rec.get("charges"),
                reason=rec.get("exit_reason"), expiry=x.get("expiry") if x.get("option_type") else None,
                option=x.get("option_type"), after_costs=True)


CLOSED = "track_status = 'closed' AND exit_ts IS NOT NULL AND pnl_rupees IS NOT NULL"


def live_trades() -> list[dict]:
    from backend.db import get_db
    from backend.journal.other_books import momentum_row
    from backend.journal.panel import was_alerted
    from backend.journal.store import list_records
    from backend.momentum import book as momentum
    from backend.options import spreads
    from backend import live_trades
    out = [_journal(r) for r in list_records(f"decision IN ('approved', 'shortlisted') AND {CLOSED}", limit=100_000)
           if was_alerted(r)]
    spreads.ensure_table()
    with get_db() as conn:
        raw = [dict(r) for r in conn.execute("SELECT * FROM option_spreads WHERE status = 'closed' AND exit_date IS NOT NULL "
                                             "AND pnl_inr IS NOT NULL").fetchall()]
    out += [_row(f"s{sp['id']}", "Option spreads", symbol=sp["symbol"], setup=sp["strategy"], direction=sp.get("direction"),
                 entry=sp.get("signal_ts") or sp["signal_date"], exit_=sp["exit_date"], pnl=sp["pnl_inr"], r=sp.get("pnl_r"),
                 reason=sp.get("exit_reason"), expiry=sp["expiry"], option="spread")
            for sp in raw if spreads.was_alerted(sp)]
    out += [_row(f"m{p['id']}", "Momentum", symbol=p["symbol"], setup="momentum", direction=p["side"], entry=p.get("entry_ts"),
                 exit_=p["exit_ts"], pnl=p["pnl_inr"], r=p.get("pnl_r"), reason=p.get("exit_reason"))
            for p in momentum.positions("closed")
            if p.get("exit_ts") and p.get("pnl_inr") is not None and momentum_row(p)["book"] == "momentum"]
    # a trade two books of the same rules share is listed once, as in System performance's total
    out += [_row(r["id"], r["label"], symbol=r["symbol"], setup=r["key"], direction=r["direction"], entry=r["entry_at"],
                 exit_=r["exit_at"], pnl=r["pnl"], r=r["r"], reason=r["reason"], expiry=r["expiry"], option=r["option"], after_costs=True)
            for r in live_trades.rows()
            if r["status"] == "closed" and r["exit_date"] and r["pnl"] is not None and not r["duplicate_of"]]
    return out


def shadow_trades() -> list[dict]:
    from backend.journal.dedupe import dedupe_same_trade
    from backend.journal.store import list_records
    from backend.routers.journal import shadow_clause
    cond, params = shadow_clause("shadow")
    recs = list_records(f"decision IN ('approved', 'shortlisted') AND {CLOSED} AND {cond}", params, limit=100_000)
    out = [_journal(r) for r in dedupe_same_trade(recs)]
    # 29 Dec 2026: the research strategies kept outside the trade journal too
    from backend import groups
    for key, name, source, ref, *_ in groups.STRATEGIES:
        if source not in ("research", "books", "shadow_spreads") or groups.is_live(source, ref):
            continue
        out += [_row(f"g{key}{n}", name, symbol=t["symbol"], setup=key, direction=t["side"], entry=t["entry_date"], exit_=t["exit_date"],
                     pnl=t["pnl"], r=t["r"], reason=t["reason"], option="spread" if source == "shadow_spreads" else None, after_costs=True)
                for n, t in enumerate(groups.trades(key)) if t["status"] == "closed" and t["exit_date"] and t["pnl"] is not None]
    return out


def my_trades() -> list[dict]:
    from backend import my_trades as own
    from backend.journal.store import list_records
    from backend.pnl_today import taken_rows
    out = [_row(f"o{t['id']}", "My futures", symbol=t["symbol"], setup="own trade", direction=t["direction"],
                entry=t["entry_time"], exit_=t["exit_time"], pnl=t["realised_pnl"], r=t.get("realised_r"), reason="your exit")
           for t in own.list_trades(limit=100_000)
           if t["status"] == "closed" and t.get("exit_time") and t.get("realised_pnl") is not None]
    recs = {r["id"]: r for r in list_records("user_action = 'taken' AND track_status = 'closed' AND exit_ts IS NOT NULL "
                                             "AND user_exit_price IS NOT NULL", limit=100_000)}
    # Today's P&L already works out your ₹ on a taken trade and drops one buy counted by two books
    for day in sorted({str(r["exit_ts"])[:10] for r in recs.values()}):
        for row in taken_rows(date.fromisoformat(day)):
            rec = recs.get(row["journal_id"])
            if rec and row["state"] == "closed" and row["pnl"] is not None and not row.get("duplicate_of"):
                out.append(_row(f"j{rec['id']}", row["segment"], symbol=rec["symbol"], setup=rec["setup"],
                                direction=rec["direction"], entry=rec.get("fill_ts") or rec["signal_ts"],
                                exit_=rec["exit_ts"], pnl=row["pnl"], r=row["r"], reason="your exit"))
    return out


def history(book: str = "live") -> dict:
    rows = {"live": live_trades, "shadow": shadow_trades, "mine": my_trades}[book]()
    rows.sort(key=lambda r: (r["exit"], r["entry"] or "", r["key"]))
    return {"book": book, "trades": rows, "before_costs": sum(not r["after_costs"] for r in rows)}
