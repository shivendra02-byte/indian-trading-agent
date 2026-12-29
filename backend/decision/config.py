"""Loader for config/decision_engine.yaml — the single source of trading parameters.

* Validated on load (pydantic); a bad file stops the app rather than trading on
  wrong numbers.
* Safety switches are enforced: paper_trading_only must be true and
  live_order_execution, averaging_down and forced_trades must be false.
* ``rule_version`` is a short hash of the file; every journal record stores it.
* ``TRADINGAGENTS_DECISION_CONFIG`` points at another file (tests, experiments).
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator, model_serializer

DEFAULT_PATH = Path(__file__).resolve().parents[2] / "config" / "decision_engine.yaml"
TIMEFRAMES = ("5minute", "10minute", "15minute", "30m", "60minute", "1h", "2h", "4h", "day", "week")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SystemCfg(_Strict):
    paper_trading_only: bool
    live_order_execution: bool
    averaging_down: bool
    forced_trades: bool

    @model_validator(mode="after")
    def _safe(self):
        if not self.paper_trading_only or self.live_order_execution:
            raise ValueError("this build is paper-trading only: live_order_execution must be false")
        if self.averaging_down:
            raise ValueError("averaging_down must be false")
        if self.forced_trades:
            raise ValueError("forced_trades must be false")
        return self


class RiskCfg(_Strict):
    risk_per_trade_pct: float = Field(gt=0, le=2)
    max_open_positions: int = Field(ge=1, le=10)
    max_open_risk_pct: float = Field(gt=0, le=10)
    max_margin_blocked_pct: float = Field(gt=0, le=100)
    max_total_deployed_pct: float = Field(gt=0, le=100)


class LimitsCfg(_Strict):
    max_new_trades_day: int = Field(ge=0)
    max_new_trades_week: int = Field(ge=0)
    max_ai_evaluations_day: int = Field(ge=0)
    # A signal on an instrument that already has a trade open in the same book
    # (segment + symbol) is not taken: live it is journaled as not_selected
    # (shadow-tracked); backtests leave it out of the trade counts.
    one_open_trade_per_instrument: bool = True


class DrawdownCfg(_Strict):
    daily_loss_pct: float = Field(gt=0)
    weekly_loss_pct: float = Field(gt=0)
    peak_drawdown_pct: float = Field(gt=0)


class ScoringCfg(_Strict):
    min_shortlist_score: float = Field(ge=0, le=100)
    min_rr: float = Field(ge=1)
    weights: dict[str, float]

    @model_validator(mode="after")
    def _weights(self):
        expected = {"htf_trend", "setup_quality", "volume_oi", "rr_stop", "regime_fit", "relative_strength"}
        if set(self.weights) != expected:
            raise ValueError(f"scoring.weights must have exactly {sorted(expected)}")
        if abs(sum(self.weights.values()) - 100) > 1e-6:
            raise ValueError("scoring.weights must add up to 100")
        return self


class GeometryCfg(_Strict):
    stop_buffer_atr: float = Field(ge=0)
    min_stop_atr: float = Field(gt=0)
    max_stop_atr: float = Field(gt=0)
    max_rr: float = Field(gt=0)
    no_level_rr: float = Field(gt=0)
    swing_fractal_bars: int = Field(ge=1, le=5)


Regime = Literal["STRONG_UP", "STRONG_DOWN", "MODERATE_UP", "MODERATE_DOWN", "SIDEWAYS", "HIGH_VOL", "UNSTABLE"]


class RegimeCfg(_Strict):
    high_vol_ratio: float = Field(gt=1)
    adx_period: int = Field(ge=5)
    adx_trend_min: float
    adx_sideways_max: float
    # EMAs aligned + sloping but ADX in [adx_moderate_min, adx_trend_min) → MODERATE_UP / MODERATE_DOWN
    # (agreed 24 Nov 2026); None = no moderate tier (those days are UNSTABLE).
    adx_moderate_min: float | None = None
    ema_slope_bars: int = Field(ge=1)
    # Hysteresis (27 Nov 2026, research: Berzal & García's switching margin; experiment only, live off):
    # a new label counts only after ``confirm_days`` days in a row (1 = off), and a STRONG_x trend stays
    # STRONG_x while ADX ≥ ``adx_trend_exit`` (None = off; must be below adx_trend_min).
    confirm_days: int = Field(default=1, ge=1, le=10)
    adx_trend_exit: float | None = None
    # Experiments (9 Dec 2026, live off): ``ema_slope_min_atr`` — EMA50 must move at least this many
    # ATR(14) over ``ema_slope_bars`` to count as rising / falling (None = any move, the live rule);
    # ``high_vol_trend_all`` — a HIGH_VOL bar with close/EMA20/EMA50 aligned counts as that trend in the
    # instability check for every caller (NSE too; MCX already does this per call).
    ema_slope_min_atr: float | None = Field(default=None, ge=0)
    high_vol_trend_all: bool = False
    instability_changes: int = Field(ge=1)
    instability_window: int = Field(ge=2)
    min_daily_bars: int = Field(ge=50)


class Permission(_Strict):
    directions: list[Literal["long", "short"]]
    risk_mult: float = Field(gt=0, le=1)
    preferred: bool = False
    min_volume_ratio: float | None = None
    with_trend_only: bool = False


class TrailingCfg(_Strict):
    start_r: float = Field(gt=0)
    trail_atr: float = Field(gt=0)


class ExitCfg(_Strict):
    """The real exit (journal and backtests). ``fixed``: stop, target, time stop.
    ``breakeven``: once ``breakeven_at_r`` in favour (on a closed bar), the stop
    moves to entry + ``breakeven_lock_r`` R. ``breakeven_trail``: breakeven, then
    from ``trail_start_r`` the stop trails ``trail_atr`` ATR behind the best
    close (never below breakeven). The target and time stop stay in place."""
    mode: Literal["fixed", "breakeven", "breakeven_trail", "step_trail"] = "fixed"
    # step_trail (17 Dec 2026): the stop shifts step_move_atr ATR for every step_atr ATR in our favour
    step_atr: float | None = Field(default=None, gt=0, le=5)
    step_move_atr: float | None = Field(default=None, gt=0, le=5)
    # early exit (18 Dec 2026): close at the close of bar N (the fill bar is bar 1) unless the trade has
    # been early_exit_min_r R in favour by then. Any mode; None = off.
    early_exit_bars: int | None = Field(default=None, ge=1, le=50)
    early_exit_min_r: float | None = Field(default=None, gt=0, le=3)
    breakeven_at_r: float = Field(default=1.0, gt=0, le=5)
    breakeven_lock_r: float = Field(default=0.0, ge=0, lt=1)
    trail_start_r: float = Field(default=1.0, gt=0, le=5)
    trail_atr: float = Field(default=2.0, gt=0, le=10)

    @model_serializer(mode="wrap")
    def _plain(self, handler):
        """Without the step settings when they are not used: the other rules keep their old form."""
        return {k: v for k, v in handler(self).items() if v is not None}

    @model_validator(mode="after")
    def _order(self):
        if self.breakeven_lock_r >= self.breakeven_at_r:
            raise ValueError("breakeven_lock_r must be below breakeven_at_r")
        if self.mode == "breakeven_trail" and self.trail_start_r < self.breakeven_at_r:
            raise ValueError("trail_start_r must be at or above breakeven_at_r")
        if self.mode == "step_trail" and self.step_atr is None:
            raise ValueError("step_trail needs step_atr")
        if self.early_exit_min_r is not None and self.early_exit_bars is None:
            raise ValueError("early_exit_min_r needs early_exit_bars")
        return self


class MyTradesCfg(_Strict):
    """Your own futures trades: the system follows each one on the contract's bars
    and works out the trailing stop with the engine's managed-exit rule (breakeven
    once ``breakeven_at_r`` in favour, then ``trail_atr`` ATR behind the best close
    from ``trail_start_r``). Defaults for new trades; each trade keeps its own copy."""
    interval: Literal["10minute", "60minute"] = "60minute"
    atr_period: int = Field(default=14, ge=2, le=50)
    breakeven_at_r: float = Field(default=1.0, ge=0.25, le=5)
    breakeven_lock_r: float = Field(default=0.0, ge=0, le=2)
    trail_start_r: float = Field(default=1.0, ge=0.25, le=10)
    trail_atr: float = Field(default=2.0, ge=0.5, le=10)
    notify_telegram: bool = True
    warn_stop_atr: float = Field(default=1.0, ge=0, le=5)   # warn when the stop is closer than this many ATR (0 = never)


class ReserveCfg(_Strict):
    after: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")   # HH:MM, India time
    reviews: int = Field(ge=0)


class ShadowReviewCfg(_Strict):
    enabled: bool = False
    max_per_day: int = Field(default=10, ge=0, le=100)
    include_shadow_strategies: bool = False   # also review records of setups in global.shadow_strategies


class LiveOnlyCfg(_Strict):
    """21 Dec 2026 ("keep these live … everything else in shadow, track only, no alert"): when enabled,
    only the books and setups listed here are live — AI-reviewed and alerted. Every other journal book
    and setup is shadow: still scanned and tracked, never sent to the AI, never alerted. ``books`` maps a
    journal segment (or "momentum" / "option_spreads") to its live setups; an empty list = every setup
    in that book. While active it decides alone; ``global.shadow_strategies`` and
    ``shadow_setups_by_book`` still label records from before ``since``."""
    enabled: bool = False
    since: str | None = None        # records signalled before this day keep the label they had
    books: dict[str, list[str]] = {}
    ended: dict[str, str] = {}      # 28 Dec 2026: listed book -> first day it is tracked only again (older records stay live)
    started: dict[str, dict[str, str]] = {}   # 29 Dec 2026: book -> setup -> first day it is live, when later than ``since``

    def active(self, on: str | None = None) -> bool:
        return self.enabled and not (on and self.since and str(on)[:10] < self.since)

    def allows(self, segment: str, setup: str | None, on: str | None = None) -> bool:
        if segment not in self.books:
            return False
        if segment in self.ended and not (on and str(on)[:10] < self.ended[segment]):
            return False
        if on and str(on)[:10] < self.started.get(segment, {}).get(setup or "", ""):
            return False
        allowed = self.books[segment]
        return not allowed or (setup is not None and setup in allowed)


class ShadowIdeasCfg(_Strict):
    """7 Dec 2026: send shadow-strategy trades as labelled ideas (rules only, unproven).
    The trade, its book and its tracking are unchanged; no AI review, no limits, no stop-move messages."""
    enabled: bool = False
    max_per_day: int = Field(default=4, ge=0, le=50)
    max_per_scan: int = Field(default=1, ge=1, le=10)
    setups: list[str] = []          # empty = every setup / segment in global.shadow_strategies
    exclude: list[str] = []         # 9 Dec 2026: shadow setups never sent as ideas (first-half-hour momentum)


class AiPanelCfg(_Strict):
    """AI review of shortlisted trades (one Claude call per trade, at most
    ``limits.max_ai_evaluations_day`` a day). Only reviews: it approves or rejects,
    never changes entry, stop, target or size. Approved trades are the paper book."""
    enabled: bool = True
    min_confidence: int = Field(default=60, ge=0, le=100)   # approve needs at least this
    notify_telegram: bool = True                             # alert every approved trade
    notify_unreviewed: bool = True                           # also alert shortlisted trades the AI limit skipped
    notify_limit_blocks: bool = True                         # one note a day per portfolio limit that blocks a trade
    timeout_seconds: int = Field(default=90, ge=10, le=600)
    # Per-book share of the daily AI reviews (agreed 23 Nov 2026). A book missing here is capped
    # only by ``limits.max_ai_evaluations_day``. In each scan only the book's top-scoring
    # shortlisted trade is reviewed; the rest are journaled as not_sent and shadow-tracked.
    reviews_per_day: dict[Literal["futures", "mcx", "cash", "option_spreads"], int] = {}
    top_per_scan: int = Field(default=1, ge=1, le=20)
    # Per-book override of top_per_scan (25 Nov 2026: MCX 2 — gold and silver often signal together).
    top_per_scan_books: dict[Literal["futures", "mcx", "cash", "option_spreads"], int] = {}
    # Part of a book's share kept for later in the day: e.g. futures {after: "13:15", reviews: 1}
    # → before 13:15 only (share − 1) reviews can be used, so the afternoon scans still get one.
    reserved_after: dict[Literal["futures", "mcx", "cash", "option_spreads"], "ReserveCfg"] = {}
    # 4 Dec 2026: also ask the AI about shortlisted trades the live panel skipped (budget, lower in the
    # scan, portfolio limit). The verdict is only stored (panel.shadow) to measure whether the AI's
    # approvals beat its rejections; it never alerts or changes a trade and is outside the live budget.
    shadow_review: ShadowReviewCfg | None = None
    shadow_ideas: ShadowIdeasCfg | None = None
    # 9 Dec 2026: setups approved by their rules without an AI call (setup → most approvals a day,
    # 0 = no cap). First-half-hour momentum holds a small drift into the close; the AI judged it by
    # whether the 1.5R target could be reached, which is not how the trade is meant to work.
    rules_only_setups: dict[str, int] = {}
    # Price history the AI sees (9 Dec 2026: 20 daily / 12 intraday bars hid where trends started).
    prompt_daily_bars: int = Field(default=20, ge=5, le=250)
    prompt_intraday_bars: int = Field(default=12, ge=5, le=200)

    @field_validator("reviews_per_day")
    @classmethod
    def _non_negative(cls, v: dict) -> dict:
        if any(n < 0 for n in v.values()):
            raise ValueError("reviews_per_day values must be >= 0")
        return v

    @model_validator(mode="after")
    def _reserve_within_share(self):
        for book, r in self.reserved_after.items():
            share = self.reviews_per_day.get(book)
            if share is None or r.reviews > share:
                raise ValueError(f"reserved_after.{book}.reviews must not exceed reviews_per_day.{book}")
        return self


SHADOW_NAMES = ("cup_handle", "wolfe", "orb", "momentum", "cash_swing", "stock_futures",
                "index_futures", "mcx", "option_spreads", "cash_reversal", "vcp", "reversal", "nr7",
                "rsi14_fade", "rsi2_fade", "trendline_bounce", "trendline_break", "triangle_breakout",
                "sector_leaders", "sweep_trend", "sweep_range", "winner_dip", "lowvol_mom",
                "pullback_wide")


class IdeasCfg(_Strict):
    """Ideas tracker (22 Nov 2026; retired 11 Dec 2026 with the alerts section): when off, the
    scheduler no longer re-evaluates logged ideas. The records and the page stay."""
    enabled: bool = True


class StopAlertsCfg(_Strict):
    """Telegram "move your stop" messages for trades you were alerted on (asked 23 Nov 2026):
    once when the managed stop leaves the initial stop (breakeven / trailing), then each time it
    moves at least ``min_move_r`` R further. Checked on every tracker run (hourly)."""
    enabled: bool = True
    min_move_r: float = Field(default=0.25, gt=0, le=5)


class LiveFeedCfg(_Strict):
    """Live prices from Kite's WebSocket feed (asked 24 Nov 2026): last traded price of the
    contracts of open trades, kept in memory only, used for the live P&L on the Today page.
    Never closes or moves a trade — stops, targets and trailing still run on completed bars."""
    enabled: bool = True
    max_age_seconds: int = Field(default=120, ge=5, le=3600)       # older live prices fall back to the last bar close
    refresh_tokens_seconds: int = Field(default=30, ge=5, le=600)  # how often the open-trade list is re-read
    max_instruments: int = Field(default=500, ge=1, le=3000)       # Kite allows 3000 per connection
    pnl_refresh_seconds: int = Field(default=5, ge=1, le=120)      # Today card polling while the feed is live
    quote_fallback: bool = True                                    # no feed price: one Kite LTP call for the card (8 Dec 2026)
    quote_cache_seconds: int = Field(default=30, ge=5, le=600)     # how long that fallback price is reused


class OptionDataCfg(_Strict):
    """End-of-day option data (exchange bhavcopy files) for the option spread
    strategy: download, implied volatility and Greeks. Data only — no signals."""
    enabled: bool = True
    symbols: dict[Literal["NSE", "BSE"], list[str]] = {"NSE": ["NIFTY", "BANKNIFTY"], "BSE": ["SENSEX"]}
    risk_free_rate: float = Field(default=0.065, ge=0, le=0.2)      # annual, for Black-76
    update_after: str = Field(default="19:00", pattern=r"^\d{2}:\d{2}$")   # IST, files are out by then
    update_until: str = Field(default="23:30", pattern=r"^\d{2}:\d{2}$")
    retry_minutes: int = Field(default=30, ge=5, le=240)
    recent_days: int = Field(default=7, ge=1, le=30)               # the daily update re-checks this many trading days
    max_history_days: int = Field(default=800, ge=30, le=2000)     # largest backfill range allowed
    request_pause_seconds: float = Field(default=1.0, ge=0, le=30) # be polite to the exchange sites
    nse_url: str = "https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{yyyymmdd}_F_0000.csv.zip"
    bse_url: str = "https://www.bseindia.com/download/Bhavcopy/Derivative/BhavCopy_BSE_FO_0_0_0_{yyyymmdd}_F_0000.CSV"


class DivergenceCfg(_Strict):
    """Regular RSI divergence on daily bars (trend-reversal warning). Alerts are
    information only: sent whether or not anything is shortlisted, never reviewed
    by the AI, never a paper trade. Every alert is tracked so its record can be judged."""
    enabled: bool = True
    rsi_period: int = Field(default=14, ge=2, le=50)
    swing_bars: int = Field(default=2, ge=1, le=5)            # fractal: k bars each side (2 = 5-bar swing)
    min_bars_apart: int = Field(default=5, ge=2, le=100)      # between the two swing points
    max_bars_apart: int = Field(default=60, ge=5, le=250)
    bullish_rsi_max: float = Field(default=40, ge=0, le=100)  # first low's RSI must be at or below this
    bearish_rsi_min: float = Field(default=60, ge=0, le=100)  # first high's RSI must be at or above this
    min_rsi_gap: float = Field(default=2.0, ge=0, le=50)      # RSI must differ by at least this
    trend_ema: int = Field(default=50, ge=5, le=400)          # reversal needs a prior trend: below (bullish) / above (bearish) this EMA
    require_trend: bool = True
    uptrend_sma: int = Field(default=200, ge=20, le=400)      # "pullback in an uptrend" = close above this SMA
    # live bullish alerts: all / only above the uptrend SMA / only below it (study 23 Nov 2026: below = +0.12R both halves)
    bullish_context: Literal["any", "pullback_in_uptrend", "below_uptrend_sma"] = "below_uptrend_sma"
    bearish_alert: Literal["all", "open_longs", "off"] = "open_longs"  # bearish = exit warning only for symbols you hold long
    study_split_date: str = Field(default="2025-06-01", pattern=r"^\d{4}-\d{2}-\d{2}$")   # history study: train before, test from
    stop_atr: float = Field(default=0.25, ge=0, le=3)         # risk unit: beyond the second swing by this many ATR
    track_bars: int = Field(default=20, ge=5, le=120)         # outcome window
    min_turnover_cr: float = Field(default=50, ge=0)          # stocks only: 20-day average, crore
    include_stocks: bool = True
    include_indices: bool = True
    include_mcx: bool = True
    notify_telegram: bool = True
    max_alerts_per_message: int = Field(default=25, ge=1, le=100)


class TopWarningsCfg(_Strict):
    """Minervini's top signals as exit warnings for longs you hold (agreed 25 Nov 2026).
    Stored for every held long; Telegram only when ``alert`` is on (off until studied)."""
    enabled: bool = True
    alert: bool = False
    climax_window: int = Field(default=5, ge=1, le=20)          # the climax bar must be this recent
    climax_lookback: int = Field(default=120, ge=20, le=400)    # largest 1-day gain of this many bars
    climax_extension_pct: float = Field(default=25, ge=0, le=200)   # close at least this far above the 50 SMA
    churn_volume_lookback: int = Field(default=60, ge=10, le=250)  # churning: highest volume of these bars...
    churn_close_max: float = Field(default=0.3, ge=0, le=1)     # ...closing in the bottom 30% of the day's range
    break_volume_mult: float = Field(default=1.5, ge=1, le=10)  # close below the 50 SMA on this × average volume
    volume_avg_days: int = Field(default=50, ge=5, le=250)
    distribution_window: int = Field(default=25, ge=5, le=100)  # heavy down days outnumber heavy up days by...
    distribution_excess: int = Field(default=3, ge=1, le=20)    # ...at least this many


class StageCfg(_Strict):
    """Weinstein / Minervini stage analysis on daily bars (agreed 25 Nov 2026): Stage 1 basing,
    2 advancing, 3 topping, 4 declining, from the 200-day SMA slope and the price around it,
    plus Minervini's trend template. Used as the higher-timeframe filter of the reversal setup
    and by the VCP scan."""
    sma_fast: int = Field(default=50, ge=5, le=250)
    sma_mid: int = Field(default=150, ge=10, le=300)
    sma_slow: int = Field(default=200, ge=20, le=400)
    slope_days: int = Field(default=21, ge=5, le=126)           # SMA200 change measured over ~1 month
    flat_slope_pct: float = Field(default=0.5, ge=0, le=10)     # |change| below this % = flat
    trend_days: int = Field(default=84, ge=10, le=250)          # earlier slope window that says where a flat 200 came from
    year_days: int = Field(default=250, ge=100, le=300)         # 52-week high / low
    template_rising_days: int = Field(default=21, ge=0, le=250) # Minervini: SMA200 rising for >= 1 month
    template_above_low_pct: float = Field(default=25, ge=0, le=300)
    template_below_high_pct: float = Field(default=25, ge=0, le=100)
    top_warnings: TopWarningsCfg = TopWarningsCfg()

    @model_validator(mode="after")
    def _order(self):
        if not self.sma_fast < self.sma_mid < self.sma_slow:
            raise ValueError("stage_analysis needs sma_fast < sma_mid < sma_slow")
        return self


class ChartPatternTradesCfg(_Strict):
    """Chart patterns as trades (asked 7 Dec 2026): every new pattern signal is also a journal
    record in each book below — cash (segment ``cash_swing``), stock futures and MCX — with the
    pattern name as the setup. The setups are in ``global.shadow_strategies`` until the history
    study and the live record support them: tracked, never sent to the AI, never alerted."""
    enabled: bool = True
    books: list[Literal["cash", "stock_futures", "mcx"]] = ["cash", "stock_futures", "mcx"]
    cash_directions: list[Literal["long", "short"]] = ["long"]      # delivery: long only
    entry_sessions: int = Field(default=1, ge=1, le=3)             # limit at the signal close, valid this many sessions
    max_hold_trading_days: int = Field(default=30, ge=3, le=120)   # futures/MCX also exit before expiry
    score: float = Field(default=70, ge=0, le=100)                 # patterns are not ranked; one fixed score


class ChartPatternsCfg(_Strict):
    """Trendline, channel and triangle patterns on daily bars, from the chart ideas
    shared on 22 Nov 2026. Information-only alerts like RSI divergence: tracked and
    studied on history before any of them becomes a trade setup."""
    enabled: bool = True
    patterns: list[Literal["trendline_bounce", "trendline_break", "triangle_breakout"]] = [
        "trendline_bounce", "trendline_break", "triangle_breakout"]
    swing_bars: int = Field(default=2, ge=1, le=5)            # 5-bar fractal swings
    max_swings: int = Field(default=6, ge=3, le=12)           # recent swings tried as line anchors
    min_touches: int = Field(default=3, ge=2, le=6)           # swings on the line, the signal bar not counted
    touch_atr: float = Field(default=0.3, ge=0.05, le=2)      # within this many ATR of the line counts as a touch
    break_atr: float = Field(default=0.25, ge=0, le=2)        # a close this far through the line breaks it
    min_span: int = Field(default=20, ge=5, le=250)           # first to last anchor, bars
    max_span: int = Field(default=250, ge=20, le=750)
    flat_tol_pct: float = Field(default=1.5, ge=0.1, le=10)   # triangle: swing highs (lows) within this % form the flat side
    triangle_lookback: int = Field(default=60, ge=20, le=250)
    volume_mult: float = Field(default=1.5, ge=0, le=10)      # breakouts: volume vs the 50-day average (0 = not checked)
    volume_lookback: int = Field(default=50, ge=10, le=200)
    stop_atr: float = Field(default=0.25, ge=0, le=3)
    max_stop_atr: float = Field(default=3.0, ge=0.5, le=10)   # skip if the invalid level is further than this
    target_r: float = Field(default=2.0, ge=1, le=10)
    min_channel_rr: float = Field(default=1.5, ge=0.5, le=10) # channel bounce aims at the other line when that is at least this R
    near_sma: int = Field(default=200, ge=20, le=400)         # recorded: is price near this SMA (the NIFTY 200-DMA idea)
    near_sma_pct: float = Field(default=3.0, ge=0, le=20)
    cooldown_bars: int = Field(default=10, ge=0, le=60)       # same pattern + direction on a symbol at most once in this many bars
    track_bars: int = Field(default=30, ge=5, le=120)
    min_turnover_cr: float = Field(default=50, ge=0)
    include_stocks: bool = True
    include_indices: bool = True
    include_mcx: bool = True
    notify_telegram: bool = True
    max_alerts_per_message: int = Field(default=25, ge=1, le=100)
    trades: ChartPatternTradesCfg = ChartPatternTradesCfg()


class SelectionCfg(_Strict):
    """How non-safety technical checks are applied.

    ``strict``: higher-timeframe agreement, confirmation/context timeframes and a
    setup's required regime reject the candidate; regime permission, volume and
    the RSI turn mark it invalid (shadow-tracked only).
    ``scored`` (two-stage selection): only the Stage A safety filters reject;
    those technical checks subtract the penalty points below from the score and
    the candidate stays valid, so ranking decides the shortlist."""
    mode: Literal["strict", "scored"] = "strict"
    # 30 Nov 2026 experiment: "penalty" turns only the higher-timeframe agreement check into a
    # score penalty (htf_against_penalty) while every other check stays as in ``mode``.
    htf_mode: Literal["hard", "penalty"] = "hard"
    htf_against_penalty: float = Field(default=20, ge=0, le=100)
    confirmation_against_penalty: float = Field(default=10, ge=0, le=100)   # per timeframe
    required_regime_penalty: float = Field(default=15, ge=0, le=100)
    # Regimes where the setup × regime permission matrix is hard in both modes:
    # a setup or direction not listed for the regime is never valid (still
    # shadow-tracked for comparison). E.g. [SIDEWAYS] = range setups only there.
    hard_permission_regimes: list[Regime] = []


class VolSizeCfg(_Strict):
    both_high: float = Field(default=0.5, ge=0, le=1)    # the instrument and its market both HIGH
    one_high: float = Field(default=0.75, ge=0, le=1)    # only one of them HIGH
    extreme: float = Field(default=0.25, ge=0, le=1)     # either EXTREME; 0 = no new trade


class VolatilityCfg(_Strict):
    """Volatility state per instrument and per market, separate from the direction regime
    (asked 9 Dec 2026; ``backend/signals/volatility.py``). Off live until the experiment rule
    sets ``vol_states*`` are compared on the backtests' test halves."""
    enabled: bool = False
    books: list[str] = []              # journal segments it applies to (cash books, futures, mcx, option_spreads)
    rv_days: int = Field(default=20, ge=5)
    rv_base_days: int = Field(default=120, ge=20)
    enter_ratio: float = Field(default=1.5, gt=0)          # 20-day realised vol / its 120-bar average
    enter_bars: int = Field(default=2, ge=1)               # HIGH after this many bars in a row
    exit_ratio: float = Field(default=1.2, gt=0)           # leave HIGH only below this ...
    exit_atr_ratio: float = Field(default=1.1, gt=0)       # ... and ATR expansion below this ...
    exit_bars: int = Field(default=3, ge=1)                # ... for this many bars in a row
    require_atr_confirm: bool = False                      # HIGH also needs ATR expansion or percentile
    atr_period: int = Field(default=14, ge=2)
    atr_avg_bars: int = Field(default=50, ge=5)
    atr_expansion: float = Field(default=1.3, gt=0)
    atr_pct_bars: int = Field(default=252, ge=20)
    atr_pct_high: float = Field(default=85, ge=0, le=100)
    extreme_rv_ratio: float = Field(default=2.0, gt=0)
    extreme_atr_pct: float = Field(default=95, ge=0, le=100)
    extreme_pct_needs_rv: bool = True                      # the ATR percentile alone is ~5% of bars by definition
    shock_tr_atr: float = Field(default=2.0, gt=0)         # a bar's true range >= this x ATR: a shock (note only)
    shock_gap_pct: float = Field(default=2.0, gt=0)        # open vs previous close: a gap (note only)
    size: VolSizeCfg = VolSizeCfg()

    @model_validator(mode="after")
    def _bands(self):
        if self.exit_ratio > self.enter_ratio:
            raise ValueError("volatility.exit_ratio must not exceed enter_ratio")
        return self


