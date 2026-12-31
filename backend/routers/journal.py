"""Trade journal and learning report routes."""

from __future__ import annotations

from typing import Literal

from datetime import date

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from backend.journal import postmortem
from backend.journal.dedupe import mark_repeats
from backend.journal.learning import report
from backend.journal.net import net_r
from backend.journal.store import list_records, set_user_action, set_user_qty
from backend.journal.tracker import track_open_records

router = APIRouter(prefix="/api/journal", tags=["journal"])

Decision = Literal["soft_rejected", "below_score", "not_selected", "shortlisted", "approved", "rejected_panel", "near_miss"]
Status = Literal["pending", "open", "closed", "no_fill"]


Book = Literal["live", "shadow", "all"]
DATE = r"^\d{4}-\d{2}-\d{2}$"


def shadow_clause(book: str) -> tuple[str | None, tuple]:
    """SQL for the Live / Shadow / All selector (2 Dec 2026): shadow = a segment or setup listed in
    ``global.shadow_strategies`` (ORB, NIFTY options, reversal, VCP, …); from ``global.live_only.since``
    on, anything not in ``global.live_only.books`` (the same rule as ``GlobalCfg.is_shadow``)."""
    if book == "all":
        return None, ()
    from backend.decision.config import get_config
    g = get_config().global_
    names = tuple(g.shadow_strategies) or ("",)
    marks = ", ".join("?" * len(names))
    parts, params = [f"segment IN ({marks})", f"setup IN ({marks})"], list(names + names)
    for seg, setups in sorted(g.shadow_setups_by_book.items()):   # 14 Dec 2026: per-book shadow setups
        if setups:
            parts.append(f"(segment = ? AND setup IN ({', '.join('?' * len(setups))}))")
            params += [seg, *setups]
    cond = "(" + " OR ".join(parts) + ")"
    lo = g.live_only
    if lo.enabled:      # 21 Dec 2026: from ``since`` only the listed books / setups are live
        live, live_params = [], []
        for seg, setups in sorted(lo.books.items()):
            until = " AND signal_date < ?" if seg in lo.ended else ""      # tracked only again from that day
            one_of = f" AND setup IN ({', '.join('?' * len(setups))})" if setups else ""
            later = sorted(lo.started.get(seg, {}).items())      # a setup that went live after ``since``
            not_yet = " AND NOT (setup = ? AND signal_date < ?)" * len(later)
            live.append(f"(segment = ?{one_of}{until}{not_yet})")
            live_params += [seg, *setups, *([lo.ended[seg]] if until else []), *(x for pair in later for x in pair)]
        listed = "(" + (" OR ".join(live) or "0") + ")"
        if lo.since:
            cond = f"((signal_date < ? AND {cond}) OR (signal_date >= ? AND NOT {listed}))"
            params = [lo.since, *params, lo.since, *live_params]
        else:
            cond, params = f"(NOT {listed})", live_params
    return (cond if book == "shadow" else f"NOT {cond}"), tuple(params)


@router.get("/strategies")
def strategy_groups():
    """Every strategy in its group, live or research (29 Dec 2026), with its record so far."""
    from backend.groups import overview
    return overview()


@router.get("/strategies/{key}")
def strategy_trades(key: str, limit: int = Query(200, ge=1, le=5000)):
    from backend.groups import trades
    try:
        rows = trades(key)
    except KeyError:
        raise HTTPException(status_code=404, detail="unknown strategy")
    return {"key": key, "total": len(rows), "trades": rows[:limit]}


@router.get("")
def journal(
    segment: str | None = Query(None, pattern=r"^[a-z_]{1,32}$"),
    decision: Decision | None = None,
    status: Status | None = None,
    book: Book = "all",
    date_from: str | None = Query(None, pattern=DATE, description="signal date from (inclusive)"),
    date_to: str | None = Query(None, pattern=DATE, description="signal date to (inclusive)"),
    limit: int = Query(200, ge=1, le=5000),
):
    clauses, params = [], []
    for column, value in (("segment", segment), ("decision", decision), ("track_status", status)):
        if value:
            clauses.append(f"{column} = ?")
            params.append(value)
    if date_from:
        clauses.append("signal_date >= ?")
        params.append(date_from)
    if date_to:
        clauses.append("signal_date <= ?")
        params.append(date_to)
    cond, extra = shadow_clause(book)
    if cond:
        clauses.append(cond)
        params.extend(extra)
    rows = [{**r, "net_r": net_r(r)} for r in
            mark_repeats(list_records(" AND ".join(clauses) or "1=1", tuple(params), limit=limit))]
    return {"count": len(rows), "records": rows}


@router.get("/funnel")
def funnel(date_from: str = Query(..., pattern=DATE), date_to: str = Query(..., pattern=DATE)):
    """"Why no trade": for each scan, scans run → setups checked → valid → shortlisted, the top block
    reasons; for each live book, AI reviewed / approved / alerted and why the rest weren't sent
    (2 Dec 2026)."""
    from backend.journal.funnel import funnel as build
    return build(date_from, date_to)


