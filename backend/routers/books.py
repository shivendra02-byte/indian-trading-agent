"""API of the "Strategy from Books" section (28 Dec 2026)."""

from __future__ import annotations

import re
import threading
from datetime import date, timedelta

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

router = APIRouter(prefix="/api/books", tags=["books"])


def plain_rules(text: str, settings: dict) -> str:
    """The rule text with each setting's name replaced by its value now."""
    for k in sorted(settings, key=len, reverse=True):
        v = settings[k]
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            text = re.sub(rf"\b{k}\b", f"{v:g}", text)
    return re.sub(r"(\d) (%|R\b)", r"\1\2", text).replace(" x normal", "× normal")


@router.get("")
def overview():
    from backend.autotune.spec import STRATEGIES
    from backend.backtest.data import PROGRESS
    from backend.books import config as bcfg, journal, universe
    from backend.marketdata.sectors import list_status
    from backend.research.stats import stats
    from backend.db import get_db
    c, out, rows = bcfg.load(), [], journal.trades()
    for key in bcfg.keys():
        s, mine = bcfg.strategy(key), [t for t in rows if t["strategy"] == key]
        out.append({"key": key, "label": s["label"], "kind": s["kind"], "enabled": s["enabled"], "off_since": s.get("off_since"), "book": s["book"], "rules": plain_rules(STRATEGIES[bcfg.rule_of(key, s)]["rules"], s) + (f" {s['note']}" if s.get("note") else ""), "copy_of": s.get("copy_of"),
                    "record": stats([t for t in mine if t["status"] == "closed"]), "open": sum(t["status"] == "open" for t in mine),
                    "waiting": sum(t["status"] == "waiting" for t in mine), "state": journal.state(key)})
    with get_db() as conn:
        have = {r["instrument_token"] for r in conn.execute("SELECT DISTINCT instrument_token FROM candles WHERE interval = 'day_long'")}
    wide = {m["token"] for m in universe.members("wide")["stocks"]}
    st = list_status(c["universe"]["index"])
    return {"strategies": out, "journal_start": c["journal_start"], "backtest": c["backtest"], "pass_bar": c["pass_bar"],
            "universe": {**st, "from_list": st["symbols"] >= c["universe"]["min_symbols"]}, "older_prices": len(have),
            "older_missing": len(wide - have), "download": dict(PROGRESS)}


@router.get("/journal")
def journal_rows(strategy: str | None = None, status: str | None = None, limit: int = 500):
    from backend.books.journal import trades
    rows = trades(strategy, status, min(max(limit, 1), 5000))
    return {"trades": [{**{k: v for k, v in t.items() if k != "plan"}, "legs": t["plan"].get("legs"), "why": t["plan"].get("why")} for t in rows]}


@router.get("/today")
def today():
    from backend.books.journal import today_view
    return today_view()


@router.post("/run")
def run_now():
    """The evening run now, in the background (stocks, then options)."""
    from backend.books import journal
    if journal._lock.locked():
        return {"status": "busy"}

    def work():
        journal.run("stocks")
        journal.run("options")
    threading.Thread(target=work, daemon=True, name="books-run").start()
    return {"status": "started"}


class BacktestRequest(BaseModel):
    strategies: list[str] = Field(min_length=1, max_length=10)
    start_date: date | None = None
    end_date: date | None = None
    split_date: date | None = None


@router.post("/backtests")
def backtest(data: BacktestRequest):
    from backend.books.backtest import start
    iso = lambda d: d.isoformat() if d else None   # noqa: E731
    try:
        return {"ids": start(data.strategies, iso(data.start_date), iso(data.end_date or date.today() - timedelta(days=1)), iso(data.split_date))}
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/backtests")
def backtests():
    from backend.books.backtest import list_runs
    return {"runs": list_runs()}


@router.get("/backtests/{run_id}/trades")
def backtest_trades(run_id: int):
    from backend.books.backtest import get_trades
    rows = get_trades(run_id)
    if rows is None:
        raise HTTPException(status_code=404, detail="run not found")
    return {"trades": rows}


@router.delete("/backtests/{run_id}")
def backtest_delete(run_id: int):
    from backend.books.backtest import delete_run
    if not delete_run(run_id):
        raise HTTPException(status_code=409, detail="that run is still running or gone")
    return {"status": "deleted"}


class ReviewRequest(BaseModel):
    week_start: date | None = None
    with_ai: bool = True


@router.get("/reviews")
def reviews():
    from backend.books.review import reviews as rows
    return {"reviews": rows()}


@router.post("/reviews/run")
def review_run(data: ReviewRequest):
    from backend.books.review import run
    return run(data.week_start, with_ai=data.with_ai)