class GlobalCfg(_Strict):
    capital: float = Field(gt=0)
    system: SystemCfg
    risk: RiskCfg
    limits: LimitsCfg
    drawdown: DrawdownCfg
    scoring: ScoringCfg
    geometry: GeometryCfg
    regime: RegimeCfg
    permissions: dict[Regime,
                      dict[Literal["pullback", "breakout", "range_reversal", "mean_reversion", "fib_pullback", "choch_flip"], Permission]]
    trailing_shadow: TrailingCfg
    exit_management: ExitCfg = ExitCfg()
    selection: SelectionCfg = SelectionCfg()
    ai_panel: AiPanelCfg = AiPanelCfg()
    my_trades: MyTradesCfg = MyTradesCfg()
    stop_alerts: StopAlertsCfg = StopAlertsCfg()
    live_feed: LiveFeedCfg = LiveFeedCfg()
    option_data: OptionDataCfg = OptionDataCfg()
    divergence: DivergenceCfg = DivergenceCfg()
    chart_patterns: ChartPatternsCfg = ChartPatternsCfg()
    stage_analysis: StageCfg = StageCfg()
    ideas: IdeasCfg = IdeasCfg()
    volatility: VolatilityCfg = VolatilityCfg()
    # Strategies still scanned and journal-tracked but never sent to the AI and never alerted
    # (agreed 23 Nov 2026). Names: a journal segment, "orb" (setup), "momentum" or "option_spreads".
    shadow_strategies: list[Literal["cup_handle", "wolfe", "orb", "momentum", "cash_swing", "stock_futures",
                                    "index_futures", "mcx", "option_spreads", "nifty_options", "trend_pullback",
                                    "cash_reversal", "vcp", "reversal", "nr7", "rsi14_fade",
                                    "rsi2_fade", "trendline_bounce", "trendline_break",
                                    "triangle_breakout", "sector_leaders", "fhm", "sweep_trend",
                                    "sweep_range", "winner_dip", "lowvol_mom"]] = []
    # 14 Dec 2026: a setup in shadow for one book only (journal segment -> setups), e.g. pullback
    # wide and the RSI fades on stock futures while index futures / MCX keep them live.
    shadow_setups_by_book: dict[str, list[str]] = {}
    live_only: LiveOnlyCfg = LiveOnlyCfg()

    def is_shadow(self, segment: str, setup: str | None = None, on: str | None = None,
                  rules_only: bool = False) -> bool:
        """``on`` = the record's signal day, when judging an old record (None = now). ``rules_only``: ignore
        ``live_only`` (which only decides what is reviewed and alerted), as replays of the trading rules do."""
        if not rules_only and self.live_only.active(on):
            return not self.live_only.allows(segment, setup, on)
        names = set(self.shadow_strategies)
        if segment in names or (setup is not None and setup in names):
            return True
        return setup is not None and setup in self.shadow_setups_by_book.get(segment, [])


