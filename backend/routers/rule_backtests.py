"""Rule backtester routes: download history, run a rule set over it, compare runs."""

from __future__ import annotations

import threading
from datetime import date
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from backend.backtest import engine
from backend.decision.config import available_rule_sets
from backend.marketdata import jobs

router = APIRouter(prefix="/api/rule-backtests", tags=["rule-backtests"])


class RunRequest(BaseModel):
    # 14 Dec 2026: only the live and shadow books (engine.SEGMENTS); retired ones are refused
    segment: Literal["stock_futures_proxy", "daily_sweep", "dip_buying", "credit_spreads", "index_futures_proxy",
                     "sweep_proxy", "sweep_older", "sweep_2016", "sweep_score", "sweep_bos", "index_breakout", "nifty_options_proxy"]   # = engine.SEGMENTS (22 Dec 2026: four more retired)
    rule_set: str = Field(max_length=60, pattern=r"^[A-Za-z0-9_\-]+$")
    start_date: date
    end_date: date
    max_symbols: int | None = Field(default=None, ge=1, le=500)
    daily_only: bool = False   # model every entry on daily bars (compare periods on equal terms)
    split_date: date | None = None   # train = signals before it, test = on/after (summary.by_period)


@router.get("/rule-sets")
def rule_sets():
    from backend.decision.config import experiment_index
    sets = available_rule_sets()
    idx = experiment_index()
    testing = [{"name": n, "segments": list(v.get("segments") or []), "note": v.get("note", "")}
               for n, v in idx["testing"].items() if n in sets]
    listed = {t["name"] for t in testing} | {"current"}
    # A rule set in neither list (added without updating the index) is shown as testing everywhere.
    testing += [{"name": n, "segments": [], "note": "not in config/experiment_index.yaml"}
                for n in sorted(sets) if n not in listed and n not in idx["archived"]]
    return {"rule_sets": sorted(sets), "testing": testing,
            "archived": sorted(n for n in idx["archived"] if n in sets), "segments": list(engine.SEGMENTS)}


@router.get("/history")
def history_progress():
    """Progress of the history download (stocks done/total, candles saved, time left, failures)."""
    from backend.backtest.data import progress_snapshot
    return progress_snapshot()


@router.post("/history")
def download_history(kind: Literal["standard", "older_daily", "older_hourly", "hourly_2016", "index_hourly", "option_prices"] = "standard"):
    """Start a history download in the background; poll GET /history for progress. ``older_daily``: daily prices
    from 2015, kept apart from the live ones (daily bottoms, round 2). ``older_hourly``: 1H prices for the sweep test on older prices;
    ``hourly_2016``: the same for its 2016-2021 test. ``index_hourly``: NIFTY and BANKNIFTY from 2015.
    ``option_prices``: stock and index option closes for the credit spread test (from NSE, no Kite login)."""
    from backend.backtest.data import PROGRESS
    from backend.options import spread_files
    if spread_files.LOCK.locked() or (jobs._job_lock.locked() and kind != "option_prices") or PROGRESS.get("status") in ("starting", "running"):
        return {"status": "busy"}

    def run():
        result = {"standard": jobs.history_backfill, "older_daily": jobs.older_daily_history,
                  "older_hourly": jobs.older_hourly_history,
                  "hourly_2016": lambda: jobs.older_hourly_history(test="sweep_2016"),
                  "index_hourly": jobs.index_hourly_history, "option_prices": spread_files.download}[kind]()
        if result.get("status") in ("error", "skipped", "busy") and PROGRESS.get("status") not in ("done", "error"):
            PROGRESS.update(status="error", message=result.get("reason") or "history download failed")

    PROGRESS.update(status="starting", done=0, total=0, message=None, errors=[])
    threading.Thread(target=run, daemon=True, name="history-backfill").start()
    return {"status": "started"}


@router.post("")
def start(data: RunRequest):
    try:
        run_id = engine.start_backtest(data.segment, data.rule_set, data.start_date, data.end_date,
                                       data.max_symbols, data.daily_only, data.split_date)
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"id": run_id, "status": "running"}


@router.get("")
def runs(limit: int = Query(30, ge=1, le=500),
         date_from: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
         date_to: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$")):
    return {"runs": engine.list_runs(limit, date_from, date_to)}


class BatchRequest(BaseModel):
    start_date: date
    end_date: date
    split_date: date | None = None
    only: list[str] | None = Field(default=None, max_length=20)   # job keys; default every trading setup


@router.get("/batch")
def batches():
    """All-setups backtests (latest first) and the list of setups a batch covers."""
    from backend.backtest import batch
    return {"batches": batch.list_batches(), "jobs": [{"key": k, "label": v} for k, v in batch.JOBS]}


@router.post("/batch")
def start_batch(data: BatchRequest):
    """Backtest every trading setup on the same dates, one after another; one Excel file at the end."""
    from backend.backtest import batch
    try:
        batch_id = batch.start_batch(data.start_date, data.end_date, data.split_date, data.only)
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"id": batch_id, "status": "running"}


@router.get("/batch/{batch_id}")
def get_batch(batch_id: int):
    from backend.backtest import batch
    result = batch.get_batch(batch_id)
    if not result:
        raise HTTPException(status_code=404, detail="Batch not found")
    return result


@router.get("/batch/{batch_id}/file")
def batch_file(batch_id: int):
    from backend.backtest import batch
    path = batch.file_path(batch_id)
    if not path:
        raise HTTPException(status_code=404, detail="The file for this batch is not ready")
    import os
    return FileResponse(path, filename=os.path.basename(path),
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@router.get("/compare")
def compare(ids: str = Query(..., pattern=r"^\d+(,\d+){0,5}$")):
    return engine.compare([int(i) for i in ids.split(",")])


@router.delete("")
def delete_finished():
    """Delete every finished, failed or interrupted run (running ones are kept)."""
    return {"deleted": engine.delete_finished_runs()}


@router.delete("/{run_id}")
def delete(run_id: int):
    outcome = engine.delete_run(run_id)
    if outcome == "not_found":
        raise HTTPException(status_code=404, detail="Backtest not found")
    if outcome == "running":
        raise HTTPException(status_code=409, detail="This backtest is still running; delete it when it finishes")
    return {"deleted": run_id}


@router.get("/{run_id}")
def run(run_id: int, trades: bool = False):
    result = engine.get_run(run_id, with_trades=trades)
    if not result:
        raise HTTPException(status_code=404, detail="Backtest not found")
    return result