@router.get("/export/file")
def journals_file():
    """Trade journal, option spreads (live + shadow) and research journal as one Excel file (23 Dec 2026)."""
    import os
    from fastapi.responses import FileResponse
    from backend.journal.export_file import write_journals
    path = write_journals()
    return FileResponse(path, filename=os.path.basename(path),
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@router.get("/ai-today")
def ai_today():
    """Today's AI-approved trades for the Today page: trade journal + option spreads."""
    from datetime import date
    from backend.journal.store import list_records

    today = date.today().isoformat()
    picks = []
    rows = list_records("decision = 'approved' AND substr(json_extract(panel, '$.evaluated_at'), 1, 10) = ?",
                        (today,), limit=100)
    for r in rows:
        extra = r.get("extra") or {}
        name = extra.get("contract") or extra.get("tradingsymbol") or r["symbol"]
        picks.append({"name": name, "symbol": r["symbol"], "action": "BUY" if r["direction"] == "long" else "SELL",
                      "confidence": (r.get("panel") or {}).get("confidence"), "segment": r["segment"],
                      "setup": r["setup"], "at": (r.get("panel") or {}).get("evaluated_at")})
    try:
        from backend.options.spreads import spreads
        label = {"bull_put": "BULL PUT", "bear_call": "BEAR CALL", "iron_condor": "IRON CONDOR"}
        for sp in spreads():
            panel = sp.get("panel") or {}
            if sp["decision"] == "approved" and str(panel.get("evaluated_at") or "")[:10] == today:
                picks.append({"name": f"{sp['symbol']} {sp['expiry']}", "symbol": sp["symbol"],
                              "action": label.get(sp["strategy"], sp["strategy"]), "confidence": panel.get("confidence"),
                              "segment": "option_spreads", "setup": sp["strategy"], "at": panel.get("evaluated_at")})
    except Exception:  # option spreads table missing: just no spread picks
        pass
    picks.sort(key=lambda p: p.get("at") or "", reverse=True)
    from backend.journal.panel import evaluations_today
    return {"date": today, "picks": picks, "reviewed": evaluations_today(date.today())}


@router.get("/learning")
def learning(segment: str | None = Query(None, pattern=r"^[a-z_]{1,32}$")):
    return report(segment)


@router.post("/track")
def track():
    return track_open_records()


class UserAction(BaseModel):
    action: Literal["taken", "skipped"] | None = None
    fill_price: float | None = Field(None, gt=0)
    exit_price: float | None = Field(None, gt=0)
    note: str | None = Field(None, max_length=500)


@router.put("/{record_id}/action")
def mark_action(record_id: int, data: UserAction):
    rec = set_user_action(record_id, data.action, data.fill_price, data.exit_price, data.note)
    if rec is None:
        raise HTTPException(404, "journal record not found")
    return {k: rec.get(k) for k in ("id", "user_action", "user_fill_price", "user_exit_price", "user_note")}


class UserQty(BaseModel):
    qty: int | None = Field(None, gt=0, le=10_000_000)     # None = back to the rules' size


@router.put("/{record_id}/quantity")
def mark_quantity(record_id: int, data: UserQty):
    """The shares / lots you really bought, used for your ₹ on the Today page (24 Dec 2026)."""
    rec = set_user_qty(record_id, data.qty)
    if rec is None:
        raise HTTPException(404, "journal record not found")
    return {"id": rec["id"], "user_qty": rec["user_qty"]}


# --- weekly post-mortem --------------------------------------------------------------------

class PostmortemRun(BaseModel):
    week_start: date | None = None     # any date in the week; default: this week
    with_ai: bool = True


@router.get("/postmortem")
def postmortem_list():
    return {"weeks": postmortem.list_postmortems()}


@router.get("/postmortem/{week_start}")
def postmortem_get(week_start: date):
    item = postmortem.get_postmortem(postmortem.week_bounds(week_start)[0].isoformat())
    if item is None:
        raise HTTPException(404, "no post-mortem for that week yet")
    return item


@router.get("/postmortem/{week_start}/file")
def postmortem_file(week_start: date):
    """The stored post-mortem of that week as an Excel file (10 Dec 2026)."""
    import os
    from fastapi.responses import FileResponse
    from backend.journal.postmortem_file import write_postmortem
    item = postmortem.get_postmortem(postmortem.week_bounds(week_start)[0].isoformat())
    if item is None:
        raise HTTPException(404, "no post-mortem for that week yet")
    path = write_postmortem(item)
    return FileResponse(path, filename=os.path.basename(path),
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@router.post("/postmortem/run")
def postmortem_run(data: PostmortemRun):
    return postmortem.run_weekly_postmortem(data.week_start, with_ai=data.with_ai)


# --- AI panel ------------------------------------------------------------------------------

@router.get("/ai-comparison")
def ai_comparison(date_from: str | None = None, date_to: str | None = None):
    """Closed live-book trades grouped by the AI's verdict (live and shadow) vs not reviewed."""
    from backend.journal.panel import ai_comparison as compare
    return compare(date_from, date_to)


@router.get("/usage")
def usage():
    """AI reviews used today and the trade limits (Trade Journal header)."""
    from backend.journal.panel import usage_today
    return usage_today(date.today())


@router.post("/panel/run")
def panel_run():
    """Review pending shortlisted trades now (the scans also do this after every run).
    Trades whose AI call failed are retried here (the scans don't retry them, so a
    broken model or key can't use up the daily AI budget)."""
    from backend.journal.panel import review_pending
    return review_pending(retry_errors=True)