class InstrumentCfg(BaseModel):
    model_config = ConfigDict(extra="allow")   # instrument-specific extras (e.g. value_per_point)
    enabled: bool
    primary_tf: str | None = None
    confirmation_tfs: list[str] = []
    context_tfs: list[str] = []
    context_must_not_oppose: list[str] = []
    htf_score_tf: str | None = None
    directions: list[Literal["long", "short", "long_options"]] = []
    shortlist_per_scan: int = 0
    hold_trading_days: int = 0     # time stop (when time_stop) and the window checked for events
    min_primary_bars: int = 60
    # time_stop: false = no time exit (agreed 23 Nov 2026): the trade ends at the target, the stop
    # or the managed (breakeven -> trailing) stop. Safety exit: futures on the last session before
    # expiry; cash (no expiry) after max_hold_trading_days. Backtests on spot data (futures proxies)
    # also follow a trade for at most max_hold_trading_days.
    time_stop: bool = True
    max_hold_trading_days: int = Field(default=20, ge=1, le=250)
    exit_management: ExitCfg | None = None     # overrides global.exit_management for this instrument

    @model_validator(mode="after")
    def _tfs(self):
        for tf in [self.primary_tf, self.htf_score_tf, *self.confirmation_tfs, *self.context_tfs]:
            if tf is not None and tf not in TIMEFRAMES:
                raise ValueError(f"unknown timeframe {tf!r}")
        return self

    @property
    def scored_htf(self) -> str | None:
        """Timeframe whose trend is scored and must agree for pullback/breakout."""
        return self.htf_score_tf or (self.confirmation_tfs[-1] if self.confirmation_tfs else None)


