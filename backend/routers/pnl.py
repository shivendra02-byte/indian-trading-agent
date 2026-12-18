"""Today's P&L across your futures trades and the system's paper trades."""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Query

router = APIRouter(prefix="/api/pnl", tags=["pnl"])


@router.get("/today")
def pnl_today(day: date | None = Query(None, description="defaults to today")):
    from backend.pnl_today import today_summary
    return today_summary(day)


@router.get("/performance")
def pnl_performance(days: int | None = Query(None, ge=1, le=3650, description="closed in the last N days; empty = all")):
    from backend.system_performance import performance
    return performance(days)


@router.get("/live-feed")
def live_feed_status():
    """State of the Kite WebSocket feed that drives the live open P&L."""
    from backend.marketdata.live import feed
    return feed.status()
