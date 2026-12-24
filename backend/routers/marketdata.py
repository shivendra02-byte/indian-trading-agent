"""Market data layer, market calendar and pause-switch routes."""

from __future__ import annotations

import threading
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from backend.brokers.kite import get_kite_status
from backend.marketdata import jobs
from backend.marketdata.candles import INTERVALS, get_candles, resample_4h, resample_weekly
from backend.marketdata.instruments import ban_status, fno_universe, instrument_summary
from backend.marketdata.store import ensure_marketdata_tables
from backend.system_state import get_pause_state, set_paused
from backend.db import get_db
from tradingagents.utils.market_calendar import EXCHANGES, exchange_status, upcoming_closures

router = APIRouter(tags=["marketdata"])


class PauseRequest(BaseModel):
    paused: bool
    reason: str | None = Field(default=None, max_length=200)


@router.get("/api/system/pause")
def pause_state():
    return get_pause_state()


@router.post("/api/system/pause")
def update_pause(data: PauseRequest):
    return set_paused(data.paused, data.reason)


@router.get("/api/scheduler/status")
def scheduler_status():
    from backend.scheduler import scheduler
    return scheduler.status()


@router.get("/api/scans/cash-swing")
def cash_swing_latest(signal_date: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$")):
    from backend.signals.cash_swing import latest_run
    return latest_run(signal_date) or {"status": "none", "candidates": []}


@router.post("/api/scans/cash-swing/run")
def cash_swing_run():
    """Run the daily cash swing scan now (uses the latest completed daily bars)."""
    from backend.signals.cash_swing import run_scan
    return run_scan(force=True)


@router.get("/api/scans/cup-handle")
def cup_handle_latest():
    from backend.signals.cash_swing import latest_run
    from backend.signals.cup_handle import SEGMENT
    return latest_run(segment=SEGMENT) or {"status": "none", "candidates": []}


@router.post("/api/scans/cup-handle/run")
def cup_handle_run():
    """Run the cup-and-handle scan now on the latest completed daily bars."""
    from backend.signals.cup_handle import run_scan
    return run_scan(force=True)


@router.get("/api/scans/wolfe")
def wolfe_latest():
    from backend.signals.cash_swing import latest_run
    from backend.signals.wolfe import SEGMENT
    return latest_run(segment=SEGMENT) or {"status": "none", "candidates": []}


@router.post("/api/scans/wolfe/run")
def wolfe_run():
    """Run the Wolfe Wave scan now on the latest completed daily bars."""
    from backend.signals.wolfe import run_scan
    return run_scan(force=True)


@router.get("/api/scans/reversal")
def reversal_latest():
    """Latest cash reversal scan (daily, shadow) — replaces the Wolfe Wave scan."""
    from backend.signals.cash_swing import latest_run
    from backend.signals.reversal import CASH_SEGMENT
    return latest_run(segment=CASH_SEGMENT) or {"status": "none", "candidates": []}


@router.post("/api/scans/reversal/run")
def reversal_run():
    """Run the cash reversal scan now on the latest completed daily bars."""
    from backend.signals.reversal import run_scan
    return run_scan(force=True)


@router.get("/api/scans/vcp")
def vcp_latest():
    """Latest Minervini VCP scan (daily, cash, shadow)."""
    from backend.signals.cash_swing import latest_run
    from backend.signals.vcp import SEGMENT
    return latest_run(segment=SEGMENT) or {"status": "none", "candidates": []}


@router.post("/api/scans/vcp/run")
def vcp_run():
    """Run the VCP scan now on the latest completed daily bars."""
    from backend.signals.vcp import run_scan
    return run_scan(force=True)


@router.get("/api/scans/high52")
def high52_latest():
    """Latest 52-week-high cash breakout scan (daily, live, 7 Dec 2026)."""
    from backend.signals.cash_swing import latest_run
    from backend.signals.high52 import SEGMENT
    return latest_run(segment=SEGMENT) or {"status": "none", "candidates": []}


@router.post("/api/scans/high52/run")
def high52_run():
    """Run the 52-week-high scan now on the latest completed daily bars."""
    from backend.signals.high52 import run_scan
    return run_scan(force=True)


@router.get("/api/scans/winner-dip")
def winner_dip_latest():
    """Latest dip-in-a-winner cash scan (daily, live, 8 Dec 2026)."""
    from backend.signals.cash_swing import latest_run
    from backend.signals.winner_dip import SEGMENT
    return latest_run(segment=SEGMENT) or {"status": "none", "candidates": []}


@router.post("/api/scans/winner-dip/run")
def winner_dip_run():
    """Run the dip-in-a-winner scan now on the latest completed daily bars."""
    from backend.signals.winner_dip import run_scan
    return run_scan(force=True)


@router.get("/api/scans/sector-leaders")
def sector_leaders_latest():
    """Latest sector-leaders cash scan (daily, shadow, 9 Dec 2026); detail.sectors = each index's regime and leaders."""
    from backend.signals.cash_swing import latest_run
    from backend.signals.sector_leaders import SEGMENT
    return latest_run(segment=SEGMENT) or {"status": "none", "candidates": []}


@router.post("/api/scans/sector-leaders/run")
def sector_leaders_run():
    """Run the sector-leaders scan now on the latest completed daily bars."""
    from backend.signals.sector_leaders import run_scan
    return run_scan(force=True)


@router.get("/api/scans/triangles")
def triangles_today():
    """Today page: forming triangles (shortlist) and the open triangle trades (24 Dec 2026, on trial)."""
    from backend.signals.triangles import today_view
    return today_view()


@router.post("/api/scans/triangles/run")
def triangles_run():
    """Run the triangle scan now on the latest completed daily bars."""
    from backend.signals.triangles import run_scan
    return run_scan(force=True)


@router.get("/api/sectors/status")
def sectors_status():
    """Which industry maps to which index, the names not found in the instrument master, and the
    size-gate member lists."""
    from backend.marketdata import sectors
    r = sectors.resolve()
    gates = [g["index"] for g in sectors._cfg()["size_gates"]]
    return {**r, "size_lists": [sectors.list_status(g) for g in gates],
            "available_indices": sectors.available_index_names() if r["missing"] else []}


@router.post("/api/sectors/fetch-data")
def sectors_fetch_data():
    """Download the instrument master again if sector index names are missing, then the daily
    history of every sector / size-gate index that has too few bars (needs today's Kite login)."""
    from backend.marketdata.jobs import sector_index_data_job
    return sector_index_data_job(force=True)


@router.post("/api/sectors/size-lists/refresh")
def sectors_size_lists_refresh():
    from backend.marketdata.sectors import refresh_size_lists
    return refresh_size_lists(force=True)


@router.post("/api/sectors/size-lists/upload")
async def sectors_size_list_upload(request: Request, index: str):
    """Upload a member list CSV (e.g. ind_niftymidcap100list.csv) when the server can't download it."""
    from backend.marketdata.sectors import import_size_list
    try:
        return import_size_list(index, await _body_text(request))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/api/scans/lowvol-mom")
def lowvol_mom_latest():
    """Latest low-vol momentum ranking (monthly portfolio, live, 8 Dec 2026)."""
    from backend.signals.cash_swing import latest_run
    from backend.signals.lowvol_mom import SEGMENT
    return latest_run(segment=SEGMENT) or {"status": "none", "candidates": []}


@router.post("/api/scans/lowvol-mom/run")
def lowvol_mom_run():
    """On the last trading day of the month: the rebalance. Any other day: a ranking preview (not journaled)."""
    from backend.signals.lowvol_mom import run_scan
    return run_scan(force=True)


@router.get("/api/scans/fhm/{group}")
def fhm_latest(group: str):
    """Latest first-half-hour momentum scan (``nse`` or ``mcx``, 7 Dec 2026)."""
    from backend.signals.cash_swing import latest_run
    from backend.signals.fhm import SCAN_SEGMENTS
    if group not in SCAN_SEGMENTS:
        raise HTTPException(404, "group must be nse or mcx")
    return latest_run(segment=SCAN_SEGMENTS[group]) or {"status": "none", "candidates": []}


@router.post("/api/scans/fhm/{group}/run")
def fhm_run(group: str):
    """Run the first-half-hour momentum scan now (uses today's entry bar if it is synced)."""
    from backend.signals.fhm import SCAN_SEGMENTS, run_scan
    if group not in SCAN_SEGMENTS:
        raise HTTPException(404, "group must be nse or mcx")
    return run_scan(group)


@router.get("/api/stage")
def stage_of(token: int):
    """Weinstein / Minervini stage and trend template of an instrument's stored daily bars."""
    from backend.marketdata.candles import get_candles
    from backend.signals.stage import classify
    return classify(get_candles(token, "day", limit=400))


@router.get("/api/exit-warnings")
def exit_warnings(limit: int = 100):
    """Minervini top signals found on longs you hold (information only)."""
    from backend.signals.exit_warnings import list_warnings
    return {"warnings": list_warnings(limit=max(1, min(limit, 500)))}


@router.post("/api/exit-warnings/run")
def exit_warnings_run():
    from backend.signals.exit_warnings import run
    return run()


@router.get("/api/scans/nifty-options")
def nifty_options_latest():
    """Latest 5-minute NIFTY option-buying scan and today's signals with their outcome."""
    from datetime import date
    from backend.journal.store import list_records
    from backend.signals.cash_swing import latest_run
    from backend.signals.nifty_options import SCAN_SEGMENT, SEGMENT, option_premium_move, settings
    recs = list_records("segment = ?", (SEGMENT,), limit=60)
    for r in recs:
        r["premium"] = option_premium_move(r) if r.get("fill_ts") else None
    cfg = settings()
    from backend.signals.nifty_options import live_books
    return {"latest_run": latest_run(segment=SCAN_SEGMENT), "records": recs, "today": date.today().isoformat(),
            "books": live_books(),
            "settings": {k: cfg[k] for k in ("enabled", "setups", "first_signal", "last_signal", "exit_time",
                                               "target_r", "expiry_day_cutoff", "max_signals_per_setup_day")},
            "shadow": "nifty_options" in __import__("backend.decision.config", fromlist=["get_config"])
            .get_config().global_.shadow_strategies}


@router.post("/api/scans/nifty-options/run")
def nifty_options_run():
    """Run the NIFTY option-buying scan now on the latest stored 5-minute bar."""
    from backend.signals.nifty_options import run_scan
    return run_scan(force=True)


@router.get("/api/options/premiums")
def option_premiums_status():
    """Real option premium recording: days recorded, contracts and bars, recent days."""
    from backend.options.premium_recorder import status
    return status()


@router.post("/api/options/premiums/run")
def option_premiums_run():
    """Record today's (after the close) and any missed recent days' option premiums now."""
    from backend.options.premium_recorder import run
    return run(force=True)


@router.get("/api/scans/orb")
def orb_latest():
    from backend.signals.cash_swing import latest_run
    from backend.signals.orb import SCAN_SEGMENT
    return latest_run(segment=SCAN_SEGMENT) or {"status": "none", "candidates": []}


@router.post("/api/scans/orb/run")
def orb_run():
    """Run the opening range breakout scan now on the latest completed 10-minute bar."""
    from backend.signals.orb import run_orb_scan
    return run_orb_scan(force=True)


@router.get("/api/scans/nr7")
def nr7_latest():
    """NR7 book: the watchlist (recent and active), the latest evening shortlist and 1H trigger runs."""
    from datetime import date as _date
    from backend.signals import nr7
    from backend.signals.cash_swing import latest_run
    cfg = nr7.settings()
    return {"watchlist": nr7.watchlist(), "active": nr7.watchlist(_date.today()),
            "shortlist_run": latest_run(segment=nr7.DAILY_SCAN), "trigger_run": latest_run(segment=nr7.TRIGGER_SCAN),
            "settings": {k: cfg[k] for k in ("enabled", "lookback", "shortlist_size", "min_score", "watch_sessions",
                                               "min_rr", "max_extension_atr", "stop_buffer_atr", "max_hold_trading_days")}}


@router.post("/api/scans/nr7/shortlist")
def nr7_shortlist(notify: bool = False):
    """Build the NR7 watchlist now from the last completed daily bars (Telegram only with notify=true)."""
    from backend.signals import nr7
    return nr7.run_shortlist(force=True, notify=notify)


@router.post("/api/scans/nr7/trigger")
def nr7_trigger():
    """Check the watched NR7 stocks against the latest completed 1H bar now."""
    from backend.signals import nr7
    return nr7.run_trigger(force=True)


@router.get("/api/scans/hourly/{group}")
def hourly_latest(group: Literal["nse", "mcx"]):
    from backend.signals.cash_swing import latest_run
    from backend.signals.fno import GROUPS
    return latest_run(segment=GROUPS[group]) or {"status": "none", "candidates": []}


@router.post("/api/scans/hourly/{group}/run")
def hourly_run(group: Literal["nse", "mcx"]):
    """Run the hourly scan now on the latest completed 1h bar."""
    from backend.signals.fno import run_hourly_scan
    return run_hourly_scan(group, force=True)


@router.get("/api/decision-engine/config")
def decision_config():
    """The active decision-engine configuration (read-only) and its rule version."""
    from backend.decision.config import config_path, get_config
    cfg = get_config()
    return {"rule_version": cfg.rule_version, "path": config_path().name,
            "config": cfg.model_dump(by_alias=True, exclude={"rule_version"})}


@router.get("/api/market-calendar/status")
def calendar_status():
    return {
        "exchanges": [exchange_status(ex) for ex in EXCHANGES],
        "upcoming": {ex: upcoming_closures(ex, days=60) for ex in EXCHANGES},
    }


@router.get("/api/marketdata/status")
def status():
    ensure_marketdata_tables()
    kite = get_kite_status()
    return {
        "kite_connected_today": kite["connected_today"],
        "pause": get_pause_state(),
        "instruments": instrument_summary(),
        "ban_list": {k: v for k, v in ban_status().items()},
        "recent_runs": jobs.recent_runs(10),
    }


@router.post("/api/marketdata/refresh-instruments")
def refresh_instruments():
    result = jobs.morning_refresh()
    if result.get("status") == "error":
        raise HTTPException(status_code=400, detail=result.get("reason") or "Instrument refresh failed")
    return result


@router.post("/api/marketdata/sync-candles")
def sync_candles(interval: Literal["10minute", "60minute", "day"] | None = None):
    """Start a candle sync in the background; check /status for the result."""
    if jobs._job_lock.locked():
        return {"status": "busy"}
    intervals = (interval,) if interval else None
    threading.Thread(target=jobs.candle_sync, kwargs={"intervals": intervals}, daemon=True).start()
    return {"status": "started"}


@router.get("/api/marketdata/universe")
def universe():
    ensure_marketdata_tables()
    stocks = fno_universe()
    return {"count": len(stocks), "ban_list": ban_status(), "stocks": stocks}


@router.get("/api/marketdata/candles")
def candles(
    token: int = Query(..., ge=1),
    interval: Literal["10minute", "60minute", "day", "4h", "week"] = "60minute",
    limit: int = Query(200, ge=1, le=5000),
):
    ensure_marketdata_tables()
    with get_db() as conn:
        inst = conn.execute(
            "SELECT tradingsymbol, exchange, segment FROM instruments WHERE instrument_token = ?", (token,)
        ).fetchone()
    if not inst:
        raise HTTPException(status_code=404, detail="Unknown instrument token")
    exchange = "MCX" if inst["exchange"] == "MCX" else "NSE"
    if interval == "4h":
        rows = resample_4h(get_candles(token, "60minute", limit=limit * 4 + 8), exchange)[-limit:]
    elif interval == "week":
        rows = resample_weekly(get_candles(token, "day", limit=limit * 5 + 5))[-limit:]
    else:
        assert interval in INTERVALS
        rows = get_candles(token, interval, limit=limit)
    return {"token": token, "symbol": inst["tradingsymbol"], "interval": interval, "candles": rows}


# --- cash universe: F&O + NIFTY 500, ASM/GSM list (26 Nov 2026) ----------------------------------

MAX_LIST_BYTES = 3_000_000


@router.get("/api/marketdata/cash-universe")
def cash_universe_status():
    from backend.marketdata.cash_universe import summary
    return summary()


@router.post("/api/marketdata/nifty500/refresh")
def nifty500_refresh():
    from backend.marketdata.cash_universe import refresh_nifty500
    return refresh_nifty500(force=True)


async def _body_text(request: Request) -> str:
    data = await request.body()
    if not data:
        raise HTTPException(400, "empty file")
    if len(data) > MAX_LIST_BYTES:
        raise HTTPException(413, "file too large")
    return data.decode("utf-8-sig", "replace")


@router.post("/api/marketdata/nifty500/upload")
async def nifty500_upload(request: Request):
    """Upload ind_nifty500list.csv (niftyindices.com) when the server can't download it.
    The new stocks get instruments at the next morning refresh."""
    from backend.marketdata.cash_universe import import_nifty500
    try:
        return import_nifty500(await _body_text(request))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/api/marketdata/surveillance/upload")
async def surveillance_upload(request: Request):
    """Upload NSE's daily surveillance file (REG1_IND<ddmmyy>.csv) when the download is blocked."""
    from backend.marketdata.cash_universe import import_surveillance
    try:
        return import_surveillance(await _body_text(request))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