class StrategyCfg(BaseModel):
    model_config = ConfigDict(extra="allow")
    ema_fast: int = Field(ge=2)
    ema_slow: int = Field(ge=3)
    rsi_period: int = Field(ge=2)
    volume_multiplier: float = Field(ge=0)
    atr_period: int = Field(ge=2)
    min_rr: float = Field(ge=1)
    lookback: int = Field(ge=5)

    @model_validator(mode="after")
    def _emas(self):
        if self.ema_fast >= self.ema_slow:
            raise ValueError("ema_fast must be shorter than ema_slow")
        return self


class DecisionConfig(_Strict):
    version: int
    global_: GlobalCfg = Field(alias="global")
    instruments: dict[str, InstrumentCfg]
    strategies: dict[Literal["pullback", "breakout", "range_reversal", "mean_reversion", "fib_pullback", "choch_flip", "orb", "mcx_trend", "nr7",
                             "pullback_wide", "breakout_10"], StrategyCfg]
    rule_version: str = ""

    def instrument(self, name: str) -> InstrumentCfg:
        if name not in self.instruments:
            raise KeyError(f"instrument {name!r} not configured")
        return self.instruments[name]

    def exit_rule(self, name: str | None) -> dict:
        """The real exit for an instrument / journal segment: its own ``exit_management``
        or ``global.exit_management``."""
        inst = self.instruments.get(name) if name else None
        return (inst.exit_management if inst and inst.exit_management else self.global_.exit_management).model_dump()

    def strategy(self, name: str) -> StrategyCfg:
        return self.strategies[name]

    def strategy_value(self, name: str, key: str, default=None):
        return getattr(self.strategies[name], key, None) if hasattr(self.strategies[name], key) \
            else (self.strategies[name].model_extra or {}).get(key, default)


