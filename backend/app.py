"""FastAPI application for the Indian Market Trading Agent."""

import sys
import os
import time

# All times in the app are Indian Standard Time (the server itself runs on UTC).
os.environ["TZ"] = os.environ.get("TRADINGAGENTS_TZ", "Asia/Kolkata")
if hasattr(time, "tzset"):
    time.tzset()

# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"), override=True)

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from contextlib import asynccontextmanager
from backend.db import ensure_db
from backend.marketdata import ensure_marketdata_tables
from backend.auth import AuthMiddleware, allowed_origins
from backend.routers import market_data, analysis, watchlist, backtest, strategies, scanner, performance, recommender, settings as settings_router, news as news_router, simulation as simulation_router, insights as insights_router, fii_dii as fii_dii_router, calendar as calendar_router, concentration as concentration_router, signal_performance as signal_performance_router, regime as regime_router, confidence_calibration as confidence_calibration_router, shadow_trades as shadow_trades_router, memory as memory_router, auth as auth_router, kite as kite_router, equity_portfolio as equity_portfolio_router, positions as positions_router, telegram as telegram_router, marketdata as marketdata_router, journal as journal_router, rule_backtests as rule_backtests_router, options as options_router, backups as backups_router, divergence as divergence_router, chart_patterns as chart_patterns_router, ideas as ideas_router, my_trades as my_trades_router, momentum as momentum_router, pnl as pnl_router, research as research_router, my_views as my_views_router, autotune as autotune_router, chart_learning as chart_learning_router, books as books_router, setup_grades as setup_grades_router
from backend.settings_manager import load_api_keys_into_env, apply_llm_config_to_default
from tradingagents.utils.ticker import InvalidTickerError


@asynccontextmanager
async def lifespan(app: FastAPI):
    ensure_db()
    ensure_marketdata_tables()
    from backend.backtest.engine import recover_interrupted
    recover_interrupted()
    from backend.backtest.batch import recover_interrupted as recover_batches
    recover_batches()
    from backend.autotune.engine import recover_interrupted as recover_autotune
    recover_autotune()
    from backend.chart_learning.store import interrupt_running as recover_chart_studies
    recover_chart_studies()
    from backend.db import install_localtime_triggers
    from backend.journal.store import ensure_journal_table
    from backend.signals.cash_swing import ensure_scan_tables
    ensure_journal_table()
    ensure_scan_tables()
    from backend.options.store import ensure_option_tables
    ensure_option_tables()
    install_localtime_triggers()
    # Load API keys from DB (UI takes priority over .env)
    load_api_keys_into_env()
    # Apply saved LLM config to DEFAULT_CONFIG
    apply_llm_config_to_default()
    from backend.scheduler import scheduler, scheduler_enabled
    if scheduler_enabled():
        scheduler.start()
    from backend.marketdata.live import feed, feed_enabled
    if scheduler_enabled() and feed_enabled():
        feed.start()                 # Kite WebSocket last prices for the live P&L (24 Nov 2026)
    yield
    scheduler.stop()
    feed.stop()


app = FastAPI(
    title="Indian Market Trading Agent",
    description="AI-powered short-term trading decisions for NSE/BSE",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins(),
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "X-CSRF-Token"],
)

# This middleware covers every /api HTTP route and every /api WebSocket route.
# WebSocket failures are sent as a close frame before endpoint code can accept
# the connection, so analysis/backtest/scanner streams cannot bypass auth.
app.add_middleware(AuthMiddleware)


@app.exception_handler(InvalidTickerError)
async def invalid_ticker(request: Request, exc: InvalidTickerError):
    # normalize_ticker is the single gate for user-supplied symbols; a bad one
    # is the caller's mistake, not a server error.
    return JSONResponse(status_code=400, content={"detail": str(exc)})


app.include_router(auth_router.router)
app.include_router(market_data.router)
app.include_router(analysis.router)
app.include_router(watchlist.router)
app.include_router(my_views_router.router)
app.include_router(backtest.router)
app.include_router(strategies.router)
app.include_router(scanner.router)
app.include_router(performance.router)
app.include_router(recommender.router)
app.include_router(settings_router.router)
app.include_router(news_router.router)
app.include_router(simulation_router.router)
app.include_router(insights_router.router)
app.include_router(fii_dii_router.router)
app.include_router(calendar_router.router)
app.include_router(concentration_router.router)
app.include_router(signal_performance_router.router)
app.include_router(regime_router.router)
app.include_router(confidence_calibration_router.router)
app.include_router(shadow_trades_router.router)
app.include_router(memory_router.router)
app.include_router(kite_router.router)
app.include_router(equity_portfolio_router.router)
app.include_router(positions_router.router)
app.include_router(telegram_router.router)
app.include_router(marketdata_router.router)
app.include_router(journal_router.router)
app.include_router(rule_backtests_router.router)
app.include_router(autotune_router.router)
app.include_router(chart_learning_router.router)
app.include_router(options_router.router)
app.include_router(backups_router.router)
app.include_router(divergence_router.router)
app.include_router(chart_patterns_router.router)
app.include_router(ideas_router.router)
app.include_router(my_trades_router.router)
app.include_router(momentum_router.router)
app.include_router(pnl_router.router)
app.include_router(research_router.router)
app.include_router(books_router.router)
app.include_router(setup_grades_router.router)


@app.get("/api/health")
def health():
    return {"status": "ok", "service": "indian-trading-agent"}


@app.get("/api/config")
def get_config():
    from tradingagents.default_config import DEFAULT_CONFIG
    safe_keys = [
        "llm_provider", "deep_think_llm", "quick_think_llm",
        "market", "default_exchange", "trading_style",
        "max_debate_rounds", "max_risk_discuss_rounds",
        "dry_run", "order_execution_enabled",
        "max_position_value", "max_loss_per_trade", "max_daily_loss",
        "max_open_positions",
    ]
    return {k: DEFAULT_CONFIG.get(k) for k in safe_keys}