_lock = threading.Lock()
_override: ContextVar[Path | None] = ContextVar("decision_config_override", default=None)
EXPERIMENTS_DIR = DEFAULT_PATH.parent / "experiments"


@contextmanager
def use_config(path: str | Path):
    """Evaluate with another rule set inside this block (backtests). Live scans are unaffected."""
    token = _override.set(Path(path))
    try:
        get_config()  # validate up front
        yield
    finally:
        _override.reset(token)


def available_rule_sets() -> dict[str, Path]:
    """'current' plus every config/experiments/*.yaml."""
    sets = {"current": config_path()}
    if EXPERIMENTS_DIR.exists():
        for p in sorted(EXPERIMENTS_DIR.glob("*.yaml")):
            sets[p.stem] = p
    return sets


EXPERIMENT_INDEX = DEFAULT_PATH.parent / "experiment_index.yaml"


def experiment_index() -> dict:
    """Which rule sets the Rule Backtest page offers (config/experiment_index.yaml, 11 Dec 2026):
    {"testing": {name: {segments, note}}, "archived": [names]}. Every rule set stays runnable."""
    if not EXPERIMENT_INDEX.exists():
        return {"testing": {}, "archived": []}
    data = yaml.safe_load(EXPERIMENT_INDEX.read_text()) or {}
    return {"testing": data.get("testing") or {}, "archived": list(data.get("archived") or [])}


def config_path() -> Path:
    return Path(os.getenv("TRADINGAGENTS_DECISION_CONFIG") or DEFAULT_PATH)


@lru_cache(maxsize=8)
def _load(path: str, mtime: float, tuned_stamp: float | None = None) -> DecisionConfig:
    """``tuned_stamp``: set for the live file when config/tuned.yaml exists — the changes approved from
    Auto-Tune are applied on top and become part of the rule version."""
    raw = Path(path).read_bytes()
    data = yaml.safe_load(raw)
    if tuned_stamp is not None:
        from backend import tuned
        entries = tuned.entries("decision_engine")
        if entries:
            for e in entries:
                data = tuned.apply(data, e["set"])
            raw += json.dumps(entries, sort_keys=True).encode()
    cfg = DecisionConfig.model_validate(data)
    cfg.rule_version = f"v{cfg.version}-{hashlib.sha256(raw).hexdigest()[:8]}"
    return cfg


def lot_risk_cap(segment: str, symbol: str | None) -> float | None:
    """₹ cap on what one lot of ``symbol`` may risk (``instruments.<segment>.max_lot_risk_rupees``),
    e.g. SILVERM ₹15,000 (agreed 26 Nov 2026). None when the symbol has no cap."""
    if not symbol:
        return None
    inst = get_config().instruments.get(segment)
    caps = (inst.model_extra or {}).get("max_lot_risk_rupees") if inst else None
    cap = (caps or {}).get(symbol)
    return float(cap) if cap is not None else None


def lots_within_risk(segment: str, lot_risk: float, symbol: str | None = None) -> tuple[int, str | None]:
    """(lots, note) for a futures trade whose one lot risks ``lot_risk`` ₹.

    With ``symbol``, a per-symbol ₹ cap (``lot_risk_cap``) is checked first: a lot risking more
    is not traded at all (0 lots, the note gives the reason).

    Lots = ``global.risk.risk_per_trade_pct`` of capital ÷ lot risk. When that is under one lot,
    an instrument with ``one_lot_max_risk_pct`` (MCX, agreed 25 Nov 2026: 3.5%) still takes 1 lot
    if that lot risks no more than it — so wide gold / silver stops can be traded without sizing
    every MCX trade up. The note says how much the single lot risks."""
    cfg = get_config()
    g = cfg.global_
    if lot_risk <= 0:
        return 0, None
    sym_cap = lot_risk_cap(segment, symbol)
    if sym_cap is not None and lot_risk > sym_cap + 1e-9:
        return 0, f"stop risk ₹{lot_risk:,.0f} per lot > ₹{sym_cap:,.0f} cap for {symbol}"
    lots = int(g.capital * g.risk.risk_per_trade_pct / 100 // lot_risk)
    if lots >= 1:
        return lots, None
    inst = cfg.instruments.get(segment)
    cap = (inst.model_extra or {}).get("one_lot_max_risk_pct") if inst else None
    pct = 100 * lot_risk / g.capital
    if cap is not None and pct <= float(cap) + 1e-9:
        return 1, f"1 lot risks ₹{lot_risk:,.0f} ({pct:.1f}% of capital, above {g.risk.risk_per_trade_pct:g}%, within the {segment} {float(cap):g}% limit)"
    return 0, None


def exit_rule_for(segment: str | None) -> dict:
    """The real exit for a journal segment / instrument: its own ``instruments.<x>.exit_management``
    or ``global.exit_management``. One implementation: ``DecisionConfig.exit_rule``. A book added
    after an experiment rule set was written (reversal, VCP) keeps its live exit there."""
    cfg = get_config()
    if segment and segment not in cfg.instruments and segment in LIVE_ONLY_BOOKS:
        inst = instrument_or_live(segment)
        if inst.exit_management:
            return inst.exit_management.model_dump()
    return cfg.exit_rule(segment)


def without_early_exit(rule: dict | None) -> dict | None:
    """``rule`` without the early exit (18 Dec 2026). The early exit counts 1H bars; trades followed on other
    bars (ORB's 10-minute bars) in the same book keep the rest of the rule."""
    return {k: v for k, v in rule.items() if not k.startswith("early_exit_")} if rule else rule


LIVE_ONLY_BOOKS = ("cash_reversal", "vcp", "high52", "winner_dip", "lowvol_mom", "sector_leaders", "triangle")


def get_config() -> DecisionConfig:
    """The current configuration (re-read automatically when the file changes)."""
    path = _override.get() or config_path()
    with _lock:
        return _load(str(path), path.stat().st_mtime, _tuned_stamp(path))


def _tuned_stamp(path: Path) -> float | None:
    """Approved Auto-Tune changes apply to the live file only, never to an experiment or test rule set."""
    if Path(path) != DEFAULT_PATH:
        return None
    from backend import tuned
    return tuned.stamp()


def instrument_or_live(name: str) -> InstrumentCfg:
    """``instruments.<name>`` of the current rule set, or of the live config when an older
    experiment rule set has no such block (books added after it was written, e.g. VCP)."""
    cfg = get_config()
    if name in cfg.instruments:
        return cfg.instruments[name]
    path = config_path()
    with _lock:
        return _load(str(path), path.stat().st_mtime, _tuned_stamp(path)).instrument(name)
