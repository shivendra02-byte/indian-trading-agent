"""Point-in-time backtester for the rule engine.

Replays a rule set (``current`` or a file in config/experiments/) over stored
history, using only data available at each signal time, and runs every
candidate through the same outcome simulator as the live journal.

Segments:
* ``cash_swing`` — daily signals at the close, long only; entry window on the
  next session's hourly bars, then daily bars; scored HTF and confirmations as configured.
* ``stock_futures_proxy`` — hourly signals on the **spot** stock (expired futures
  contracts can't be downloaded from Kite), long and short, confirmations and
  daily context as configured.

Higher-timeframe bars (2H, 4H, weekly) are rebuilt as they were at the signal
time: completed bars plus the current partial bar, never later data.
"""

from __future__ import annotations

import bisect
import json
import re
import threading
from collections import Counter
from contextvars import ContextVar
from datetime import date, datetime, time, timedelta
from typing import Callable

from backend.db import get_db
from backend.decision.config import available_rule_sets, exit_rule_for, get_config, instrument_or_live, use_config
from backend.journal.learning import stats
from backend.journal.simulate import simulate
from backend.marketdata.candles import get_candles, resample_hours, resample_weekly
from backend.marketdata.instruments import fno_universe, spot_instrument
from backend.signals import events
from backend.signals.cash_swing import avg_turnover
from backend.signals.regime import current_regime, label_series, regime_at
from backend.signals.setups import (_relative_strength_points, apply_blocked_setups, drop_duplicate_levels, evaluate,
                                    htf_trend)
from tradingagents.utils.market_calendar import NSE, is_trading_day

# 7 Dec 2026: live setups first, then shadow (the order of the page's segment menu).
# 14 Dec 2026 ("remove from rule backtest all the retired strategy"): retired books are off the menu and
# the API; their runners stay so old runs still open and the code can be revived.
SEGMENTS = ("stock_futures_proxy", "index_futures_proxy",
            "sweep_proxy",         # liquidity sweep back on the menu, 28 Dec 2026: the book is live
            "daily_sweep",         # the daily sweep a stock makes alone, 2016-2025, 1 Jan 2027 (backtest only)
            "dip_buying",          # sharp dips bought, sharp rallies sold, Oct 2022 - Dec 2026, 2 Jan 2027 (backtest only)
            "credit_spreads",      # bull put / bear call on stock and index options, Jun 2024 - Dec 2026, 3 Jan 2027 (backtest only)
            "sweep_older",         # the same rules on older prices, 31 Dec 2026 (backtest only)
            "sweep_2016",          # one last try on 2016-2021, 31 Dec 2026 (backtest only)
            "sweep_score",         # which score parts pick better sweeps, 1 Jan 2027 (backtest only)
            "sweep_bos",           # the sweep entered after the break of structure, 1 Jan 2027 (backtest only)
            "index_breakout",      # the 1H index breakout with a closer stop, 2016-2025, 1 Jan 2027 (backtest only)
            "nifty_options_proxy")   # NIFTY option buying back as shadow, 21 Dec 2026
# 22 Dec 2026: cash swing, low-vol momentum, first-half-hour momentum and the stock-futures RSI fade retired
RETIRED_SEGMENTS = ("orb_proxy", "high52", "cup_handle", "wolfe", "cash_reversal", "vcp", "nr7_proxy",
                    "cash_swing", "lowvol_mom", "fhm_proxy", "rsi_fade_proxy",
                    # 24 Dec 2026 ("remove all not required options"): the finished one-off tests
                    "trend_day_proxy", "orb15_proxy", "volume_reclaim", "turning_points", "bottoms_round2",
                    "triangles",   # 28 Dec 2026: none of 19 changes held up in both periods
                    "winner_dip",  # 29 Dec 2026: every version lost after 2022
                    "sector_leaders")  # 29 Dec 2026: switched off
_COMMON = [
    "Portfolio limits are not applied: every candidate is counted on its own.",
    "Only RBI and Budget dates are checked for market-wide events.",
]
_SURVIVORSHIP = "Universe is today's F&O list: stocks removed from F&O in the past are missing (survivorship bias)."
_SURVIVORSHIP_CASH = ("Universe is today's F&O list plus today's NIFTY 500: stocks that left either list in the past "
                      "are missing, so results look better than they really were (survivorship bias).")
CASH_BACKTESTS = ("cash_swing", "cup_handle", "wolfe", "cash_reversal", "vcp", "high52", "winner_dip", "lowvol_mom", "sector_leaders",
                  "volume_reclaim", "triangles")


def _daily_atr_of(daily: list[dict] | None) -> float | None:
    """Daily ATR(14) of the last completed daily bar (``min_stop_daily_atr`` experiments)."""
    if not daily or len(daily) < 15:
        return None
    from backend.signals.indicators import atr
    return atr(daily, 14)[-1]


def _floor(stock: dict, default: float) -> float:
    """₹ turnover floor: the strategy's own for F&O stocks, the NIFTY 500 floor for the others."""
    from backend.marketdata.cash_universe import min_turnover_for
    return min_turnover_for(stock, default)
LIMITATIONS = {
    "cash_swing": [
        _SURVIVORSHIP_CASH,
        "No historical company results dates, so the results filter is not applied.",
        "Before hourly history starts (about 12 months back) the entry uses the daily bar and the 4H "
        "confirmation is not tested (shown as 'daily only').",
        *_COMMON],
    "cup_handle": [
        _SURVIVORSHIP_CASH,
        "No historical company results dates, so the results filter is not applied.",
        "Before hourly history starts the entry uses the daily bar (shown as 'daily only').",
        *_COMMON],
    "wolfe": [
        _SURVIVORSHIP_CASH,
        "No historical company results dates, so the results filter is not applied.",
        "Before hourly history starts the entry uses the daily bar (shown as 'daily only').",
        "Exit: this book's own exit_management (breakeven, then ATR trail), not the global one.",
        *_COMMON],
    "cash_reversal": [
        _SURVIVORSHIP_CASH,
        "No historical company results dates, so the results filter is not applied.",
        "Before hourly history starts the entry uses the daily bar (shown as 'daily only').",
        "Daily stage from the stock's own stored daily bars, point in time.",
        *_COMMON],
    "vcp": [
        _SURVIVORSHIP_CASH,
        "No historical company results dates, so the results filter is not applied.",
        "Before hourly history starts the entry uses the daily bar (shown as 'daily only').",
        *_COMMON],
    "stock_futures_proxy": [
        _SURVIVORSHIP,
        "Futures are approximated by the spot stock, because expired contracts cannot be downloaded.",
        "No historical F&O ban list, bid-ask spreads, open interest or company results dates, so those "
        "filters are not applied.",
        *_COMMON],
    "winner_dip": [
        _SURVIVORSHIP_CASH,
        "No historical company results dates, so the results filter is not applied.",
        "Before hourly history starts the entry uses the daily bar (shown as 'daily only').",
        *_COMMON],
    "sector_leaders": [
        _SURVIVORSHIP_CASH,
        "Sector and Midcap/Smallcap 100 membership are today's lists (industry from today's NIFTY 500 file), "
        "so a stock is judged against the sector it is in now.",
        "No historical company results dates, so the results filter is not applied.",
        "Before hourly history starts the entry uses the daily bar (shown as 'daily only').",
        *_COMMON],
    "lowvol_mom": [
        _SURVIVORSHIP_CASH,
        "A monthly portfolio: picks on the last trading day of each month, held to the day after the next "
        "rebalance and kept while picked again (one trade per holding, R on its first stop).",
        "The book's own 10-stock limit is applied; other books' positions are not.",
        "Before hourly history starts the entry uses the daily bar (shown as 'daily only').",
        "Only RBI and Budget dates are checked for market-wide events (they don't block this book)."],
    "high52": [
        _SURVIVORSHIP_CASH,
        "No historical company results dates, so the results filter is not applied.",
        "Before hourly history starts the entry uses the daily bar (shown as 'daily only').",
        *_COMMON],
    "fhm_proxy": [
        "NIFTY / BANKNIFTY futures are approximated by the index (10-minute bars; entry at the 15:05 index close, "
        "out at the 15:30 close). 10-minute history covers about 24 months.",
        "MCX minis use the stored 1-hour bars stitched across rolls and the continuous daily series; the opening "
        "window is the first hourly bar (09:00–10:00), entry at the hourly close before the session's last bar.",
        "No bid-ask spreads, US event windows for MCX are not replayed, R is before costs.",
        *_COMMON],
    "trend_day_proxy": [
        "Backtest only: nothing live trades this. Settings: trend_day in config/research.yaml (the rule set chosen "
        "here only changes NIFTY's regime label).",
        "R is after costs (cost_bps in config/research.yaml: 2 bps a side for the index, 4 for stocks).",
        "The trades of one day are one bet on the same move: read the day table, not the trade count.",
        _SURVIVORSHIP,
        "Futures are approximated by the index / spot stock on 10-minute bars (about 24 months), because expired "
        "contracts cannot be downloaded; no bid-ask spreads, F&O ban list, lot sizing or results dates.",
        "Entry at the next 10-minute bar's open; a fast market can fill worse than that.",
        "RBI and Budget days are skipped. Portfolio limits are not applied."],
    "orb15_proxy": [
        "Backtest only: nothing live trades this. Settings: orb15 in config/research.yaml (the rule set chosen here "
        "only changes NIFTY's regime label).",
        "The headline counts the first-breakout version; the retest version trades the same breakouts, so it is "
        "shown under shadow setups and in the opening-range table, never added to it.",
        "R is after costs (cost_bps in config/research.yaml: 2 bps a side for the index, 4 for stocks).",
        "Many stocks break out together on one market move: read days, not trades.",
        _SURVIVORSHIP,
        "15-minute history is downloaded for today's most liquid stocks, so ones that were liquid only in the past "
        "are missing.",
        "Futures are approximated by the index / spot stock, because expired contracts cannot be downloaded; no "
        "bid-ask spreads, F&O ban list, lot sizing or results dates.",
        "RBI and Budget days are skipped. Portfolio limits are not applied: live could take only a few of these a day."],
    "daily_sweep": [
        "Backtest only: nothing live reads this. Rules, dates and pass bar: daily_sweep in config/research.yaml.",
        "Today's F&O stocks only, so stocks that fell out of the list are missing.",
        "News and results days are only guessed from a large gap or very heavy volume.",
        "Sector = the average of the other F&O stocks of the same industry, by today's industry list.",
        "Sells use the share price for its future. Buys cost 12 bps a side (shares), sells 4 plus a monthly roll (futures).",
        "No limit on open trades. R is after costs in every table of this run."],
    "dip_buying": [
        "Backtest only: nothing live reads this. Rules, dates and pass bar: dip_buying in config/research.yaml.",
        "1R = 1% of the price at entry, because the rules have no stop. One bad trade can lose 20% or more.",
        "Today's F&O stocks only, so stocks that fell out of the list are missing: this flatters buys.",
        "Sells use the share price for its future. Buys cost 12 bps a side (shares), sells 4 plus a monthly roll (futures).",
        "The headline is the two accounts of at most ten trades. Results days and news are not checked.",
        "R is after costs in every table of this run."],
    "credit_spreads": [
        "Backtest only: nothing live reads this. Rules, dates and pass bar: credit_spreads in config/research.yaml.",
        "Entries and exits are at the day's closing option prices. Real fills in thin stock options can be worse than the 4% slippage taken off each leg, each way.",
        "Checked once a day, at the close: a loss during the day doesn't close a trade.",
        "Today's F&O stocks only: stocks that left the list are missing, which flatters bull puts.",
        "Results days and the F&O ban list are not checked. Trades across a split, bonus or demerger are dropped.",
        "1R = the most the spread can lose. R is after costs in every table of this run."],
    "turning_points": [
        "Backtest only: nothing live trades this. Settings: turning_points in config/research.yaml (the rule set "
        "chosen here only changes NIFTY's regime label).",
        "The headline counts only the daily bottoms from plain RSI divergence; read the tops-and-bottoms table for the rest.",
        "A swing is known two bars after it, so every signal comes at least two bars after the real top or bottom.",
        "R is after costs (stock futures, 4 bps a side, plus one roll when a trade runs into the next month).",
        _SURVIVORSHIP + " This flatters buying falling stocks most.",
        "Futures are approximated by the spot stock; no bid-ask spreads, F&O ban list, lot sizing or results dates.",
        "The daily divergence rule was first found on this same history (Nov 2026), so its result here is a stricter "
        "re-measurement, not unseen data. Twelve versions are compared: one can look good by luck.",
        "1H history covers about 12 months and has its own split date (2026-06-01)."],
    "bottoms_round2": [
        "Backtest only: nothing live trades this. Settings: bottoms_round2 in config/research.yaml (the rule set "
        "chosen here only changes NIFTY's regime label).",
        "The headline counts only the current rules; read the round 2 table for the rest.",
        "Fixed dates: 2016-2019 and 2020-2023 decide, 2024 onwards only has to be profitable (round 1 already used it).",
        "R is after costs (stock futures, 4 bps a side, plus one roll when a trade runs into the next month; a trade "
        "held for 40 days can need a second roll, which is not counted).",
        "Universe is today's F&O list over ten years: stocks that failed or left are missing, and that flatters buying "
        "falling stocks more the further back it goes. Compare with ordinary days, which have the same flaw.",
        "Many of these stocks had no futures in 2016: the test uses share prices, with a turnover floor of Rs 50 crore a day.",
        "No bid-ask spreads, F&O ban list, lot sizing or results dates."],
    "triangles": [
        "Same signals, levels and exit as the evening scan (instruments.triangle); on trial, nothing here is live.",
        "The headline counts the breakout entry, both sides together; the return-to-the-line entry and the ordinary "
        "breakouts (no triangle) are shown under shadow setups and in the triangle table.",
        "R is after costs: 12 bps a side for shares, 4 bps a side for futures shorts.",
        _SURVIVORSHIP_CASH,
        "Shorts use the share's price in place of its future, and only in today's F&O stocks: no lot sizes, ban list, "
        "roll cost or contract expiry.",
        "Daily bars only: a day that touches both the stop and the target counts as a stop.",
        "No results dates, bid-ask spreads or limit on how many trades are open at once; live gives at most 3 trades "
        "a side an evening.",
        "Daily history is about 3 years on a fresh download: a stock without enough bars before the start date is "
        "tested from a later date (the funnel counts them)."],
    "volume_reclaim": [
        "Backtest only: nothing live trades this. Settings: volume_reclaim in config/research.yaml (the rule set "
        "chosen here only changes NIFTY's regime label).",
        "The headline counts the high-volume version; the control (the same rules on red candles with normal volume) "
        "is shown under shadow setups and in the reclaim table, never added to it.",
        "R is after costs (cost_bps.cash in config/research.yaml: 12 bps a side).",
        _SURVIVORSHIP_CASH,
        "Daily bars only: entry at the next session's open, and a day that touches both the stop and the target "
        "counts as a stop.",
        "Daily history is about 3 years on a fresh download: a stock without enough bars before the start date is "
        "tested from a later date (the funnel counts them).",
        "No company results dates, surveillance lists or RBI / Budget filter. Portfolio limits are not applied: live "
        "could take only a few of these at a time."],
    "orb_proxy": [
        "Stocks in play (7 Dec 2026): each day the top in_play_size of the candidate_pool most liquid F&O stocks "
        "(today's turnover ranking: survivorship bias) by relative opening volume.",
        "Stock futures are approximated by the spot stock (10-minute bars), because expired contracts cannot "
        "be downloaded; no open interest, F&O ban list, bid-ask spreads or results dates.",
        "10-minute history covers about 24 months.",
        *_COMMON],
    "nr7_proxy": [
        _SURVIVORSHIP,
        "Stock futures are approximated by the spot stock (daily NR7, 1H trigger and exit on spot bars), because "
        "expired contracts cannot be downloaded; no F&O ban list, bid-ask spreads, lot sizing or results dates.",
        "The shortlist is the day's top-ranked NR7 stocks among those found; hourly history covers about 12 months, "
        "so NR7 days before it are skipped.",
        "R is before costs.",
        *_COMMON],
    "rsi_fade_proxy": [
        _SURVIVORSHIP,
        "Stock futures are approximated by the spot stock (daily RSI, 1H trigger and exit on spot bars), because "
        "expired contracts cannot be downloaded; no F&O ban list, bid-ask spreads, lot sizing or results dates.",
        "Hourly history covers about 12 months, so earlier extremes are skipped. MCX is replayed separately "
        "(MCX replay), on its stored 1H bars.",
        "Each variant (RSI 14 / RSI 2) is its own book: one open trade per stock per variant.",
        *_COMMON],
    "sweep_proxy": [
        _SURVIVORSHIP,
        "Stock futures are approximated by the spot stock (sweep, reclaim and exit on spot 1H bars), because "
        "expired contracts cannot be downloaded; no F&O ban list, bid-ask spreads, lot sizing or results dates.",
        "Hourly history covers about 12 months. MCX is replayed separately (MCX replay, shadow setups).",
        "Each setup (trend sweep / range sweep) is its own book: one open trade per stock per setup.",
        "R is before costs except in the tables marked 'after costs'.",
        *_COMMON],
    "sweep_2016": [
        _SURVIVORSHIP,
        "Backtest only: nothing live reads this. Dates, versions and pass bar: sweep_2016 in config/research.yaml.",
        "Stock futures are approximated by the spot stock, because expired contracts cannot be downloaded; no F&O ban "
        "list, bid-ask spreads, lot sizing or results dates.",
        "Each version is its own book: one open trade per stock. The limit of 3 alerts a day is not applied.",
        "If one 1H bar touches both the stop and the target, the stop is assumed.",
        "R is after costs in every table of this run, at today's cost rates.",
        *_COMMON],
    "index_breakout": [
        "Backtest only: nothing live reads this. Dates, versions and pass bar: index_breakout in config/research.yaml.",
        "The index stands in for its future, because expired contracts cannot be downloaded; no bid-ask spreads.",
        "The index has no volume: the live volume check is not tested, so live takes fewer trades.",
        "RBI and Budget days are traded, as live. A trade is followed for at most 20 sessions; live closes before the contract expires.",
        "The one-lot check uses today's lot sizes and prices: an estimate.",
        "Each version is its own book: one open trade per index.",
        "If one 1H bar touches both the stop and the target, the stop is assumed.",
        "R is after costs in every table of this run, at 3.5 bps a side (charges and about a tick of slippage)."],
    "sweep_bos": [
        _SURVIVORSHIP,
        "Backtest only: nothing live reads this. Dates and pass bar: sweep_bos in config/research.yaml.",
        "Stock futures are approximated by the spot stock, because expired contracts cannot be downloaded; no F&O ban "
        "list, bid-ask spreads or results dates.",
        "The one-lot check uses today's lot sizes and prices, because the old ones are not stored: an estimate.",
        "Each version is its own book: one open trade per stock. The limit of 3 alerts a day is not applied.",
        "If one 1H bar touches both the stop and the target, the stop is assumed.",
        "R is after costs in every table of this run, at today's cost rates.",
        *_COMMON],
    "sweep_score": [
        _SURVIVORSHIP,
        "Backtest only: nothing live reads this. Dates and pass bar: sweep_score in config/research.yaml.",
        "Stock futures are approximated by the spot stock, because expired contracts cannot be downloaded; no F&O ban "
        "list, bid-ask spreads, lot sizing or results dates.",
        "One open trade per stock. Every sweep that passes today's rules is taken whatever its score; the limit of 3 alerts "
        "a day is not applied.",
        "If one 1H bar touches both the stop and the target, the stop is assumed.",
        "R is after costs in every table of this run, at today's cost rates.",
        *_COMMON],
    "sweep_older": [
        _SURVIVORSHIP,
        "Backtest only: nothing live reads this. Dates, versions and pass bar: sweep_older in config/research.yaml.",
        "Stock futures are approximated by the spot stock, because expired contracts cannot be downloaded; no F&O ban "
        "list, bid-ask spreads, lot sizing or results dates.",
        "Each version is its own book: one open trade per stock. The limit of 3 alerts a day is not applied.",
        "If one 1H bar touches both the stop and the target, the stop is assumed.",
        "R is after costs in every table of this run.",
        *_COMMON],
    "nifty_options_proxy": [
        "Results are in R on the NIFTY index (5-minute bars): the option's premium can't be replayed, because "
        "expired options' intraday history can't be downloaded. Premium decay, IV changes and the bid-ask "
        "spread are not modelled, so option buying will do worse than these R figures.",
        "v2 pullback books (opt_pb_*): judge them on the 'Option buying v2' table — premium R after costs on "
        "the recorded option (from 4 Dec 2026 only). Books C and D need the NIFTY futures' 5-minute volume, "
        "stored from 21 Dec 2026 (plus the current contract's recent bars). Their index R uses the old "
        "index exit model, not the v2 exits.",
        "The index has no volume: the 'VWAP' is a time-weighted session average.",
        "Weekly expiry day taken as Thursday before 1 Sep 2025 and Tuesday from then on.",
        "5-minute history covers about 24 months.",
        *_COMMON],
    "index_futures_proxy": [
        "NIFTY and BANKNIFTY futures are approximated by the index, because expired contracts cannot be "
        "downloaded.",
        "The index has no volume and futures open interest history isn't available: volume and OI are not "
        "tested and are left out of the score.",
        "No bid-ask spreads, so the liquidity filter is not applied.",
        *_COMMON],
}
_run_lock = threading.Lock()


# --- storage ---------------------------------------------------------------------------

def ensure_tables() -> None:
    with get_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS rule_backtests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT DEFAULT (datetime('now', 'localtime')),
                segment TEXT NOT NULL,
                rule_set TEXT NOT NULL,
                rule_version TEXT,
                start_date TEXT NOT NULL,
                end_date TEXT NOT NULL,
                status TEXT NOT NULL,
                progress TEXT,
                summary TEXT,
                trades TEXT,
                options TEXT
            )""")
        cols = {r[1] for r in conn.execute("PRAGMA table_info(rule_backtests)")}
        if "options" not in cols:
            conn.execute("ALTER TABLE rule_backtests ADD COLUMN options TEXT")


def _update(run_id: int, **fields) -> None:
    sets = ", ".join(f"{k} = ?" for k in fields)
    values = [json.dumps(v) if k in ("summary", "trades", "options") else v for k, v in fields.items()]
    with get_db() as conn:
        conn.execute(f"UPDATE rule_backtests SET {sets} WHERE id = ?", (*values, run_id))


def get_run(run_id: int, with_trades: bool = False) -> dict | None:
    ensure_tables()
    with get_db() as conn:
        row = conn.execute("SELECT * FROM rule_backtests WHERE id = ?", (run_id,)).fetchone()
    if not row:
        return None
    out = dict(row)
    out["summary"] = json.loads(out["summary"]) if out["summary"] else None
    out["options"] = json.loads(out["options"]) if out.get("options") else {}
    out["trades"] = json.loads(out["trades"]) if (with_trades and out["trades"]) else None
    if not with_trades:
        out.pop("trades")
    return out


def list_runs(limit: int = 30, date_from: str | None = None, date_to: str | None = None) -> list[dict]:
    """Newest first. ``date_from`` / ``date_to`` (YYYY-MM-DD, inclusive): the day the run was made
    (the period filter on /rule-backtests, 2 Dec 2026)."""
    ensure_tables()
    where, params = [], []
    if date_from:
        where.append("substr(created_at, 1, 10) >= ?")
        params.append(date_from)
    if date_to:
        where.append("substr(created_at, 1, 10) <= ?")
        params.append(date_to)
    with get_db() as conn:
        rows = conn.execute(f"""SELECT id, created_at, segment, rule_set, rule_version, start_date, end_date,
                                      status, progress, summary, options FROM rule_backtests
                               {"WHERE " + " AND ".join(where) if where else ""}
                               ORDER BY id DESC LIMIT ?""",
                            (*params, limit)).fetchall()
    out = []
    for r in rows:
        item = dict(r)
        summary = json.loads(item.pop("summary") or "null") or {}
        item["headline"] = (summary.get("groups") or {}).get("shortlisted")
        item["trades"] = summary.get("trades")
        own = summary.get(r["segment"])
        item["verdicts"] = own.get("verdicts") if isinstance(own, dict) else None     # the fixed tests' pass marks
        item["options"] = json.loads(item["options"]) if item.get("options") else {}
        out.append(item)
    return out


def delete_run(run_id: int) -> str:
    """'deleted', 'running' (refused: still in progress) or 'not_found'."""
    ensure_tables()
    with get_db() as conn:
        row = conn.execute("SELECT status FROM rule_backtests WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            return "not_found"
        if row["status"] == "running":
            return "running"
        conn.execute("DELETE FROM rule_backtests WHERE id = ?", (run_id,))
    return "deleted"


def delete_finished_runs() -> int:
    """Delete every run that is not still running. Returns how many were deleted."""
    ensure_tables()
    with get_db() as conn:
        return conn.execute("DELETE FROM rule_backtests WHERE status != 'running'").rowcount


def recover_interrupted() -> None:
    """A restart kills the worker thread; mark its run so the UI doesn't spin forever."""
    ensure_tables()
    with get_db() as conn:
        conn.execute("UPDATE rule_backtests SET status = 'error', progress = 'interrupted by restart' "
                     "WHERE status = 'running'")


# --- point-in-time higher-timeframe views ------------------------------------------------

class IncrementalBars:
    """Higher-timeframe bars as they looked when source bar ``i`` had just closed.

    ``upto(i)`` = completed higher-timeframe bars before the one containing
    source bar ``i`` + that bar rebuilt from source bars up to ``i`` only."""

    def __init__(self, source: list[dict], resample: Callable[[list[dict]], list[dict]],
                 key: Callable[[dict], str]):
        self.source = source
        self.resample = resample
        self.full = resample(source)
        self.position = {b["ts"]: n for n, b in enumerate(self.full)}
        self.keys = [key(b) for b in source]
        self.first: dict[str, int] = {}
        for i, k in enumerate(self.keys):
            self.first.setdefault(k, i)

    def upto(self, i: int, limit: int = 300) -> list[dict]:
        if i < 0:
            return []
        k = self.keys[i]
        n = self.position.get(k)
        if n is None:
            return []
        partial = self.resample(self.source[self.first[k]:i + 1])
        return (self.full[max(0, n - limit + 1):n] + partial[-1:])[-limit:]


def _week_key(b: dict) -> str:
    d = date.fromisoformat(b["ts"][:10])
    return f"{(d - timedelta(days=d.weekday())).isoformat()}T00:00:00"


def _hours_key(hours: int) -> Callable[[dict], str]:
    def key(b: dict) -> str:
        ts = datetime.fromisoformat(b["ts"])
        anchor = ts.replace(hour=9, minute=15, second=0)
        n = int((ts - anchor).total_seconds() // (hours * 3600))
        return (anchor + timedelta(hours=hours * n)).isoformat(timespec="seconds")
    return key


def weekly_view(daily: list[dict]) -> IncrementalBars:
    return IncrementalBars(daily, resample_weekly, _week_key)


def hours_view(hourly: list[dict], hours: int) -> IncrementalBars:
    return IncrementalBars(hourly, lambda rows: resample_hours(rows, NSE, hours), _hours_key(hours))


# --- calendar helpers --------------------------------------------------------------------

def _trading_days(start: date, end: date) -> list[date]:
    out, d = [], start
    while d <= end:
        if is_trading_day(d):
            out.append(d)
        d += timedelta(days=1)
    return out


def _next_days(after: date, n: int) -> list[date]:
    out, d = [], after
    while len(out) < n:
        d += timedelta(days=1)
        if is_trading_day(d):
            out.append(d)
    return out


def mark_eod(bars: list[dict]) -> list[dict]:
    """Flag the last hourly bar of each session (the simulator's time stop needs it)."""
    out = []
    for i, b in enumerate(bars):
        if i + 1 < len(bars):
            eod = bars[i + 1]["ts"][:10] != b["ts"][:10]
        else:
            eod = b["ts"][11:16] >= "15:15"
        out.append({**b, "eod": eod})
    return out


def _market_blocked(first: date, last: date, cache: dict) -> bool:
    key = (first, last)
    if key not in cache:
        market = events.market_events_between(first, last, kinds=("RBI", "BUDGET"))
        cache[key] = (not market["verified"]) or bool(market["events"])
    return cache[key]


def _vol_states(bars: list[dict], book: str) -> list | None:
    """Volatility state of every bar (9 Dec 2026, ``global.volatility``) when it applies to ``book``."""
    from backend.signals import volatility
    return volatility.series(bars) if bars and volatility.applies(book) else None


def _vol_tag(c: dict, own: list | None, own_i: int, market: list | None, market_i: int) -> None:
    """Point in time: ``own_i`` / ``market_i`` are the last completed bars at the signal."""
    if own is None:
        return
    from backend.signals import volatility
    pick = (lambda s, i: s[i] if s is not None and 0 <= i < len(s) else None)
    volatility.tag(c, pick(own, own_i), pick(market, market_i))
    c["size_mult"] = volatility.combined_size_mult(c)


def _decision(c: dict, min_score: float) -> str:
    if not c.get("valid"):
        return "soft_rejected"
    return "passed" if c["score"] >= min_score else "below_score"


def _record(c: dict, symbol: str, signal_ts: str, decision: str, outcome: dict) -> dict:
    return {"symbol": symbol, "signal_ts": signal_ts, "setup": c["setup"], "direction": c["direction"],
            "regime": c.get("regime"), "score": c.get("score"),
            **({"factors": c["factors"]} if c.get("factors") else {}),     # 1 Jan 2027: the score's parts
            "decision": decision,
            "soft_checks": c.get("soft_checks"), "vol_ratio": c.get("vol_ratio"),
            "entry": c["entry"], "stop": c["stop"], "target": c["target"], "rr": c.get("rr"),
            "status": outcome["status"], "exit_reason": outcome.get("exit_reason"),
            "pnl_r": outcome.get("pnl_r"), "mfe_r": outcome.get("mfe_r"), "mae_r": outcome.get("mae_r"),
            "exit_ts": outcome.get("exit_ts"), "trail_pnl_r": (outcome.get("trail") or {}).get("pnl_r"),
            "fixed_pnl_r": (outcome.get("fixed") or {}).get("pnl_r"),
            **({"alt": outcome["alt"]} if outcome.get("alt") else {}),
            # 18 Dec 2026: why a trackable candidate was not valid, its relative-strength rank and the
            # same trade without the early exit (shortlist report, early-exit comparison)
            **({"reject_reason": c["reject_reason"]} if not c.get("valid") and c.get("reject_reason") else {}),
            **({"rs_rank": c["rs_rank"]} if c.get("rs_rank") else {}),
            **({"no_early_pnl_r": outcome["no_early_exit"].get("pnl_r")} if outcome.get("no_early_exit") else {}),
            **({"size_mult": c["size_mult"], "vol_own": (c.get("vol") or {}).get("own"),
                "vol_market": (c.get("vol") or {}).get("market")} if c.get("vol") else {})}


# --- funnel: where candidates drop out ---------------------------------------------------

def _reason_key(reason: str | None) -> str:
    """'no room for 2R before the next level (24123.45)' → 'no room for NR before the next level'."""
    text = re.sub(r"\([^)]*\)", "", reason or "unknown")
    text = re.sub(r"\d+(\.\d+)?", "N", text)
    return re.sub(r"\s+", " ", text).strip()


class Funnel:
    """Counts for the run summary: days and bars checked, why days were skipped,
    the market regime on the days checked, and every rejection reason per setup.
    Answers "why so few trades?" without re-running anything."""

    def __init__(self):
        self.counts: Counter = Counter()
        self.regimes: Counter = Counter()
        self.rejects: dict[str, Counter] = {}

    def add(self, key: str, n: int = 1) -> None:
        self.counts[key] += n

    def candidates(self, cands: list[dict]) -> None:
        for c in cands:
            if c.get("trackable"):
                self.counts["candidates_trackable"] += 1
                if c.get("valid"):
                    self.counts["candidates_valid"] += 1
                else:
                    for part in (c.get("reject_reason") or "").split("; "):
                        if part:
                            self.rejects.setdefault(f"{c['setup']} (tracked, not valid)", Counter())[
                                _reason_key(part)] += 1
                continue
            self.counts["candidates_rejected"] += 1
            setup = c.get("setup") or "all setups"
            self.rejects.setdefault(setup, Counter())[_reason_key(c.get("reject_reason"))] += 1

    def as_dict(self) -> dict:
        return {"counts": dict(self.counts), "regime_days": dict(self.regimes.most_common()),
                "rejections": {k: dict(v.most_common(12)) for k, v in sorted(self.rejects.items())}}


# backtest segment -> the live instrument whose rules (and exit) it replays
SEGMENT_INSTRUMENT = {"stock_futures_proxy": "stock_futures", "index_futures_proxy": "index_futures",
                      "orb_proxy": "stock_futures", "nifty_options_proxy": "nifty_options",
                      "nr7_proxy": "stock_futures", "rsi_fade_proxy": "stock_futures", "fhm_proxy": "index_futures",
                      "sweep_proxy": "stock_futures", "sweep_older": "stock_futures", "sweep_2016": "stock_futures",
                      "sweep_score": "stock_futures", "sweep_bos": "stock_futures", "index_breakout": "index_futures", "trend_day_proxy": "stock_futures",
                      "orb15_proxy": "stock_futures", "triangles": "triangle",
                      "daily_sweep": "stock_futures", "dip_buying": "stock_futures", "credit_spreads": "stock_futures"}


# Auto-Tune (17 Dec 2026): other exit rules {name: rule} tried on every trade in the same pass over the
# bars. Empty outside Auto-Tune, where nothing changes.
EXIT_VARIANTS: ContextVar[dict] = ContextVar("exit_variants", default={})
_ALT_KEYS = ("status", "exit_reason", "pnl_r", "mfe_r", "mae_r", "exit_ts")


def _simulate(c: dict, path: list[dict], fill_until: str, time_stop: date, segment: str | None = None,
              hourly: bool = True) -> dict:
    """``segment``: the instrument / book whose exit rule applies (``DecisionConfig.exit_rule``).
    ``hourly`` False: the bars are not 1H, so the 1H early exit is left out (18 Dec 2026)."""
    from backend.decision.config import without_early_exit
    keep = (lambda r: r) if hourly else without_early_exit
    out = _simulate_rule(c, path, fill_until, time_stop, keep(c.get("exit_rule") or exit_rule_for(segment)))
    if variants := EXIT_VARIANTS.get():
        out["alt"] = {name: {k: r.get(k) for k in _ALT_KEYS} for name, rule in variants.items()
                      for r in [_simulate_rule(c, path, fill_until, time_stop, keep(rule))]}
    return out


def _simulate_rule(c: dict, path: list[dict], fill_until: str, time_stop: date, rule: dict) -> dict:
    g = get_config().global_
    return simulate(direction=c["direction"], entry=c["entry"], stop=c["stop"], target=c["target"],
                    atr=c.get("atr"), bars=path, fill_until=fill_until, time_stop_date=time_stop.isoformat(),
                    trail_start_r=g.trailing_shadow.start_r, trail_atr=g.trailing_shadow.trail_atr,
                    exit_rule=rule, entry_type=c.get("entry_type", "limit"),
                    exit_ref_field=c.get("exit_ref_field"))


# --- segment runners ---------------------------------------------------------------------

def run_cash_swing(start: date, end: date, symbols: list[dict], nifty: list[dict],
                   progress: Callable[[str], None] = lambda m: None, daily_only: bool = False,
                   funnel: Funnel | None = None) -> list[dict]:
    """Daily signals, long only. Where hourly history exists the entry window uses
    hourly bars and the 4H confirmation is applied; before that (older years) the
    entry is modelled on the next day's daily bar and timeframes that need hourly
    bars are recorded as not tested (``data = daily_only``)."""
    cfg = get_config()
    inst = cfg.instrument("cash_swing")
    extra = inst.model_extra or {}
    min_turnover = float(extra.get("min_turnover_cr", 50)) * 1e7
    max_stop = float(extra.get("max_stop_pct", 8.0)) / 100
    entry_end = extra.get("entry_window", ["09:30", "11:00"])[1]
    min_score = cfg.global_.scoring.min_shortlist_score
    nifty_index = [b["ts"][:10] for b in nifty]
    blocked_cache: dict = {}
    funnel = funnel or Funnel()
    plan = []          # (day, window, regime, nifty slice)
    nifty_vol = _vol_states(nifty, "cash_swing")
    for d in _trading_days(start, end):
        iso = d.isoformat()
        funnel.add("trading_days")
        k = bisect.bisect_right(nifty_index, iso)
        if k < 250 or nifty_index[k - 1] != iso:
            funnel.add("days_skipped_no_nifty_history")
            continue
        window = _next_days(d, inst.hold_trading_days)
        if _market_blocked(window[0], window[-1], blocked_cache):
            funnel.add("days_skipped_rbi_budget")
            continue
        bench = nifty[max(0, k - 300):k]
        regime = current_regime(bench)["regime"]
        funnel.regimes[regime] += 1
        plan.append((d, window, regime, bench))

    trades = []
    for n, stock in enumerate(symbols, 1):
        daily = get_candles(stock["spot_token"], "day", limit=5000)
        hourly = [] if daily_only else get_candles(stock["spot_token"], "60minute", limit=20000)
        d_index = [b["ts"][:10] for b in daily]
        h_index = [b["ts"] for b in hourly]
        hourly_from = h_index[0][:10] if h_index else "9999"
        stock_labels = label_series(daily) if daily else []
        own_vol = _vol_states(daily, "cash_swing")
        views = {"week": weekly_view(daily)} if daily else {}
        views.update({tf: hours_view(hourly, int(tf[0])) for tf in ("2h", "4h")} if hourly else {})
        for d, window, regime, bench in plan:
            iso = d.isoformat()
            i = bisect.bisect_right(d_index, iso)
            if i == 0 or d_index[i - 1] != iso:
                continue
            bars = daily[max(0, i - 300):i]
            if len(bars) < inst.min_primary_bars or avg_turnover(bars) < _floor(stock, min_turnover):
                funnel.add("stock_days_skipped_history_or_turnover")
                continue
            funnel.add("stock_days_evaluated")
            has_hourly = iso > hourly_from          # 4H needs ~25 sessions of hourly bars before the day
            j_end = bisect.bisect_right(h_index, f"{iso}T23:59:59") - 1

            def view(tf: str) -> list[dict]:
                if tf == "day":
                    return bars
                if tf == "week":
                    return views["week"].upto(i - 1) if "week" in views else []
                if tf in ("2h", "4h"):
                    ok = tf in views and j_end >= 0 and h_index[j_end][:10] == iso
                    return views[tf].upto(j_end) if ok else []
                raise ValueError(f"timeframe {tf} is not supported in backtests")

            hourly_tfs = [tf for tf in inst.confirmation_tfs if tf in ("2h", "4h")]
            confirmations = {tf: view(tf) for tf in inst.confirmation_tfs}
            untested = []
            if hourly_tfs and any(len(confirmations[tf]) < 50 for tf in hourly_tfs):
                untested = hourly_tfs
                confirmations = {tf: b for tf, b in confirmations.items() if tf not in hourly_tfs}
            cands = evaluate(bars, view(inst.scored_htf or "week"), regime, directions=tuple(inst.directions),
                             is_stock=True, benchmark=bench, max_stop_pct=max_stop,
                             confirmations=confirmations, min_primary_bars=inst.min_primary_bars,
                             stock_regime=regime_at(stock_labels, i - 1),
                             selection_mode=(inst.model_extra or {}).get("selection_mode"),
                             max_target_atr=(inst.model_extra or {}).get("max_target_atr"),
                             require_permission=bool((inst.model_extra or {}).get("shortlist_requires_permission")))
            drop_duplicate_levels(cands)
            funnel.candidates(cands)
            for c in cands:
                if not c.get("trackable"):
                    continue
                _vol_tag(c, own_vol, i - 1, nifty_vol, bisect.bisect_right(nifty_index, iso) - 1)
                entry_day = window[0].isoformat()
                exit_by = window[-1] if inst.time_stop else _next_days(d, inst.max_hold_trading_days)[-1]
                lo = bisect.bisect_left(h_index, entry_day)
                hi = bisect.bisect_left(h_index, window[1].isoformat()) if len(window) > 1 else len(hourly)
                fwd_hourly = hourly[lo:hi] if has_hourly else []
                fwd_daily = [{**b, "eod": True} for b in daily[i:]
                             if entry_day < b["ts"][:10] <= exit_by.isoformat()]
                if fwd_hourly and fwd_hourly[0]["ts"][:10] == entry_day:
                    path, data, fill_until = mark_eod(fwd_hourly) + fwd_daily, "hourly", f"{entry_day}T{entry_end}"
                else:
                    entry_bar = [{**b, "eod": True} for b in daily[i:i + 1] if b["ts"][:10] == entry_day]
                    if not entry_bar:
                        continue
                    # Daily-only: the fill can happen at any time on the entry day.
                    path, data, fill_until = entry_bar + fwd_daily, "daily_only", f"{entry_day}T23:59:59"
                outcome = _simulate(c, path, fill_until, exit_by, "cash_swing")
                rec = _record(c, stock["symbol"], iso, _decision(c, min_score), outcome)
                rec.update(data=data, untested=untested or None)
                trades.append(rec)
        progress(f"{n}/{len(symbols)} stocks")
    mark_shortlist(trades, inst.shortlist_per_scan)
    return trades


def run_hourly_proxy(start: date, end: date, symbols: list[dict], nifty: list[dict],
                     progress: Callable[[str], None] = lambda m: None, *, instrument: str = "stock_futures",
                     is_stock: bool = True, daily_only: bool = False, funnel: Funnel | None = None) -> list[dict]:
    """Hourly signals on the spot price (expired futures can't be downloaded).
    ``instrument`` selects the config block (stock_futures / index_futures).
    Index spot has no volume: volume is recorded as not tested and left out of the score."""
    cfg = get_config()
    inst = cfg.instrument(instrument)
    extra = inst.model_extra or {}
    min_score = cfg.global_.scoring.min_shortlist_score
    entry_bars = int(extra.get("entry_valid_bars", 2))
    cutoff = (datetime.combine(date.today(), time(15, 30))
              - timedelta(minutes=int(extra.get("no_entry_last_minutes", 30)))).time()
    nifty_index = [b["ts"][:10] for b in nifty]
    blocked_cache: dict = {}
    funnel = funnel or Funnel()
    # 7 Dec 2026: the NSE trend pullback (4H trend → 2H pullback → 1H trigger, shadow live) is
    # replayed too, on the instrument's own daily regime like the live scan. Shadow live, so its
    # trades keep their own position book and never take a shortlist slot (``eligible`` False).
    from backend.signals import mcx_trend
    trend_cfg = mcx_trend.config_for(extra)
    nifty_vol = _vol_states(nifty, instrument)
    days = {}
    for d in _trading_days(start, end):
        funnel.add("trading_days")
        window = [d] + _next_days(d, inst.hold_trading_days - 1)
        if _market_blocked(window[0], window[-1], blocked_cache):
            funnel.add("days_skipped_rbi_budget")
            continue
        k = bisect.bisect_left(nifty_index, d.isoformat())       # yesterday's close and before
        if k < 250:
            funnel.add("days_skipped_no_nifty_history")
            continue
        bench = nifty[max(0, k - 300):k]
        regime = current_regime(bench)["regime"]
        funnel.regimes[regime] += 1
        days[d.isoformat()] = (window, regime, bench, k - 1)

    from backend.signals import rel_strength
    rs_cfg = rel_strength.settings(extra) if is_stock else {"enabled": False}
    rs_ranks = _rs_ranks_by_day(symbols, nifty, list(days), rs_cfg) if rs_cfg["enabled"] else {}
    if rs_cfg["enabled"]:
        funnel.add("relative_strength_days_ranked", len(rs_ranks))
    trades = []
    for n, stock in enumerate(symbols, 1):
        daily = get_candles(stock["spot_token"], "day", limit=5000)
        hourly = get_candles(stock["spot_token"], "60minute", limit=20000)
        if not hourly or not daily:
            progress(f"{n}/{len(symbols)} instruments")
            continue
        volume_available = any(b.get("volume") for b in hourly[-50:])
        d_index = [b["ts"][:10] for b in daily]
        stock_labels = label_series(daily)
        own_vol = _vol_states(daily, instrument)
        views = {tf: hours_view(hourly, int(tf[0])) for tf in ("2h", "4h")}
        daily_cache: dict[str, tuple] = {}
        daily_atr_cache: dict[str, float | None] = {}
        floor_on = bool((inst.model_extra or {}).get("min_stop_daily_atr"))
        for j, bar in enumerate(hourly):
            day = bar["ts"][:10]
            if day not in days:
                continue
            window, regime, bench, nifty_k = days[day]
            bar_start = datetime.fromisoformat(bar["ts"])
            bar_end = bar_start + timedelta(hours=1)
            if bar_end.time() > cutoff:
                funnel.add("bars_skipped_last_minutes")
                continue
            funnel.add("bars_evaluated")
            if day not in daily_cache:
                k = bisect.bisect_left(d_index, day)
                ctx_daily = daily[max(0, k - 300):k]
                rs = {dn: _relative_strength_points(ctx_daily, bench, 1 if dn == "long" else -1)
                      for dn in ("long", "short")} if is_stock else None
                own_trend = None
                if trend_cfg:
                    own_trend = (current_regime(ctx_daily, high_vol_trend=True) if ctx_daily
                                 else {"regime": "UNSTABLE"}, htf_trend(ctx_daily) or 0.0 if ctx_daily else 0.0)
                daily_cache[day] = (ctx_daily, rs, regime_at(stock_labels, k - 1) if k else None, own_trend, k - 1)
            ctx_daily, rs, own_regime, own_trend, own_k = daily_cache[day]
            if day not in daily_atr_cache:
                daily_atr_cache[day] = _daily_atr_of(ctx_daily) if floor_on else None
            d_atr = daily_atr_cache[day]

            def view(tf: str) -> list[dict]:
                if tf == "day":
                    return ctx_daily
                if tf in views:
                    return views[tf].upto(j)
                raise ValueError(f"timeframe {tf} is not supported in backtests")

            scored = inst.scored_htf or "4h"
            confirmations = {tf: view(tf) for tf in inst.confirmation_tfs if tf != scored}
            context = {tf: view(tf) for tf in inst.context_must_not_oppose}
            primary = hourly[max(0, j - 399):j + 1]
            cands = evaluate(primary, view(scored), regime, directions=tuple(inst.directions), is_stock=is_stock,
                             rs_override=rs, confirmations=confirmations, context=context,
                             min_primary_bars=inst.min_primary_bars, volume_available=volume_available,
                             stock_regime=own_regime, selection_mode=(inst.model_extra or {}).get("selection_mode"),
                             require_permission=bool((inst.model_extra or {}).get("shortlist_requires_permission")),
                             book=instrument, daily_atr=d_atr)
            apply_blocked_setups(cands, (inst.model_extra or {}).get("blocked_setups"), regime, stock["symbol"])
            if rs_cfg["enabled"]:   # 18 Dec 2026: longs in the strongest stocks vs NIFTY, shorts in the weakest
                rel_strength.apply(cands, (rs_ranks.get(day) or {}).get(stock["symbol"]), rs_cfg)
            drop_duplicate_levels(cands)
            if trend_cfg and own_trend:
                trend_rows = mcx_trend.candidates(
                    primary, view("2h"), view("4h"), own_trend[0], own_trend[1],
                    directions=tuple(inst.directions), cfg=trend_cfg, min_primary_bars=inst.min_primary_bars,
                    setup_name=trend_cfg.get("setup_name", mcx_trend.SETUP))
                for c in trend_rows:
                    c["shadow_book"] = True
                    if not volume_available and c.get("soft_checks"):   # index spot: volume not tested
                        c["soft_checks"].pop("volume", None)
                cands += trend_rows
            funnel.candidates(cands)
            for c in cands:
                if not c.get("trackable"):
                    continue
                _vol_tag(c, own_vol, own_k, nifty_vol, nifty_k)
                fill_until = min(bar_end + timedelta(hours=entry_bars), datetime.combine(bar_start.date(), cutoff))
                # No time stop: follow the trade up to backtest_max_hold_days (spot has no expiry).
                exit_by = window[-1] if inst.time_stop else _next_days(date.fromisoformat(day), inst.max_hold_trading_days)[-1]
                last = exit_by.isoformat()
                path = []
                for b in hourly[j + 1:]:
                    if b["ts"][:10] > last:
                        break
                    path.append(b)
                if not path:
                    funnel.add("candidates_without_forward_bars")
                    continue
                flat_at = extra.get("intraday_exit")   # rule set flat_1515 (7 Dec 2026): no overnight holding
                if flat_at:
                    from backend.signals.orb import mark_exit
                    path = [b for b in path if b["ts"][:10] == day]
                    if not path:
                        funnel.add("candidates_without_forward_bars")
                        continue
                    path, exit_by = mark_exit(path, flat_at, 60), date.fromisoformat(day)
                    if not path[-1]["eod"]:   # the session's bars end before flat_at: close on the last one
                        path[-1]["eod"] = True
                    outcome = _simulate(c, path, fill_until.isoformat(timespec="seconds"), exit_by, instrument)
                else:
                    outcome = _simulate(c, mark_eod(path), fill_until.isoformat(timespec="seconds"), exit_by,
                                        instrument)
                rec = _record(c, stock["symbol"], bar["ts"], _decision(c, min_score), outcome)
                rec.update(data="hourly", untested=None if volume_available else ["volume", "oi"])
                if c.get("shadow_book"):   # shadow setup: own book per symbol, never shortlisted
                    rec.update(book=f"{c['setup']}:{stock['symbol']}", eligible=False, shadow_setup=True)
                trades.append(rec)
        progress(f"{n}/{len(symbols)} instruments")
    mark_shortlist(trades, inst.shortlist_per_scan)
    return trades


def _rs_ranks_by_day(symbols: list[dict], nifty: list[dict], days: list[str], cfg: dict) -> dict[str, dict]:
    """Relative-strength ranks of every stock for each day, on daily bars before that day
    (point in time, like the live scan before the close)."""
    from backend.signals import rel_strength
    look = int(cfg["lookback_days"])
    n_dates = [b["ts"][:10] for b in nifty]
    series = {}
    for stock in symbols:
        daily = get_candles(stock["spot_token"], "day", limit=5000)
        if daily:
            series[stock["symbol"]] = (daily, [b["ts"][:10] for b in daily])
    out = {}
    for day in days:
        k = bisect.bisect_left(n_dates, day)
        bench = nifty[max(0, k - look - 40):k]
        by_symbol = {}
        for sym, (daily, idx) in series.items():
            j = bisect.bisect_left(idx, day)
            by_symbol[sym] = daily[max(0, j - look - 5):j]
        out[day] = rel_strength.ranks_for_day(by_symbol, bench, cfg)
    return out


def run_futures_proxy(start, end, symbols, nifty, progress=lambda m: None, daily_only=False, funnel=None) -> list[dict]:
    return run_hourly_proxy(start, end, symbols, nifty, progress, instrument="stock_futures", is_stock=True,
                            funnel=funnel)


def run_index_futures(start, end, symbols, nifty, progress=lambda m: None, daily_only=False, funnel=None) -> list[dict]:
    return run_hourly_proxy(start, end, symbols, nifty, progress, instrument="index_futures", is_stock=False,
                            funnel=funnel)


def run_cup_handle(start: date, end: date, symbols: list[dict], nifty: list[dict],
                   progress: Callable[[str], None] = lambda m: None, daily_only: bool = False,
                   funnel: Funnel | None = None) -> list[dict]:
    """Daily cup-and-handle breakouts; entry on the next session (hourly bars where
    stored, otherwise the daily bar), then daily bars to the 8-week time stop."""
    from backend.signals import cup_handle
    from backend.signals.indicators import swing_points

    cfg = get_config()
    ch = cup_handle.settings()
    min_score = cfg.global_.scoring.min_shortlist_score
    entry_end = ch["entry_window"][1]
    nifty_index = [b["ts"][:10] for b in nifty]
    blocked_cache: dict = {}
    plan = []
    for d in _trading_days(start, end):
        iso = d.isoformat()
        k = bisect.bisect_right(nifty_index, iso)
        if k == 0 or nifty_index[k - 1] != iso:
            continue
        window = _next_days(d, ch["hold_days"])
        if _market_blocked(window[0], window[min(ch["event_block_days"], len(window)) - 1], blocked_cache):
            continue
        bench = nifty[max(0, k - 300):k]
        plan.append((d, window, current_regime(bench)["regime"], nifty[:k]))

    trades = []
    for n, stock in enumerate(symbols, 1):
        daily = get_candles(stock["spot_token"], "day", limit=5000)
        hourly = [] if daily_only else get_candles(stock["spot_token"], "60minute", limit=20000)
        d_index = [b["ts"][:10] for b in daily]
        h_index = [b["ts"] for b in hourly]
        swing_highs, _ = swing_points(daily, 2)
        sh_index = [i for i, _ in swing_highs]
        for d, window, regime, bench in plan:
            iso = d.isoformat()
            i = bisect.bisect_right(d_index, iso)
            if i == 0 or d_index[i - 1] != iso or i < ch["min_bars"]:
                continue
            lo_bar = max(0, i - 800)
            bars = daily[lo_bar:i]
            if avg_turnover(bars) < _floor(stock, ch["min_turnover"]):
                continue
            # Swings confirmed by today: fractal index ≤ i-3 (two bars after it must exist).
            upto = bisect.bisect_right(sh_index, i - 3)
            highs = [(k - lo_bar, p) for k, p in swing_highs[:upto] if k >= lo_bar]
            c = cup_handle.candidate(bars, bench, ch, swing_highs=highs, regime=regime)
            if not c.get("trackable"):
                continue
            entry_day = window[0].isoformat()
            exit_by = window[-1] if ch["inst"].time_stop else _next_days(d, ch["inst"].max_hold_trading_days)[-1]
            lo = bisect.bisect_left(h_index, entry_day)
            hi = bisect.bisect_left(h_index, window[1].isoformat()) if len(window) > 1 else len(hourly)
            fwd_hourly = hourly[lo:hi]
            fwd_daily = [{**b, "eod": True} for b in daily[i:] if entry_day < b["ts"][:10] <= exit_by.isoformat()]
            if fwd_hourly and fwd_hourly[0]["ts"][:10] == entry_day:
                path, data, fill_until = mark_eod(fwd_hourly) + fwd_daily, "hourly", f"{entry_day}T{entry_end}"
            else:
                entry_bar = [{**b, "eod": True} for b in daily[i:i + 1] if b["ts"][:10] == entry_day]
                if not entry_bar:
                    continue
                path, data, fill_until = entry_bar + fwd_daily, "daily_only", f"{entry_day}T23:59:59"
            outcome = _simulate(c, path, fill_until, exit_by, "cup_handle")
            rec = _record(c, stock["symbol"], iso, _decision(c, min_score), outcome)
            rec.update(data=data, untested=None, pattern=c.get("pattern"))
            trades.append(rec)
        progress(f"{n}/{len(symbols)} stocks")
    mark_shortlist(trades, ch["shortlist"])
    return trades


def run_wolfe(start: date, end: date, symbols: list[dict], nifty: list[dict],
              progress: Callable[[str], None] = lambda m: None, daily_only: bool = False,
              funnel: Funnel | None = None) -> list[dict]:
    """Bullish Wolfe Waves on daily bars (point in time: swings confirmed by the signal
    day); buy limit at the signal close next session (hourly bars where stored, else
    the daily bar), then daily bars to the time stop, with the book's own exit."""
    from backend.signals import wolfe

    cfg = get_config()
    wc = wolfe.settings()
    min_score = cfg.global_.scoring.min_shortlist_score
    entry_end = wc["entry_window"][1]
    nifty_index = [b["ts"][:10] for b in nifty]
    blocked_cache: dict = {}
    trades = []
    for n, stock in enumerate(symbols, 1):
        daily = get_candles(stock["spot_token"], "day", limit=5000)
        hourly = [] if daily_only else get_candles(stock["spot_token"], "60minute", limit=20000)
        h_index = [b["ts"] for b in hourly]
        first_i = next((i for i, b in enumerate(daily) if b["ts"][:10] >= start.isoformat()), len(daily))
        for c in wolfe.find_all(daily, wc, start=max(first_i, wc["min_bars"])):
            i = c["s"] + 1
            iso = daily[c["s"]]["ts"][:10]
            if iso > end.isoformat():
                break
            if avg_turnover(daily[max(0, i - 60):i]) < _floor(stock, wc["min_turnover"]):
                continue
            d = date.fromisoformat(iso)
            window = _next_days(d, wc["hold_days"])
            if _market_blocked(window[0], window[min(wc["event_block_days"], len(window)) - 1], blocked_cache):
                continue
            k = bisect.bisect_right(nifty_index, iso)
            c["regime"] = current_regime(nifty[max(0, k - 300):k])["regime"] if k else None
            entry_day = window[0].isoformat()
            lo = bisect.bisect_left(h_index, entry_day)
            hi = bisect.bisect_left(h_index, window[1].isoformat()) if len(window) > 1 else len(hourly)
            fwd_hourly = hourly[lo:hi]
            wolfe_inst = get_config().instrument("wolfe")
            exit_by = window[-1] if wolfe_inst.time_stop else _next_days(d, wolfe_inst.max_hold_trading_days)[-1]
            fwd_daily = [{**b, "eod": True} for b in daily[i:] if entry_day < b["ts"][:10] <= exit_by.isoformat()]
            if fwd_hourly and fwd_hourly[0]["ts"][:10] == entry_day:
                path, data, fill_until = mark_eod(fwd_hourly) + fwd_daily, "hourly", f"{entry_day}T{entry_end}"
            else:
                entry_bar = [{**b, "eod": True} for b in daily[i:i + 1] if b["ts"][:10] == entry_day]
                if not entry_bar:
                    continue
                path, data, fill_until = entry_bar + fwd_daily, "daily_only", f"{entry_day}T23:59:59"
            outcome = _simulate(c, path, fill_until, exit_by, segment="wolfe")
            rec = _record(c, stock["symbol"], iso, _decision(c, min_score), outcome)
            rec.update(data=data, untested=None, pattern={k2: c["pattern"][k2] for k2 in
                                                          ("time_ratio", "overshoot_atr", "rsi_divergence", "span_bars")})
            trades.append(rec)
        progress(f"{n}/{len(symbols)} stocks")
    mark_shortlist(trades, wc["shortlist"])
    return trades


def _run_daily_pattern(segment: str, settings: dict, find: Callable[..., list[dict]],
                       pattern_keys: tuple[str, ...], start: date, end: date, symbols: list[dict],
                       nifty: list[dict], progress: Callable[[str], None], daily_only: bool,
                       funnel: Funnel | None = None, pass_stock: bool = False,
                       bars_for: Callable[[int], list[dict]] | None = None) -> list[dict]:
    """Daily cash pattern books (reversal, VCP): signals from ``find(daily, first_index, on_reject)``,
    buy limit at the signal close next session (hourly bars where stored, else the daily bar), then
    daily bars with the book's own exit; safety exit after ``max_hold_trading_days``.

    ``funnel`` (26 Nov 2026): every checked stock-day and why it dropped out — the pattern's own
    rejection reasons, then turnover, the event window, the NIFTY-regime filter (``nifty_regimes``)
    and a missing entry bar — so "why so few trades?" is answered per stage."""
    setup_label = segment.replace("_", " ")
    allowed_regimes = settings.get("nifty_regimes")

    def drop(key: str) -> None:
        if funnel is not None:
            funnel.add(key)

    def on_reject(reason: str) -> None:
        if funnel is not None:
            funnel.add("stock_days_checked")
            funnel.rejects.setdefault(setup_label, Counter())[_reason_key(reason)] += 1
    cfg = get_config()
    min_score = cfg.global_.scoring.min_shortlist_score
    entry_end = settings["entry_window"][1]
    inst = settings["inst"]
    nifty_index = [b["ts"][:10] for b in nifty]
    blocked_cache: dict = {}
    nifty_vol = _vol_states(nifty, segment)
    trades = []
    for n, stock in enumerate(symbols, 1):
        daily = bars_for(stock["spot_token"]) if bars_for else get_candles(stock["spot_token"], "day", limit=5000)
        own_vol = _vol_states(daily, segment)
        hourly = [] if daily_only else get_candles(stock["spot_token"], "60minute", limit=20000)
        h_index = [b["ts"] for b in hourly]
        first_i = next((i for i, b in enumerate(daily) if b["ts"][:10] >= start.isoformat()), len(daily))
        found = (find(daily, max(first_i, settings["min_bars"]), on_reject, stock) if pass_stock
                 else find(daily, max(first_i, settings["min_bars"]), on_reject))
        for c in found:
            i = c["s"] + 1
            iso = daily[c["s"]]["ts"][:10]
            if iso > end.isoformat():
                break
            drop("stock_days_checked")
            drop("pattern_found")
            if avg_turnover(daily[max(0, i - 60):i]) < _floor(stock, settings["min_turnover"]):
                drop("dropped_turnover")
                continue
            d = date.fromisoformat(iso)
            window = _next_days(d, settings["hold_days"])
            if settings.get("event_block", True) and _market_blocked(
                    window[0], window[min(settings["event_block_days"], len(window)) - 1], blocked_cache):
                drop("dropped_event_window")
                continue
            k = bisect.bisect_right(nifty_index, iso)
            c["regime"] = current_regime(nifty[max(0, k - 300):k])["regime"] if k else None
            if allowed_regimes and c["regime"] not in allowed_regimes:
                drop(f"dropped_nifty_regime_{c['regime']}")
                continue
            _vol_tag(c, own_vol, c["s"], nifty_vol, k - 1)
            entry_day = window[0].isoformat()
            lo = bisect.bisect_left(h_index, entry_day)
            hi = bisect.bisect_left(h_index, window[1].isoformat()) if len(window) > 1 else len(hourly)
            fwd_hourly = hourly[lo:hi]
            exit_by = window[-1] if inst.time_stop else _next_days(d, inst.max_hold_trading_days)[-1]
            fwd_daily = [{**b, "eod": True} for b in daily[i:] if entry_day < b["ts"][:10] <= exit_by.isoformat()]
            if fwd_hourly and fwd_hourly[0]["ts"][:10] == entry_day:
                path, data, fill_until = mark_eod(fwd_hourly) + fwd_daily, "hourly", f"{entry_day}T{entry_end}"
            else:
                entry_bar = [{**b, "eod": True} for b in daily[i:i + 1] if b["ts"][:10] == entry_day]
                if not entry_bar:
                    drop("dropped_no_entry_bar")
                    continue
                path, data, fill_until = entry_bar + fwd_daily, "daily_only", f"{entry_day}T23:59:59"
            outcome = _simulate(c, path, fill_until, exit_by, segment=segment)
            rec = _record(c, stock["symbol"], iso, _decision(c, min_score), outcome)
            pattern = c.get("pattern") or {}
            rec.update(data=data, untested=None, pattern={k2: pattern.get(k2) for k2 in pattern_keys})
            trades.append(rec)
            drop("signals_simulated")
        progress(f"{n}/{len(symbols)} stocks")
    mark_shortlist(trades, settings["shortlist"])
    return trades


def run_cash_reversal(start: date, end: date, symbols: list[dict], nifty: list[dict],
                      progress: Callable[[str], None] = lambda m: None, daily_only: bool = False,
                      funnel: Funnel | None = None) -> list[dict]:
    """Cash trend reversals on daily bars (the Wolfe Wave replacement), daily stage point in time."""
    from backend.signals import reversal
    from backend.signals import stage as stage_mod
    from backend.signals.indicators import sma

    rc = reversal.cash_settings()
    sa = get_config().global_.stage_analysis

    def find(daily: list[dict], first: int, on_reject=None) -> list[dict]:
        closes = [b["close"] for b in daily]
        smas = (sma(closes, sa.sma_fast), sma(closes, sa.sma_mid), sma(closes, sa.sma_slow))
        return reversal.find_all(daily, rc["params"], lambda t: stage_mod.classify(daily, sa, t, smas),
                                 directions=rc["directions"], start=first, on_reject=on_reject)

    return _run_daily_pattern("cash_reversal", rc, find, ("z", "divergence", "sfp", "effort", "daily_stage"),
                              start, end, symbols, nifty, progress, daily_only, funnel)


def run_vcp(start: date, end: date, symbols: list[dict], nifty: list[dict],
            progress: Callable[[str], None] = lambda m: None, daily_only: bool = False,
            funnel: Funnel | None = None) -> list[dict]:
    """Minervini VCP breakouts on daily bars (trend template + contractions, point in time)."""
    from backend.signals import vcp

    vc = vcp.settings()
    return _run_daily_pattern("vcp", vc,
                              lambda daily, first, on_reject=None: vcp.find_all(daily, vc, start=first, on_reject=on_reject),
                              ("pivot", "base_days", "dryup_ratio", "breakout_volume"),
                              start, end, symbols, nifty, progress, daily_only, funnel)


def run_high52(start: date, end: date, symbols: list[dict], nifty: list[dict],
               progress: Callable[[str], None] = lambda m: None, daily_only: bool = False,
               funnel: Funnel | None = None) -> list[dict]:
    """52-week-high breakouts on daily bars (cash, F&O + NIFTY 500), point in time (7 Dec 2026)."""
    from backend.signals import high52

    hc = high52.settings()
    return _run_daily_pattern("high52", hc,
                              lambda daily, first, on_reject=None: high52.find_all(daily, hc, start=first,
                                                                                   on_reject=on_reject, nifty=nifty),
                              ("level", "extension_pct", "breakout_volume", "rs_vs_nifty_pct"),
                              start, end, symbols, nifty, progress, daily_only, funnel)


def run_winner_dip(start: date, end: date, symbols: list[dict], nifty: list[dict],
                   progress: Callable[[str], None] = lambda m: None, daily_only: bool = False,
                   funnel: Funnel | None = None,
                   bars_for: Callable[[int], list[dict]] | None = None) -> list[dict]:
    """Dip-in-a-winner cash buys on daily bars (F&O + NIFTY 500), point in time (8 Dec 2026). ``bars_for``:
    other daily prices by token (Auto-Tune's longer history)."""
    from backend.signals import winner_dip

    wc = winner_dip.settings()
    return _run_daily_pattern("winner_dip", wc,
                              lambda daily, first, on_reject=None: winner_dip.find_all(daily, wc, start=first,
                                                                                       on_reject=on_reject, nifty=nifty),
                              ("momentum_pct", "rs_vs_nifty_pct", "depth_atr", "trigger_volume"),
                              start, end, symbols, nifty, progress, daily_only, funnel, bars_for=bars_for)


def run_sector_leaders(start: date, end: date, symbols: list[dict], nifty: list[dict],
                       progress: Callable[[str], None] = lambda m: None, daily_only: bool = False,
                       funnel: Funnel | None = None) -> list[dict]:
    """Sector leaders (9 Dec 2026): sector / size-gate regimes and the in-sector strength rank
    are rebuilt point in time for every day, then the shared daily pattern runner."""
    from backend.marketdata import sectors
    from backend.marketdata.cash_universe import min_turnover_for
    from backend.signals import sector_leaders as sl
    from backend.signals.regime import label_series, regime_at

    sc = sl.settings()
    smap = sectors.stock_map()
    gates = [g["index"] for g in sectors._cfg()["size_gates"]]
    idx_closes, idx_regime = {}, {}
    for name, token in sectors.index_tokens():
        bars = get_candles(token, "day", limit=5000)
        labels = label_series(bars) if bars else []
        idx_closes[name] = sl.closes_by_date(bars)
        idx_regime[name] = {b["ts"][:10]: regime_at(labels, i) for i, b in enumerate(bars)}
    nifty_closes = sl.closes_by_date(nifty)
    start_iso = start.isoformat()
    rs_sector: dict[str, dict[str, float]] = {}      # symbol -> date -> strength vs sector
    rs_nifty: dict[str, dict[str, float]] = {}
    per_day: dict[tuple[str, str], dict[str, float]] = {}   # (sector, date) -> symbol -> strength (liquid only)
    for n, stock in enumerate(symbols, 1):
        info = smap.get(stock["symbol"]) or {}
        sector = info.get("sector_index")
        if not sector or sector not in idx_closes:
            continue
        daily = get_candles(stock["spot_token"], "day", limit=5000)
        floor = min_turnover_for(stock, sc["min_turnover"])
        rs_s, rs_n = {}, {}
        for t in range(sc["rs_days"], len(daily)):
            d = daily[t]["ts"][:10]
            if d < start_iso:
                continue
            v = sl.rs_at(daily, t, sc["rs_days"], idx_closes[sector])
            if v is None:
                continue
            rs_s[d] = v
            w = sl.rs_at(daily, t, sc["rs_days"], nifty_closes)
            if w is not None:
                rs_n[d] = w
            if avg_turnover(daily[max(0, t - 19):t + 1]) >= floor:
                per_day.setdefault((sector, d), {})[stock["symbol"]] = v
        rs_sector[stock["symbol"]], rs_nifty[stock["symbol"]] = rs_s, rs_n
        progress(f"ranking: {n}/{len(symbols)} stocks")
    ranks = {key: sl.rank(values) for key, values in per_day.items()}

    def find(daily: list[dict], first: int, on_reject=None, stock=None) -> list[dict]:
        sym = stock["symbol"]
        info = smap.get(sym) or {}
        sector = info.get("sector_index")

        def ctx_at(d: str) -> dict:
            ctx = {"industry": info.get("industry"), "sector_index": sector,
                   "size_gates": [{"index": g, "regime": idx_regime.get(g, {}).get(d)}
                                  for g in info.get("size_indices") or [] if g in gates]}
            if sector:
                ctx.update(sector_regime=idx_regime.get(sector, {}).get(d),
                           rs_sector=rs_sector.get(sym, {}).get(d), rs_nifty=rs_nifty.get(sym, {}).get(d),
                           rank=ranks.get((sector, d), {}).get(sym))
            return ctx
        return sl.find_all(daily, sc, ctx_at, start=first, on_reject=on_reject)

    return _run_daily_pattern("sector_leaders", sc, find,
                              ("sector_index", "sector_regime", "sector_rank", "rs_sector_pct", "rs_nifty_pct"),
                              start, end, symbols, nifty, progress, daily_only, funnel, pass_stock=True)


def _cash_entry_path(daily: list[dict], hourly: list[dict], h_index: list[str], i: int, entry_day: str,
                     next_day: str | None, exit_by: date, entry_end: str):
    """Entry-day hourly bars where stored (else the daily bar), then daily bars to ``exit_by``.
    Returns (path, data, fill_until) or None when the entry day has no bar."""
    fwd_daily = [{**b, "eod": True} for b in daily[i:] if entry_day < b["ts"][:10] <= exit_by.isoformat()]
    lo = bisect.bisect_left(h_index, entry_day)
    hi = bisect.bisect_left(h_index, next_day) if next_day else len(hourly)
    fwd_hourly = hourly[lo:hi]
    if fwd_hourly and fwd_hourly[0]["ts"][:10] == entry_day:
        return mark_eod(fwd_hourly) + fwd_daily, "hourly", f"{entry_day}T{entry_end}"
    entry_bar = [{**b, "eod": True} for b in daily[i:i + 1] if b["ts"][:10] == entry_day]
    if not entry_bar:
        return None
    return entry_bar + fwd_daily, "daily_only", f"{entry_day}T23:59:59"


def run_lowvol_mom(start: date, end: date, symbols: list[dict], nifty: list[dict],
                   progress: Callable[[str], None] = lambda m: None, daily_only: bool = False,
                   funnel: Funnel | None = None) -> list[dict]:
    """The low-vol momentum portfolio month by month (8 Dec 2026): on each month's last trading day
    rank every stock point in time (``lowvol_mom.picks``), buy the new picks next session, keep a
    holding that is picked again (its time stop moves on), let the others go the day after."""
    from backend.signals import lowvol_mom as lv

    cfg = lv.settings()
    min_score = get_config().global_.scoring.min_shortlist_score
    entry_end = cfg["entry_window"][1]

    def drop(key: str) -> None:
        if funnel is not None:
            funnel.add(key)

    data = {}
    for n, stock in enumerate(symbols, 1):
        daily = get_candles(stock["spot_token"], "day", limit=5000)
        if len(daily) > cfg["min_bars"]:
            hourly = [] if daily_only else get_candles(stock["spot_token"], "60minute", limit=20000)
            data[stock["symbol"]] = {"stock": stock, "daily": daily, "index": [b["ts"][:10] for b in daily],
                                     "hourly": hourly, "h_index": [b["ts"] for b in hourly]}
        if n % 50 == 0:
            progress(f"loading {n}/{len(symbols)} stocks")
    nifty_index = [b["ts"][:10] for b in nifty]
    days = sorted({d for d in nifty_index if start.isoformat() <= d <= end.isoformat()})
    rebalances = [date.fromisoformat(d) for d in days if lv.is_rebalance_day(date.fromisoformat(d))]
    open_pos: dict[str, dict] = {}   # symbol -> {c, i, until, entry_day, next_day}
    done: list[dict] = []

    def finish(sym: str, pos: dict, upto: date | None = None) -> dict | None:
        d = data[sym]
        built = _cash_entry_path(d["daily"], d["hourly"], d["h_index"], pos["i"], pos["entry_day"], pos["next_day"],
                                 pos["until"], entry_end)
        if not built:
            return None
        path, kind, fill_until = built
        if upto is not None:
            path = [b for b in path if b["ts"][:10] <= upto.isoformat()]
        out = _simulate(pos["c"], path, fill_until, pos["until"], segment="lowvol_mom")
        return {"outcome": out, "data": kind}

    for k, r_day in enumerate(rebalances, 1):
        iso = r_day.isoformat()
        drop("rebalances")
        # holdings still open at this rebalance can be kept
        for sym in list(open_pos):
            res = finish(sym, open_pos[sym], upto=r_day)
            out = (res or {}).get("outcome") or {}
            if not res or out.get("status") in ("closed", "no_fill"):
                done.append({"sym": sym, **open_pos.pop(sym)})
        rows = []
        for sym, d in data.items():
            t = bisect.bisect_right(d["index"], iso) - 1
            if t < 0 or d["index"][t] != iso or t < cfg["min_bars"]:
                continue
            if avg_turnover(d["daily"][max(0, t - 19):t + 1]) < _floor(d["stock"], cfg["min_turnover"]):
                drop("dropped_turnover")
                continue
            m = lv.metrics(d["daily"], cfg, t)
            if m:
                rows.append({**m, "symbol": sym, "t": t})
        chosen = lv.picks(rows, cfg)
        until = lv.hold_until(r_day)
        first = lv.next_trading_day(r_day)
        nk = bisect.bisect_right(nifty_index, iso)
        regime = current_regime(nifty[max(0, nk - 300):nk])["regime"] if nk else None
        for r in chosen:
            sym = r["symbol"]
            if sym in open_pos:
                open_pos[sym]["until"] = until
                drop("kept")
                continue
            lvl = lv.levels(r, cfg)
            score = round(100 - 4 * (r["rank_vol"] - 1), 1)
            c = {"setup": "lowvol_mom", "direction": "long", "valid": True, "trackable": True, "score": score,
                 "regime": regime, "atr": r["atr"], **lvl,
                 "pattern": {"momentum_pct": round(100 * r["momentum"], 1), "volatility_pct": round(100 * r["vol"], 1)}}
            nxt = lv.next_trading_day(first)
            open_pos[sym] = {"c": c, "i": r["t"] + 1, "until": until, "entry_day": first.isoformat(),
                             "next_day": nxt.isoformat(), "signal": iso}
            drop("new_picks")
        progress(f"{k}/{len(rebalances)} month-ends")
    done += [{"sym": s, **p} for s, p in open_pos.items()]
    trades = []
    for pos in done:
        res = finish(pos["sym"], pos)
        if not res:
            drop("dropped_no_entry_bar")
            continue
        rec = _record(pos["c"], pos["sym"], pos["signal"], _decision(pos["c"], min_score), res["outcome"])
        rec.update(data=res["data"], untested=None, pattern=pos["c"]["pattern"], hold_until=pos["until"].isoformat())
        trades.append(rec)
        drop("signals_simulated")
    mark_shortlist(trades, cfg["size"])
    return trades


def run_fhm(start: date, end: date, symbols: list[dict], nifty: list[dict],
            progress: Callable[[str], None] = lambda m: None, daily_only: bool = False,
            funnel: Funnel | None = None) -> list[dict]:
    """First-half-hour momentum (7 Dec 2026): NIFTY / BANKNIFTY on 10-minute index bars, the MCX minis
    on stitched 1-hour bars. One trade per instrument per day, out at the session close."""
    from backend.marketdata.instruments import active_future
    from backend.marketdata.stitch import stitched_hourly
    from backend.signals import fhm

    fc = fhm.settings()
    cfg = get_config()
    min_score = cfg.global_.scoring.min_shortlist_score
    blocked_cache: dict = {}
    trades = []

    def run_days(symbol: str, segment: str, daily: list[dict], intraday: list[dict], n_first: int,
                 signal_index, fill_minutes: int) -> None:
        d_index = [b["ts"][:10] for b in daily]
        by_day: dict[str, list[dict]] = {}
        for b in intraday:
            by_day.setdefault(b["ts"][:10], []).append(b)
        for day_key in sorted(by_day):
            if not (start.isoformat() <= day_key <= end.isoformat()):
                continue
            day_bars = by_day[day_key]
            if funnel is not None:
                funnel.add("instrument_days_checked")
            if segment == "index_futures" and _market_blocked(date.fromisoformat(day_key), date.fromisoformat(day_key),
                                                              blocked_cache):
                if funnel is not None:
                    funnel.add("days_skipped_rbi_budget")
                continue
            j = signal_index(day_bars)
            if j is None or len(day_bars) < n_first or j + 1 >= len(day_bars):
                if funnel is not None:
                    funnel.add("days_incomplete_bars")
                continue
            k = bisect.bisect_left(d_index, day_key)
            prev = daily[max(0, k - 300):k]
            c = fhm.signal(prev, day_bars[n_first - 1]["close"], day_bars[j]["close"], fc)
            if not c.get("trackable"):
                if funnel is not None:
                    funnel.rejects.setdefault("fhm", Counter())[_reason_key(c.get("reject_reason"))] += 1
                continue
            try:
                c["regime"] = current_regime(prev)["regime"]
            except Exception:
                c["regime"] = None
            sig = day_bars[j]
            end_ts = datetime.fromisoformat(sig["ts"]) + timedelta(minutes=fill_minutes)
            path = mark_eod(day_bars[j + 1:])
            outcome = _simulate(c, path, (end_ts + timedelta(minutes=fill_minutes)).isoformat(timespec="seconds"),
                                date.fromisoformat(day_key), segment=segment)
            rec = _record(c, symbol, sig["ts"], _decision(c, min_score), outcome)
            rec.update(data="10minute" if segment == "index_futures" else "60minute", untested=None,
                       first_move_pct=c.get("first_move_pct"), book=f"fhm:{symbol}")
            trades.append(rec)

    nse_end = fc["nse_signal_end"]
    for name in fc["nse_symbols"]:
        inst = spot_instrument(name)
        if not inst:
            continue
        daily = get_candles(inst["instrument_token"], "day", limit=5000)
        bars10 = get_candles(inst["instrument_token"], "10minute", limit=400000)

        def nse_signal(day_bars: list[dict]) -> int | None:
            for i, b in enumerate(day_bars):
                end_t = (datetime.fromisoformat(b["ts"]) + timedelta(minutes=10)).strftime("%H:%M")
                if end_t == nse_end:
                    return i
            return None
        run_days(name, "index_futures", daily, bars10, fc["nse_first_minutes"] // 10, nse_signal, 10)
        progress(f"{name} done")
    for name in fc["mcx_symbols"]:
        fut = active_future(name, segment="MCX-FUT")
        if not fut:
            continue
        daily = get_candles(fut["instrument_token"], "day", limit=5000)
        hourly = stitched_hourly(name, fut, limit=40000)
        run_days(name, "mcx", daily, hourly, 1, lambda day_bars: len(day_bars) - 2 if len(day_bars) >= 3 else None, 60)
        progress(f"{name} done")
    for t in trades:
        t["shortlisted"] = t["decision"] == "passed"
    return trades


def run_orb(start: date, end: date, symbols: list[dict], nifty: list[dict],
            progress: Callable[[str], None] = lambda m: None, daily_only: bool = False,
            funnel: Funnel | None = None) -> list[dict]:
    """Opening range breakout on 10-minute spot bars of the most liquid stocks
    (top N by 20-day turnover before ``start``). First breakout per stock per day,
    exit at ``exit_time`` the same day."""
    from backend.signals.orb import evaluate_orb, mark_exit, relative_volume
    from backend.signals.orb import settings as orb_settings

    cfg = get_config()
    oc = orb_settings()
    min_score = cfg.global_.scoring.min_shortlist_score
    n_or = oc["range_minutes"] // oc["bar_minutes"]
    last_min = int((cfg.instrument("stock_futures").model_extra or {}).get("no_entry_last_minutes", 30))
    cutoff = (datetime.combine(date.today(), time(15, 30)) - timedelta(minutes=last_min)).time()
    nifty_inst = spot_instrument("NIFTY")
    nifty10 = get_candles(nifty_inst["instrument_token"], "10minute", limit=200000) if nifty_inst else []
    nifty_days: dict[str, list[dict]] = {}
    for b in nifty10:
        nifty_days.setdefault(b["ts"][:10], []).append(b)
    blocked_cache: dict = {}
    days = [d for d in _trading_days(start, end) if not _market_blocked(d, d, blocked_cache)]

    ranked = []
    for stock in symbols:
        daily = get_candles(stock["spot_token"], "day", limit=5000)
        before = [b for b in daily if b["ts"][:10] < start.isoformat()][-20:]
        if len(before) >= 20:
            ranked.append((avg_turnover(before), stock, daily))
    in_play = oc["ranking"] == "relative_volume"
    pool = oc["candidate_pool"] if in_play else oc["universe_size"]
    chosen = sorted(ranked, key=lambda x: -x[0])[:pool]
    # 7 Dec 2026: stocks in play — per day, the top in_play_size of the pool by relative opening volume
    allowed: dict[str, dict[str, float]] | None = None
    if in_play:
        rvs: dict[str, list[tuple[float, str]]] = {}
        for _, stock, _ in chosen:
            days_bars: dict[str, list[dict]] = {}
            for b in get_candles(stock["spot_token"], "10minute", limit=200000):
                days_bars.setdefault(b["ts"][:10], []).append(b)
            for day_key in days_bars:
                if start.isoformat() <= day_key <= end.isoformat():
                    rv = relative_volume(days_bars, day_key, n_or, oc["rv_days"])
                    if rv is not None and rv >= oc["min_rel_volume"]:
                        rvs.setdefault(day_key, []).append((rv, stock["symbol"]))
        allowed = {}
        for day_key, items in rvs.items():
            for rv, sym in sorted(items, reverse=True)[:oc["in_play_size"]]:
                allowed.setdefault(sym, {})[day_key] = round(rv, 3)
        if funnel is not None:
            funnel.add("in_play_stock_days", sum(len(v) for v in allowed.values()))

    # NIFTY's daily regime known at the open (bars before the day), for the regime tables and blocked_setups
    nifty_labels = label_series(nifty) if nifty else []
    nifty_dates = [b["ts"][:10] for b in nifty]

    def nifty_regime(day_key: str) -> str | None:
        k = bisect.bisect_left(nifty_dates, day_key)
        return regime_at(nifty_labels, k - 1) if k else None

    blocks = (cfg.instrument("stock_futures").model_extra or {}).get("blocked_setups")
    trades = []
    for n, (_, stock, daily) in enumerate(chosen, 1):
        bars = get_candles(stock["spot_token"], "10minute", limit=200000)
        by_day: dict[str, list[dict]] = {}
        for b in bars:
            by_day.setdefault(b["ts"][:10], []).append(b)
        d_index = [b["ts"][:10] for b in daily]
        history_days: list[str] = []
        for day_key in sorted(by_day):
            d = date.fromisoformat(day_key)
            day_bars = by_day[day_key]
            prev_bars = [b for k in history_days[-oc["volume_days"]:] for b in by_day[k]]
            history_days.append(day_key)
            if d not in days or len(day_bars) <= n_or:
                continue
            if allowed is not None and day_key not in allowed.get(stock["symbol"], {}):
                continue
            k = bisect.bisect_left(d_index, day_key)
            prev_daily = daily[max(0, k - 60):k]
            if len(prev_daily) < 30:
                continue
            nday = nifty_days.get(day_key, [])
            for j in range(n_or, len(day_bars)):
                sig = day_bars[j]
                signal_end = datetime.fromisoformat(sig["ts"]) + timedelta(minutes=oc["bar_minutes"])
                if signal_end.time() > cutoff:
                    break
                c = evaluate_orb(day_bars[:j + 1], prev_daily, prev_bars=prev_bars,
                                 nifty_day_bars=[b for b in nday if b["ts"] <= sig["ts"]] or None, cfg=oc)
                if c.get("reject_reason") == "no close outside the opening range":
                    continue
                if c.get("trackable"):
                    regime_today = nifty_regime(day_key)
                    if apply_blocked_setups([c], blocks, regime_today) and funnel is not None:
                        funnel.add("blocked_setups")
                    path = mark_exit(day_bars[j + 1:], oc["exit_time"], oc["bar_minutes"])
                    if path:
                        fill_until = min(signal_end + timedelta(minutes=oc["entry_valid_bars"] * oc["bar_minutes"]),
                                         datetime.combine(d, cutoff))
                        outcome = _simulate(c, path, fill_until.isoformat(timespec="seconds"), d, "stock_futures",
                                            hourly=False)   # 10-minute bars
                        c["regime"] = regime_today
                        rec = _record(c, stock["symbol"], sig["ts"], _decision(c, min_score), outcome)
                        rec.update(data="10minute", untested=None, stop_type=c["stop_type"],
                                   rel_volume=(allowed or {}).get(stock["symbol"], {}).get(day_key))
                        trades.append(rec)
                break   # first breakout of the day only
        progress(f"{n}/{len(chosen)} stocks")
    by_day_trades: dict[str, list[dict]] = {}
    for t in trades:
        if t["decision"] == "passed":
            by_day_trades.setdefault(t["signal_ts"][:10], []).append(t)
    per_day = cfg.instrument("stock_futures").shortlist_per_scan
    for group in by_day_trades.values():
        for t in sorted(group, key=lambda x: x["score"], reverse=True)[:per_day]:
            t["shortlisted"] = True
    return trades


def run_nifty_options(start: date, end: date, symbols: list[dict], nifty: list[dict],
                      progress: Callable[[str], None] = lambda m: None, daily_only: bool = False,
                      funnel: Funnel | None = None) -> list[dict]:
    """NIFTY option buying on 5-minute index bars: every configured setup on every bar
    from first_signal to last_signal, point in time (a window of the last 400 bars),
    out at exit_time the same day. Results in R on the index."""
    from backend.signals import nifty_options as no
    from backend.signals.indicators import atr as atr_series
    from backend.signals.orb import mark_exit

    oc = no.settings()
    inst = spot_instrument(oc["underlying"])
    bars = get_candles(inst["instrument_token"], "5minute", limit=400000) if inst else []
    if not bars:
        raise RuntimeError("no 5-minute NIFTY history; run the history download first")
    dirs = no.supertrend_dirs(bars, oc["supertrend_period"], oc["supertrend_mult"])
    atrs = atr_series(bars, 14)
    blocked_cache: dict = {}
    first, last = no._hm(oc["first_signal"]), no._hm(oc["last_signal"])
    cutoff = no._hm(oc["expiry_day_cutoff"])
    trades, taken = [], {}
    day_index: dict[str, list[int]] = {}
    for i, b in enumerate(bars):
        day_index.setdefault(b["ts"][:10], []).append(i)
    days = [d for d in sorted(day_index) if start.isoformat() <= d <= end.isoformat()]
    for n, day in enumerate(days, 1):
        d = date.fromisoformat(day)
        if _market_blocked(d, d, blocked_cache):
            if funnel:
                funnel.add("days_skipped_events")
            continue
        expiry_wd = 1 if d >= date(2025, 9, 1) else 3
        idx = day_index[day]
        for i in idx:
            end_t = no._end(bars[i])
            if end_t.time() < first or end_t.time() > last:
                continue
            if funnel:
                funnel.add("bars_checked")
            w0 = max(0, i - 399)
            cands = no.candidates(bars[w0:i + 1], oc, st_dirs=dirs[w0:i + 1], atr_values=atrs[w0:i + 1])
            if funnel:
                funnel.candidates([c for c in cands if c.get("direction")])
            for c in cands:
                if not c.get("trackable"):
                    continue
                if d.weekday() == expiry_wd and end_t.time() >= cutoff:
                    continue
                key = (day, c["setup"])
                if taken.get(key, 0) >= oc["max_signals_per_setup_day"]:
                    continue
                taken[key] = taken.get(key, 0) + 1
                path = mark_exit([dict(x) for x in bars[i + 1:idx[-1] + 1]], oc["exit_time"], 5)
                if not path:
                    continue
                fill_until = (end_t + oc["entry_valid_bars"] * no.BAR).isoformat(timespec="seconds")
                outcome = _simulate(c, path, fill_until, d, "nifty_options")
                # one position per setup at a time: each setup is its own "instrument" for the position book
                rec = _record(c, f"{oc['underlying']} {c['setup']}", bars[i]["ts"], "passed", outcome)
                rec.update(data="5minute", untested=None, fill_ts=outcome.get("fill_ts"))
                trades.append(rec)
        if n % 20 == 0:
            progress(f"{n}/{len(days)} days")
    for t in trades:
        t["shortlisted"] = True     # every signal is a trade (one ATM option each)
    _add_premium_results(trades, oc, funnel)
    if oc["pullback"]["enabled"]:   # 21 Dec 2026: v2 pullback books, priced on recorded premiums
        from backend.backtest import option_pullback
        trades += option_pullback.run(
            bars, start, end, oc,
            simulate_index=lambda c, path, fill_until, d: _simulate(c, path, fill_until, d, "nifty_options",
                                                                     hourly=False),
            market_blocked=lambda d: _market_blocked(d, d, blocked_cache), funnel=funnel, progress=progress)
    return trades


def _add_premium_results(trades: list[dict], oc: dict, funnel: Funnel | None = None) -> None:
    """Where real option premiums were recorded (``options.premium_recorder``), price each
    closed trade on the ATM option it would have bought: premium at the fill bar and at the exit
    bar, ``premium_r`` = premium change ÷ (assumed delta × index risk), the same 1R the live book
    uses for ₹. Trades without recorded premiums keep only their index R."""
    from backend.options import premium_recorder
    try:
        if not premium_recorder.has_recordings():
            return
    except Exception:   # no database / tables (e.g. a pure test run): index R only
        return
    for t in trades:
        if t.get("status") != "closed" or not t.get("fill_ts") or not t.get("exit_ts"):
            continue
        res = premium_recorder.premium_result(oc["underlying"], t["direction"], t["entry"], t["stop"],
                                              t["fill_ts"], t["exit_ts"], oc)
        if res:
            t.update(res)
            if funnel:
                funnel.add("trades_with_real_premiums")


def mark_shortlist(trades: list[dict], per_scan: int) -> None:
    """Top ``per_scan`` by score among candidates that passed every rule, per scan time."""
    by_scan: dict[str, list[dict]] = {}
    for t in trades:
        if t["decision"] == "passed" and t.get("eligible", True):   # shadow setups never take a slot
            by_scan.setdefault(t["signal_ts"], []).append(t)
    for group in by_scan.values():
        for t in sorted(group, key=lambda x: x["score"], reverse=True)[:per_scan]:
            t["shortlisted"] = True


# --- position books: one open trade per instrument ----------------------------------------

# Which config block sets the shortlist size, and what counts as one scan.
_SHORTLIST = {
    "cash_swing": ("cash_swing", "ts"), "stock_futures_proxy": ("stock_futures", "ts"),
    "index_futures_proxy": ("index_futures", "ts"), "orb_proxy": ("stock_futures", "day"),
    "cup_handle": ("cup_handle", "ts"), "wolfe": ("wolfe", "ts"),
    "cash_reversal": ("cash_reversal", "ts"), "vcp": ("vcp", "ts"),
    "nifty_options_proxy": ("nifty_options", "ts"),
    "nr7_proxy": ("stock_futures", "ts"),
    "rsi_fade_proxy": ("stock_futures", "ts"),
    "sweep_proxy": ("stock_futures", "ts"),
    "sweep_older": ("stock_futures", "ts"),
    "sweep_2016": ("stock_futures", "ts"),
    "sweep_score": ("stock_futures", "ts"),
    "sweep_bos": ("stock_futures", "ts"),
    "index_breakout": ("index_futures", "ts"),
    "high52": ("high52", "ts"),
    "winner_dip": ("winner_dip", "ts"), "lowvol_mom": ("lowvol_mom", "ts"),
    "sector_leaders": ("sector_leaders", "ts"),
    "fhm_proxy": ("index_futures", "ts"),
    "trend_day_proxy": ("stock_futures", "ts"),
    "orb15_proxy": ("stock_futures", "ts"),
    "volume_reclaim": ("cash_swing", "ts"),
    "triangles": ("triangle", "ts"),
    "daily_sweep": ("stock_futures", "ts"),
    "dip_buying": ("stock_futures", "ts"),
    "credit_spreads": ("stock_futures", "ts"),
    "turning_points": ("stock_futures", "ts"),
    "bottoms_round2": ("stock_futures", "ts"),
}
OPEN_FOREVER = "9999-12-31"


def _busy_until(t: dict) -> str | None:
    """Until when a counted trade blocks its symbol: its exit, forever while open,
    and not at all when the entry never filled."""
    if t["status"] == "closed":
        return t.get("exit_ts") or OPEN_FOREVER
    if t["status"] == "open":
        return OPEN_FOREVER
    return None


def _book_id(t: dict) -> str:
    """The position book a trade counts in: its symbol, or ``book`` when a setup keeps its own
    (RSI fade: one book per variant, 6 Dec 2026)."""
    return t.get("book") or t["symbol"]


def _is_busy(book: dict, t: dict) -> bool:
    until = book.get(_book_id(t))
    return until is not None and until > t["signal_ts"]


def apply_position_books(trades: list[dict], per_scan: int, scan_key: str = "ts") -> dict:
    """One open trade per instrument, applied separately to each group the summary
    reports, the way the live scan would see it: a signal on a symbol that already has
    a counted trade still running in that group is left out (``stacked_all`` /
    ``stacked_passed`` set, ``shortlisted`` re-chosen from the rest, top ``per_scan``
    per scan, at most one per symbol). Returns how many signals each group dropped."""
    trades.sort(key=lambda t: (t["signal_ts"], -(t.get("score") or 0)))
    books = {"all": {}, "passed": {}}
    for t in trades:
        t["stacked_all"] = _is_busy(books["all"], t)
        if not t["stacked_all"] and (until := _busy_until(t)):
            books["all"][_book_id(t)] = until
        if t["decision"] == "passed":
            t["stacked_passed"] = _is_busy(books["passed"], t)
            if not t["stacked_passed"] and (until := _busy_until(t)):
                books["passed"][_book_id(t)] = until
    shortlist_book: dict = {}
    scans: dict[str, list[dict]] = {}
    for t in trades:
        t["shortlisted"] = False
        if t["decision"] == "passed" and t.get("eligible", True):   # NR7: only the day's top-ranked
            scans.setdefault(t["signal_ts"][:10] if scan_key == "day" else t["signal_ts"], []).append(t)
    skipped_short = 0
    for key in sorted(scans):
        picked: set[str] = set()
        for t in sorted(scans[key], key=lambda x: x["score"] or 0, reverse=True):
            if len(picked) >= per_scan:
                break
            if _book_id(t) in picked or _is_busy(shortlist_book, t):
                skipped_short += 1
                continue
            t["shortlisted"] = True
            picked.add(_book_id(t))
            if until := _busy_until(t):
                shortlist_book[_book_id(t)] = until
    return {"all_trackable": sum(1 for t in trades if t["stacked_all"]),
            "passed_all_rules": sum(1 for t in trades if t.get("stacked_passed")),
            "shortlist_skips": skipped_short}


# --- summary -----------------------------------------------------------------------------

def _nifty_option_setups() -> list[str]:
    from backend.signals import nifty_options
    from backend.signals.opt_pullback import books
    cfg = nifty_options.settings()
    return list(cfg["setups"]) + (books(cfg["pullback"]) if cfg["pullback"]["enabled"] else [])


def _nr7_settings() -> dict:
    from backend.signals import nr7
    return nr7.settings()


def run_nr7(start: date, end: date, symbols: list[dict], nifty: list[dict],
            progress: Callable[[str], None] = lambda m: None, daily_only: bool = False,
            funnel: Funnel | None = None) -> list[dict]:
    """NR7 book on **spot** bars (expired futures can't be downloaded): every NR7 day in
    [start, end] is found point in time on spot daily bars and ranked across stocks
    (top ``shortlist_size`` with score ≥ ``min_score`` = shortlisted, like the live
    watchlist); each NR7 is then watched on the spot 1H bars of the next ``watch_sessions``
    sessions with the live ``nr7.trigger()``, and a trigger is followed on spot 1H bars with
    the stock-futures exit (breakeven/trail) up to ``max_hold_trading_days`` sessions.
    Levels stay on spot (R is the same in % terms on the future)."""
    from backend.signals import nr7
    from backend.signals.indicators import atr as atr_series

    cfg = _nr7_settings()
    funnel = funnel or Funnel()
    nifty_index = [b["ts"][:10] for b in nifty]
    blocked_cache: dict = {}
    first = cfg["entry_valid_bars"]
    found: dict[str, list[tuple]] = {}           # NR7 day -> [(nr7 info, stock, hourly bars)]
    hourly_cache: dict[str, list[dict]] = {}
    for n, stock in enumerate(symbols, 1):
        daily = get_candles(stock["spot_token"], "day", limit=5000)
        d_index = [b["ts"][:10] for b in daily]
        lo_k = bisect.bisect_left(d_index, start.isoformat())
        hi_k = bisect.bisect_right(d_index, end.isoformat())
        for k in range(max(lo_k, 80), hi_k):
            funnel.add("stock_days_checked")
            window = daily[k - 79:k + 1]
            turnover = avg_turnover(daily[k - 19:k + 1]) / 1e7
            if turnover < cfg["min_turnover_cr"]:
                funnel.add("rejected: turnover below minimum")
                continue
            info = nr7.find_nr7(window, cfg, turnover_cr=turnover)
            if not info["nr7"]:
                if info.get("score") is not None:
                    funnel.add("rejected: " + _reason_key(info.get("reason")))
                continue
            if info["score"] < cfg["min_score"]:
                funnel.add("rejected: score below minimum")
                continue
            found.setdefault(d_index[k], []).append((info, stock))
        progress(f"NR7 search {n}/{len(symbols)} stocks")

    trades = []
    days = sorted(found)
    for i, day in enumerate(days, 1):
        nr7_day = date.fromisoformat(day)
        ranked = sorted(found[day], key=lambda x: -x[0]["score"])
        watch_days = _next_days(nr7_day, cfg["watch_sessions"])
        k = bisect.bisect_right(nifty_index, day)
        regime = current_regime(nifty[max(0, k - 300):k])["regime"] if k >= 250 else None
        for rank, (info, stock) in enumerate(ranked, 1):
            funnel.add("nr7_found")
            token = stock["spot_token"]
            if token not in hourly_cache:
                hourly_cache[token] = get_candles(token, "60minute", limit=20000)
            hourly = hourly_cache[token]
            h_index = [b["ts"][:10] for b in hourly]
            a = bisect.bisect_left(h_index, watch_days[0].isoformat())
            b_ = bisect.bisect_right(h_index, watch_days[-1].isoformat())
            watch_bars = hourly[a:b_]
            if not watch_bars:
                funnel.add("skipped: no hourly history for the watch window")
                continue
            hit = None
            for j, bar in enumerate(watch_bars):
                t = nr7.trigger(info, bar, watch_bars[:j], cfg)
                if t["status"] == "none":
                    continue
                hit = (j, bar, t)
                break
            if not hit or hit[2]["status"] != "trigger":
                funnel.add("no trigger" if not hit else f"{hit[2]['status']}: " + _reason_key(hit[2].get("reason")))
                continue
            j, bar, t = hit
            if _market_blocked(date.fromisoformat(bar["ts"][:10]), date.fromisoformat(bar["ts"][:10]), blocked_cache):
                funnel.add("skipped: RBI/Budget day")
                continue
            s = 1 if t["direction"] == "long" else -1
            entry, stop = t["entry_spot"], t["stop_spot"]
            risk = s * (entry - stop)
            pos = a + j
            atr_1h = (atr_series(hourly[max(0, pos - 60):pos + 1], 14) or [None])[-1]
            c = {"setup": "nr7", "direction": t["direction"], "regime": regime, "score": info["score"],
                 "valid": True, "entry": round(entry, 2), "stop": round(stop, 2),
                 "target": round(entry + s * cfg["min_rr"] * risk, 2), "rr": cfg["min_rr"], "atr": atr_1h}
            trigger_day = date.fromisoformat(bar["ts"][:10])
            hold = [trigger_day] + _next_days(trigger_day, cfg["max_hold_trading_days"] - 1)
            path = mark_eod([x for x in hourly[pos + 1:] if x["ts"][:10] <= hold[-1].isoformat()])
            if not path:
                funnel.add("skipped: no bars after the trigger")
                continue
            fill_until = datetime.fromisoformat(bar["ts"]) + timedelta(hours=1 + first)
            outcome = _simulate(c, path, fill_until.isoformat(timespec="seconds"), hold[-1], "stock_futures")
            rec = _record(c, stock["symbol"], bar["ts"], "passed", outcome)
            rec.update(data="hourly", untested=None, nr7_day=day, nr7_rank=rank,
                       inside_bar=info["inside_bar"], nr7_trend=info["trend"],
                       with_trend=(info["trend"] == "up" and s > 0) or (info["trend"] == "down" and s < 0),
                       stop_type="nr7 range")
            rec["eligible"] = rank <= cfg["shortlist_size"]   # on the live watchlist
            rec["shortlisted"] = rec["eligible"]
            funnel.add("triggered")
            trades.append(rec)
        if i % 20 == 0:
            progress(f"NR7 triggers {i}/{len(days)} days")
    return trades


RSI_FADE_PER_SCAN = 1000


def _rsi_fade_settings() -> dict | None:
    from backend.signals import rsi_extreme
    return rsi_extreme.config_for(instrument_or_live("stock_futures").model_extra)


def run_rsi_fade(start: date, end: date, symbols: list[dict], nifty: list[dict],
                 progress: Callable[[str], None] = lambda m: None, daily_only: bool = False,
                 funnel: Funnel | None = None) -> list[dict]:
    """RSI overbought / oversold fade (6 Dec 2026) on **spot** bars: for every 1H bar in
    [start, end] whose last ``watch_sessions`` completed daily bars hold an RSI extreme, the
    live ``rsi_extreme.build()`` is run on the bars up to it (point in time); a trigger is
    entered at its close (limit for ``entry_valid_bars`` bars) and followed on spot 1H bars with
    the stock-futures exit, up to the variant's ``max_hold_trading_days``. Each variant is its
    own book. Signal bars ending in the last 30 minutes are skipped, like the live scan."""
    from backend.signals import rsi_extreme
    from backend.signals.indicators import rsi as rsi_series

    p = _rsi_fade_settings()
    if not p:
        raise RuntimeError("instruments.stock_futures.rsi_extreme is not enabled in this rule set")
    funnel = funnel or Funnel()
    entry_bars = int((instrument_or_live("stock_futures").model_extra or {}).get("entry_valid_bars", 2))
    nifty_index = [b["ts"][:10] for b in nifty]
    trades = []
    for n, stock in enumerate(symbols, 1):
        daily = get_candles(stock["spot_token"], "day", limit=5000)
        hourly = get_candles(stock["spot_token"], "60minute", limit=20000)
        if len(daily) < p["min_daily_bars"] + 5 or not hourly:
            funnel.add("skipped: not enough history")
            continue
        d_index = [b["ts"][:10] for b in daily]
        closes = [b["close"] for b in daily]
        # day index → which (setup, direction) had an extreme on that daily bar
        extreme: dict[int, set] = {}
        for setup, v in p["variants"].items():
            values = rsi_series(closes, v["rsi_period"])
            for k, r in enumerate(values):
                if r is None:
                    continue
                if r <= v["oversold"]:
                    extreme.setdefault(k, set()).add((setup, "long"))
                elif r >= v["overbought"]:
                    extreme.setdefault(k, set()).add((setup, "short"))
        for j, bar in enumerate(hourly):
            day = bar["ts"][:10]
            if day < start.isoformat() or day > end.isoformat():
                continue
            if bar["ts"][11:16] >= "14:15":          # entry would start in the last 30 minutes
                continue
            k = bisect.bisect_left(d_index, day)     # completed daily bars are [0, k)
            pairs = set().union(*(extreme.get(x, set()) for x in range(max(0, k - p["watch_sessions"]), k)))
            if not pairs:
                continue
            h_window = hourly[max(0, j - 399):j + 1]
            d_window = daily[max(0, k - 300):k]
            q = bisect.bisect_left(nifty_index, day)
            regime = current_regime(nifty[max(0, q - 300):q])["regime"] if q >= 250 else None
            for setup, direction in sorted(pairs):
                c = rsi_extreme.build(h_window, d_window, setup, direction, p, regime)
                if not c.get("trackable"):
                    reason = c.get("reject_reason") or "rejected"
                    if not reason.startswith(("waiting for", "already triggered")):
                        funnel.add(f"{setup} rejected: " + _reason_key(reason))
                    continue
                funnel.add(f"{setup} triggered")
                trigger_day = date.fromisoformat(day)
                hold = [trigger_day] + _next_days(trigger_day, c["max_hold_trading_days"] - 1)
                path = mark_eod([x for x in hourly[j + 1:] if x["ts"][:10] <= hold[-1].isoformat()])
                if not path:
                    funnel.add("skipped: no bars after the trigger")
                    continue
                fill_until = datetime.fromisoformat(bar["ts"]) + timedelta(hours=1 + entry_bars)
                outcome = _simulate(c, path, fill_until.isoformat(timespec="seconds"), hold[-1], "stock_futures")
                # shadow: every trigger is tracked live whatever its score, so every valid one counts here too
                rec = _record(c, stock["symbol"], bar["ts"], _decision(c, 0), outcome)
                pat = c.get("pattern") or {}
                rec.update(data="hourly", untested=None, book=f"{setup}:{stock['symbol']}",
                           rsi=pat.get("rsi"), rsi_day=pat.get("signal_day"), stop_type="move extreme",
                           target_type=f"daily {p['variants'][setup]['target_ema']} EMA")
                trades.append(rec)
        if n % 10 == 0:
            progress(f"RSI fade {n}/{len(symbols)} stocks")
    return trades


def _sweep_settings() -> dict | None:
    from backend.signals import liquidity_sweep
    return liquidity_sweep.config_for(instrument_or_live("stock_futures").model_extra)


def run_sweep(start: date, end: date, symbols: list[dict], nifty: list[dict],
              progress: Callable[[str], None] = lambda m: None, daily_only: bool = False,
              funnel: Funnel | None = None) -> list[dict]:
    """Liquidity sweep + reclaim (14 Dec 2026, shadow) on **spot** 1H bars of the F&O stocks: the
    bars that first trade through an intact level are found once per stock
    (``liquidity_sweep.sweep_bars``); for each possible reclaim (or confirmation) bar after them the
    live ``liquidity_sweep.build()`` runs on the bars up to it (point in time). A trigger is entered
    at its close (limit for ``entry_valid_bars`` bars) and followed on spot 1H bars with the
    stock-futures exit, up to ``max_hold_trading_days``. Each setup is its own book. Signal bars
    ending in the last 30 minutes are skipped, like the live scan."""
    from backend.backtest.sweep_entry_facts import Facts, FineBars, nifty_stretch, order
    from backend.backtest.sweep_filters import Readings, tighter_stops
    from backend.backtest.sweep_momentum import Momentum
    from backend.signals import liquidity_sweep

    p = _sweep_settings()
    if not p:
        raise RuntimeError("instruments.stock_futures.liquidity_sweep is not enabled in this rule set")
    funnel = funnel or Funnel()
    entry_bars = int((instrument_or_live("stock_futures").model_extra or {}).get("entry_valid_bars", 2))
    nifty_index = [b["ts"][:10] for b in nifty]
    reach = int(p["reclaim_bars"]) - 1 + (1 if p["entry"] == "confirm" else 0)
    nifty_inst = spot_instrument("NIFTY")
    stretch = nifty_stretch(get_candles(nifty_inst["instrument_token"], "60minute", limit=20000)) if nifty_inst else {}
    trades = []
    for n, stock in enumerate(symbols, 1):
        daily = get_candles(stock["spot_token"], "day", limit=5000)
        hourly = get_candles(stock["spot_token"], "60minute", limit=20000)
        if len(daily) < p["min_daily_bars"] + 5 or not hourly:
            funnel.add("skipped: not enough history")
            continue
        d_index = [b["ts"][:10] for b in daily]
        labels = label_series(daily)
        momentum = Momentum(hourly)      # RSI divergence / falling ADX at each sweep (28 Dec 2026): noted, never a filter
        readings = Readings(hourly, daily)   # the trend before each sweep: noted, never a filter
        facts = Facts(daily, stretch)        # what was visible before the entry (31 Dec 2026): noted, never a filter
        fine = FineBars(lambda interval, token=stock["spot_token"]: get_candles(token, interval, limit=200000))
        for direction in ("long", "short"):
            bars_to_check = sorted({w + x for w in liquidity_sweep.sweep_bars(hourly, direction, p)
                                    for x in range(reach + 1) if w + x < len(hourly)})
            for j in bars_to_check:
                bar = hourly[j]
                day = bar["ts"][:10]
                if day < start.isoformat() or day > end.isoformat():
                    continue
                if bar["ts"][11:16] >= "14:15":          # entry would start in the last 30 minutes
                    continue
                k = bisect.bisect_left(d_index, day)     # completed daily bars are [0, k)
                if k < 1:
                    continue
                h_window = hourly[max(0, j - 399):j + 1]
                d_window = daily[max(0, k - 300):k]
                own = regime_at(labels, k - 1)
                q = bisect.bisect_left(nifty_index, day)
                regime = current_regime(nifty[max(0, q - 300):q])["regime"] if q >= 250 else None
                for setup in p["setups"]:
                    c = liquidity_sweep.build(h_window, d_window, setup, direction, p,
                                              own_regime=own, regime=regime, nse=True)
                    if c.get("quiet"):
                        continue
                    if not c.get("trackable"):
                        funnel.add(f"{setup} rejected: " + _reason_key(c.get("reject_reason")))
                        continue
                    funnel.add(f"{setup} triggered")
                    if not c["valid"]:
                        funnel.add(f"{setup} tracked only: " + _reason_key(c["reject_reason"]))
                    c["exit_rule"] = liquidity_sweep.exit_rule("stock_futures", p)
                    trigger_day = date.fromisoformat(day)
                    hold = [trigger_day] + _next_days(trigger_day, c["max_hold_trading_days"] - 1)
                    path = mark_eod([x for x in hourly[j + 1:] if x["ts"][:10] <= hold[-1].isoformat()])
                    if not path:
                        funnel.add("skipped: no bars after the trigger")
                        continue
                    fill_until = datetime.fromisoformat(bar["ts"]) + timedelta(hours=1 + entry_bars)
                    outcome = _simulate(c, path, fill_until.isoformat(timespec="seconds"), hold[-1], "stock_futures")
                    rec = _record(c, stock["symbol"], bar["ts"], _decision(c, 0), outcome)
                    pat = c.get("pattern") or {}
                    rec.update(data="hourly", untested=None, book=f"{setup}:{stock['symbol']}",
                               level_kind=pat.get("level_kind"), depth_atr=pat.get("depth_atr"),
                               volume_sweep=pat.get("volume_sweep"), volume_reclaim=pat.get("volume_reclaim"),
                               stop_type="beyond the sweep extreme", target_type=f"{p['target_r']:g}R",
                               **momentum.tags(j, pat, direction), **readings.tags(j, k, pat, direction),
                               **facts.tags(k, pat, direction, bar["ts"]), **order(c, outcome, path, fine),
                               tight_stop_r=tighter_stops(c, lambda x: _simulate(
                                   x, path, fill_until.isoformat(timespec="seconds"), hold[-1], "stock_futures"))
                               if c["valid"] else None)
                    trades.append(rec)
        if n % 10 == 0:
            progress(f"Liquidity sweep {n}/{len(symbols)} stocks")
    return trades


def max_drawdown_r(trades: list[dict]) -> float:
    """Largest peak-to-trough fall of cumulative R, trades counted in exit order."""
    equity = peak = dd = 0.0
    for t in sorted((t for t in trades if t.get("pnl_r") is not None), key=lambda t: t.get("exit_ts") or ""):
        equity += t["pnl_r"]
        peak = max(peak, equity)
        dd = max(dd, peak - equity)
    return round(dd, 2)


def block(rows: list[dict]) -> dict:
    st = stats(rows)
    st.pop("pnl_rupees", None)
    if st["n"]:
        st["total_r"] = round(sum(r["pnl_r"] for r in rows if r.get("pnl_r") is not None), 2)
        st["max_drawdown_r"] = max_drawdown_r(rows)
        trail = [r["trail_pnl_r"] for r in rows if r.get("trail_pnl_r") is not None]
        st["trailing_avg_r"] = round(sum(trail) / len(trail), 3) if trail else None
        fixed = [r["fixed_pnl_r"] for r in rows if r.get("fixed_pnl_r") is not None]
        st["fixed_avg_r"] = round(sum(fixed) / len(fixed), 3) if fixed else None
        plain = [r["no_early_pnl_r"] for r in rows if r.get("no_early_pnl_r") is not None]
        if plain:   # 18 Dec 2026: the same trades without the early exit
            st["no_early_exit_avg_r"] = round(sum(plain) / len(plain), 3)
        if any(r.get("size_mult") is not None for r in rows):   # volatility sizing (9 Dec 2026)
            sized = [dict(r, pnl_r=r["pnl_r"] * float(r["size_mult"] if r.get("size_mult") is not None else 1))
                     for r in rows if r.get("pnl_r") is not None]
            st["sized_total_r"] = round(sum(r["pnl_r"] for r in sized), 2)
            st["sized_avg_r"] = round(st["sized_total_r"] / len(sized), 3) if sized else None
            st["sized_max_drawdown_r"] = max_drawdown_r(sized)
    return st


SCORE_BANDS = ((0, 40), (40, 50), (50, 60), (60, 70), (70, 80), (80, 101))


def score_band(score: float | None) -> str:
    if score is None:
        return "no score"
    for lo, hi in SCORE_BANDS:
        if lo <= score < hi:
            return f"{lo}-{min(hi, 100)}"
    return "no score"


def summarize(trades: list[dict], segment: str = "cash_swing", split_date: str | None = None) -> dict:
    """``stacked_all`` trades (a second signal on a symbol already in a trade) are left
    out of every table; ``passed_all_rules`` also drops ``stacked_passed``.
    ``split_date``: adds ``by_period`` (train = signals before it, test = on/after)."""
    trades_all = trades
    trades = [t for t in trades if not t.get("stacked_all")]
    closed_all = [t for t in trades if t["status"] == "closed"]
    # 7 Dec 2026: a setup that is shadow live (trend pullback in the futures proxies) shows in the
    # "by setup" tables and its own group, but stays out of the headline groups and the other
    # tables, so they stay comparable with runs made before it was added.
    shadow = [t for t in closed_all if t.get("shadow_setup")]
    closed = [t for t in closed_all if not t.get("shadow_setup")]

    def by(key, rows: list[dict] | None = None) -> dict:
        groups: dict[str, list[dict]] = {}
        for t in closed if rows is None else rows:
            groups.setdefault(key(t), []).append(t)
        return {k: block(v) for k, v in sorted(groups.items())}

    soft_names = sorted({k for t in closed for k in (t.get("soft_checks") or {})})
    return {
        "candidates": len(trades),
        "trades": len(closed),
        "no_fill": sum(1 for t in trades if t["status"] == "no_fill"),
        "groups": {
            "shortlisted": block([t for t in closed if t.get("shortlisted")]),
            "passed_all_rules": block([t for t in closed if t["decision"] == "passed"
                                       and not t.get("stacked_passed")]),
            "all_trackable": block(closed),
            **({"shadow_setups": block(shadow)} if shadow else {}),
        },
        "by_score_band": by(lambda t: score_band(t.get("score"))),
        "by_setup": by(lambda t: f"{t['setup']} {t['direction']}", closed_all),
        "by_regime": by(lambda t: t["regime"] or "n/a (intraday)" if t.get("setup") == "orb" else t["regime"] or "?"),
        "by_setup_regime": by(lambda t: f"{t['setup']} {t['direction']} | {t['regime'] or '?'}", closed_all),
        # 7 Dec 2026: gap stops cost −80R in backtest #53 — which setups hold through the gaps
        "gap_stops_by_setup": by(lambda t: f"{t['setup']} {t['direction']}",
                                 [t for t in closed_all if t.get("exit_reason") == "gap_stop"]),
        "by_data": by(lambda t: {"hourly": "hourly data", "daily_only": "daily only (older history)"}
                      .get(t.get("data") or "hourly", t.get("data"))),
        "untested": sorted({u for t in closed for u in (t.get("untested") or [])}),
        "by_exit": by(lambda t: t["exit_reason"] or "?"),
        "by_month": by(lambda t: (t["exit_ts"] or "")[:7]),
        "by_year": by(lambda t: (t.get("signal_ts") or "?")[:4]),
        "by_stop_type": by(lambda t: t.get("stop_type") or "swing"),
        **({"by_vol_state": by(lambda t: f"own {t.get('vol_own') or '?'} | market {t.get('vol_market') or '?'}")}
           if any(t.get("vol_own") for t in closed) else {}),
        "soft_checks": {
            name: {"passed": block([t for t in closed if (t.get("soft_checks") or {}).get(name) is True]),
                   "failed": block([t for t in closed if (t.get("soft_checks") or {}).get(name) is False])}
            for name in soft_names
        },
        "limitations": LIMITATIONS.get(segment, _COMMON),
        **({"by_period": _by_period(closed_all, split_date)} if split_date else {}),
        "stacked_signals": sum(1 for t in trades_all if t.get("stacked_all")),
        **({"trend_days": trend_day_summary(trades, split_date)} if segment == "trend_day_proxy" else {}),
        **({"orb15_days": orb15_summary(trades, split_date)} if segment == "orb15_proxy" else {}),
        **({"volume_reclaim": volume_reclaim_summary(trades, split_date)} if segment == "volume_reclaim" else {}),
        **({"triangles": triangles_summary(trades, split_date)} if segment == "triangles" else {}),
        **({"daily_sweep": daily_sweep_summary(trades)} if segment == "daily_sweep" else {}),
        **({"dip_buying": dip_buying_summary(trades)} if segment == "dip_buying" else {}),
        **({"credit_spreads": credit_spreads_summary(trades)} if segment == "credit_spreads" else {}),
        **({"turning_points": turning_points_summary(trades, split_date)} if segment == "turning_points" else {}),
        **({"bottoms_round2": bottoms_round2_summary(trades)} if segment == "bottoms_round2" else {}),
        **({"sweep_older": sweep_older_summary(trades)} if segment == "sweep_older" else {}),
        **({"sweep_2016": sweep_2016_summary(trades)} if segment == "sweep_2016" else {}),
        **({"sweep_score": sweep_score_summary(trades)} if segment == "sweep_score" else {}),
        **({"sweep_bos": sweep_bos_summary(trades)} if segment == "sweep_bos" else {}),
        **({"index_breakout": index_breakout_summary(trades)} if segment == "index_breakout" else {}),
        **({"premium": premium_summary([t for t in closed if not t.get("premium_book")]),
            "option_buying_v2": _v2_summary(closed_all, split_date)} if segment == "nifty_options_proxy" else {}),
        **({"after_costs": after_costs(closed, segment, split_date),
            "sweep_momentum": sweep_momentum_summary(trades_all, split_date),
            "sweep_filters": sweep_filters_summary(trades_all, split_date),
            "sweep_entry_facts": sweep_entry_facts_summary(trades_all, split_date)} if segment == "sweep_proxy" else {}),
        **({"after_costs": after_costs(closed, segment, split_date),
            "selection_gap": selection_gap(closed, segment, split_date)}
           if segment in ("stock_futures_proxy", "index_futures_proxy") else {}),
        **({"early_exit": early_exit_summary(closed, split_date)}
           if any(t.get("no_early_pnl_r") is not None for t in closed) else {}),
        **({"relative_strength": relative_strength_summary(closed, split_date)}
           if any(t.get("rs_rank") for t in closed) else {}),
    }


GAP_TOP_REASONS = 4


def selection_gap(closed: list[dict], segment: str, split_date: str | None) -> dict:
    """Why the trades the system picks differ from every signal (18 Dec 2026). Per setup and
    direction, every closed trackable trade after the batch's round-trip cost, by how far it got:
    shortlisted / valid but not shortlisted (lost the ranking, symbol busy) / valid but below the
    score minimum / not valid, by the first reason (the four commonest per setup, the rest together).
    Before and after the split, so a gap seen on early trades can be checked on later ones."""
    from backend.backtest.batch import COST_KIND, cost_r
    from backend.research.config import cost_bps
    bps = cost_bps(COST_KIND[segment])

    def stage(t: dict) -> str:
        if t.get("shortlisted"):
            return "1 shortlisted"
        if t["decision"] == "passed":
            return "2 valid, not shortlisted"
        if t["decision"] == "below_score":
            return "3 valid, below the score minimum"
        first = (t.get("reject_reason") or "reason not recorded").split("; ")[0]
        return f"4 not valid: {_reason_key(first)[:70]}"

    rows: dict[str, dict[str, list[dict]]] = {}
    for t in closed:
        if t.get("pnl_r") is None or t.get("shadow_setup"):
            continue
        net = {**t, "pnl_r": t["pnl_r"] - (cost_r(t.get("entry"), t.get("stop"), bps) or 0.0),
               "trail_pnl_r": None, "fixed_pnl_r": None, "no_early_pnl_r": None}
        rows.setdefault(f"{t['setup']} {t['direction']}", {}).setdefault(stage(t), []).append(net)
    out = {}
    for setup, stages in sorted(rows.items()):
        invalid = sorted((k for k in stages if k.startswith("4 ")), key=lambda k: -len(stages[k]))
        for k in invalid[GAP_TOP_REASONS:]:
            stages.setdefault("4 not valid: other reasons", []).extend(stages.pop(k))
        for name in sorted(stages):
            mine = stages[name]
            entry = {"all": block(mine)}
            if split_date:
                entry["before"] = block([t for t in mine if t["signal_ts"][:10] < split_date])
                entry["after"] = block([t for t in mine if t["signal_ts"][:10] >= split_date])
            out[f"{setup} | {name[2:]}"] = entry
    return {"bps_per_side": bps, "rows": out}


def early_exit_summary(closed: list[dict], split_date: str | None) -> dict:
    """The same trades with and without the early exit (18 Dec 2026), before costs."""
    def pair(rows: list[dict]) -> dict:
        rows = [t for t in rows if t.get("no_early_pnl_r") is not None and t.get("pnl_r") is not None]
        n = len(rows)
        return {"n": n, "with_avg_r": round(sum(t["pnl_r"] for t in rows) / n, 3) if n else None,
                "without_avg_r": round(sum(t["no_early_pnl_r"] for t in rows) / n, 3) if n else None,
                "closed_early": sum(1 for t in rows if t.get("exit_reason") == "early_exit")}
    groups = {"shortlisted": [t for t in closed if t.get("shortlisted")], "all trackable": closed}
    out = {}
    for name, rows in groups.items():
        out[name] = {"all": pair(rows)}
        if split_date:
            out[name]["before"] = pair([t for t in rows if t["signal_ts"][:10] < split_date])
            out[name]["after"] = pair([t for t in rows if t["signal_ts"][:10] >= split_date])
    return out


def relative_strength_summary(closed: list[dict], split_date: str | None) -> dict:
    """Trades the relative-strength filter kept vs removed (18 Dec 2026), before costs, by direction."""
    def removed(t: dict) -> bool:
        return "relative strength:" in (t.get("reject_reason") or "")
    out = {}
    for d in ("long", "short"):
        mine = [t for t in closed if t.get("rs_rank") is not None and t["direction"] == d and not t.get("shadow_setup")]
        for label, rows in (("kept", [t for t in mine if not removed(t)]), ("removed", [t for t in mine if removed(t)])):
            entry = {"all": block(rows)}
            if split_date:
                entry["before"] = block([t for t in rows if t["signal_ts"][:10] < split_date])
                entry["after"] = block([t for t in rows if t["signal_ts"][:10] >= split_date])
            out[f"{d} | {label} by the filter"] = entry
    return out


def after_costs(closed: list[dict], segment: str, split_date: str | None) -> dict:
    """The shortlisted 1H futures trades with the all-setups batch's round-trip cost taken off (17 Dec 2026):
    the other tables of these segments are before costs, and a small edge there is usually a loss."""
    from backend.backtest.batch import COST_KIND, cost_r
    from backend.research.config import cost_bps
    bps = cost_bps(COST_KIND[segment])
    rows = []
    for t in closed:
        if t.get("shortlisted") and t.get("pnl_r") is not None:
            c = cost_r(t.get("entry"), t.get("stop"), bps) or 0.0
            rows.append({**t, "pnl_r": t["pnl_r"] - c, "trail_pnl_r": None, "fixed_pnl_r": None})
    out = {"All shortlisted": block(rows)}
    if split_date:
        out["Before the split"] = block([t for t in rows if t["signal_ts"][:10] < split_date])
        rows = [t for t in rows if t["signal_ts"][:10] >= split_date]
        out["After the split"] = block(rows)
    setups: dict[str, list[dict]] = {}
    for t in rows:
        setups.setdefault(f"{t['setup']} {t['direction']}", []).append(t)
    for name, mine in sorted(setups.items()):
        out[f"{'After the split' if split_date else 'All'}: {name}"] = block(mine)
    return {"bps_per_side": bps, "groups": out}


def trend_day_summary(trades: list[dict], split_date: str | None) -> dict:
    from backend.backtest.trend_day import day_summary
    return day_summary(trades, split_date)


def run_trend_day(*args, **kw) -> list[dict]:
    """Trend-day futures (16 Dec 2026): ``backend/backtest/trend_day.py``."""
    from backend.backtest.trend_day import run
    return run(*args, **kw)


def orb15_summary(trades: list[dict], split_date: str | None) -> dict:
    from backend.backtest.orb15 import day_summary
    return day_summary(trades, split_date)


def run_orb15(*args, **kw) -> list[dict]:
    """30-minute opening range, 15-minute entries (16 Dec 2026): ``backend/backtest/orb15.py``."""
    from backend.backtest.orb15 import run
    return run(*args, **kw)


def volume_reclaim_summary(trades: list[dict], split_date: str | None) -> dict:
    from backend.backtest.volume_reclaim import reclaim_summary
    return reclaim_summary(trades, split_date)


def run_volume_reclaim(*args, **kw) -> list[dict]:
    """High-volume candle reclaim, daily cash bars (17 Dec 2026): ``backend/backtest/volume_reclaim.py``."""
    from backend.backtest.volume_reclaim import run
    return run(*args, **kw)


def triangles_summary(trades: list[dict], split_date: str | None) -> dict:
    from backend.backtest.triangles import summary
    return summary(trades, split_date)


def sweep_momentum_summary(trades: list[dict], split_date: str | None) -> dict | None:
    from backend.backtest.sweep_momentum import summary
    return summary(trades, split_date)


def sweep_filters_summary(trades: list[dict], split_date: str | None) -> dict | None:
    from backend.backtest.sweep_filters import summary
    return summary(trades, split_date)


def sweep_entry_facts_summary(trades: list[dict], split_date: str | None) -> dict | None:
    from backend.backtest.sweep_entry_facts import summary
    return summary(trades, split_date)


def run_triangles(*args, **kw) -> list[dict]:
    """Ascending / descending triangle breakouts (24 Dec 2026): ``backend/backtest/triangles.py``."""
    from backend.backtest.triangles import run
    return run(*args, **kw)


def daily_sweep_summary(trades: list[dict]) -> dict:
    from backend.backtest.daily_sweep import summary
    return summary(trades)


def run_daily_sweep(*args, **kw) -> list[dict]:
    """The daily sweep a stock makes alone (1 Jan 2027): ``backend/backtest/daily_sweep.py``."""
    from backend.backtest.daily_sweep import run
    return run(*args, **kw)


def dip_buying_summary(trades: list[dict]) -> dict:
    from backend.backtest.dip_buying import summary
    return summary(trades)


def run_dip_buying(*args, **kw) -> list[dict]:
    """Sharp dips bought and sharp rallies sold (2 Jan 2027): ``backend/backtest/dip_buying.py``."""
    from backend.backtest.dip_buying import run
    return run(*args, **kw)


def credit_spreads_summary(trades: list[dict]) -> dict:
    from backend.backtest.credit_spreads import summary
    return summary(trades)


def run_credit_spreads(*args, **kw) -> list[dict]:
    """Bull put and bear call spreads on stock and index options (3 Jan 2027): ``backend/backtest/credit_spreads.py``."""
    from backend.backtest.credit_spreads import run
    return run(*args, **kw)


def turning_points_summary(trades: list[dict], split_date: str | None) -> dict:
    from backend.backtest.turning_points import summary
    return summary(trades, split_date)


def run_turning_points(*args, **kw) -> list[dict]:
    """Tops and bottoms, RSI divergence with / without ADX (23 Dec 2026): ``backend/backtest/turning_points.py``."""
    from backend.backtest.turning_points import run
    return run(*args, **kw)


def bottoms_round2_summary(trades: list[dict]) -> dict:
    from backend.backtest.bottoms_round2 import summary
    return summary(trades)


def run_bottoms_round2(*args, **kw) -> list[dict]:
    """Daily bottoms, round 2, on 2016-2026 (23 Dec 2026): ``backend/backtest/bottoms_round2.py``."""
    from backend.backtest.bottoms_round2 import run
    return run(*args, **kw)


def sweep_older_summary(trades: list[dict]) -> dict:
    from backend.backtest.sweep_older import summary
    return summary(trades)


def run_sweep_older(*args, **kw) -> list[dict]:
    """The liquidity sweep on older prices (31 Dec 2026): ``backend/backtest/sweep_older.py``."""
    from backend.backtest.sweep_older import run
    return run(*args, **kw)


def sweep_2016_summary(trades: list[dict]) -> dict:
    from backend.backtest.sweep_2016 import summary
    return summary(trades)


def run_sweep_2016(*args, **kw) -> list[dict]:
    """The liquidity sweep's last test, on 2016-2021 (31 Dec 2026): ``backend/backtest/sweep_2016.py``."""
    from backend.backtest.sweep_2016 import run
    return run(*args, **kw)


def index_breakout_summary(trades: list[dict]) -> dict:
    from backend.backtest.index_breakout import summary
    return summary(trades)


def run_index_breakout(*args, **kw) -> list[dict]:
    """The 1H index breakout with a closer stop (1 Jan 2027): ``backend/backtest/index_breakout.py``."""
    from backend.backtest.index_breakout import run
    return run(*args, **kw)


def sweep_bos_summary(trades: list[dict]) -> dict:
    from backend.backtest.sweep_bos import summary
    return summary(trades)


def run_sweep_bos(*args, **kw) -> list[dict]:
    """The sweep entered after the break of structure (1 Jan 2027): ``backend/backtest/sweep_bos.py``."""
    from backend.backtest.sweep_bos import run
    return run(*args, **kw)


def sweep_score_summary(trades: list[dict]) -> dict:
    from backend.backtest.sweep_score import summary
    return summary(trades)


def run_sweep_score(*args, **kw) -> list[dict]:
    """Which parts of the sweep's score pick better trades (1 Jan 2027): ``backend/backtest/sweep_score.py``."""
    from backend.backtest.sweep_score import run
    return run(*args, **kw)


def _v2_summary(closed: list[dict], split_date: str | None) -> dict:
    from backend.backtest.option_pullback import summary
    return summary(closed, split_date)


def premium_summary(closed: list[dict]) -> dict:
    """NIFTY option buying: index R next to the real option premium result on the same
    trades (only trades whose ATM option was recorded). Premium R counts decay, IV and the
    real move of the option; ₹ per lot is before costs."""
    priced = [t for t in closed if t.get("premium_r") is not None]

    def side(rows: list[dict]) -> dict:
        if not rows:
            return {"trades": 0}
        n = len(rows)
        return {"trades": n,
                "index_avg_r": round(sum(t["pnl_r"] or 0 for t in rows) / n, 3),
                "premium_avg_r": round(sum(t["premium_r"] for t in rows) / n, 3),
                "premium_win_rate": round(100 * sum(1 for t in rows if t["premium_r"] > 0) / n, 1),
                "premium_inr_per_lot": round(sum(t.get("premium_inr_per_lot") or 0 for t in rows)),
                "avg_premium_move_pct": round(sum(t.get("premium_move_pct") or 0 for t in rows) / n, 1)}
    setups: dict[str, list[dict]] = {}
    for t in priced:
        setups.setdefault(f"{t['setup']} {t['direction']}", []).append(t)
    return {"closed_trades": len(closed), "with_premiums": len(priced),
            "all": side(priced), "by_setup": {k: side(v) for k, v in sorted(setups.items())},
            "note": "Only days whose options were recorded (Premium recording, from 4 Dec 2026) can be priced."}


def _by_period(closed: list[dict], split_date: str) -> dict:
    """Train (signals before ``split_date``) vs test (on/after) for the three headline
    groups and every setup, so one run shows whether a result holds out of sample."""
    out = {}
    for name, rows in (("train", [t for t in closed if t["signal_ts"][:10] < split_date]),
                       ("test", [t for t in closed if t["signal_ts"][:10] >= split_date])):
        setups: dict[str, list[dict]] = {}
        bands: dict[str, list[dict]] = {}
        live = [t for t in rows if not t.get("shadow_setup")]
        for t in rows:
            setups.setdefault(f"{t['setup']} {t['direction']}", []).append(t)
        for t in live:
            bands.setdefault(score_band(t.get("score")), []).append(t)
        out[name] = {
            "groups": {"shortlisted": block([t for t in live if t.get("shortlisted")]),
                       "passed_all_rules": block([t for t in live if t["decision"] == "passed"
                                                  and not t.get("stacked_passed")]),
                       "all_trackable": block(live)},
            "by_setup": {k: block(v) for k, v in sorted(setups.items())},
            "by_score_band": {k: block(v) for k, v in sorted(bands.items())},
        }
    out["split_date"] = split_date
    return out


# --- entry points ------------------------------------------------------------------------

def start_backtest(segment: str, rule_set: str, start: date, end: date, max_symbols: int | None = None,
                   daily_only: bool = False, split_date: date | None = None) -> int:
    if segment not in SEGMENTS:
        raise ValueError(f"segment must be one of {', '.join(SEGMENTS)}")
    sets = available_rule_sets()
    if rule_set not in sets:
        raise ValueError(f"rule set must be one of {', '.join(sorted(sets))}")
    if end < start:
        raise ValueError("end date is before start date")
    if segment == "bottoms_round2":     # fixed dates: say so at once, not after the run started
        from backend.backtest.bottoms_round2 import check_dates, settings as round2_settings
        check_dates(start, end, round2_settings())
    if segment == "daily_sweep":
        from backend.backtest.daily_sweep import settings as daily_sweep_settings
        from backend.backtest.sweep_older import check_dates as check_daily
        check_daily(start, end, daily_sweep_settings())
        if rule_set != "current" or max_symbols:
            raise ValueError("this test runs the current rules on every stock only")
        split_date = date.fromisoformat(daily_sweep_settings()["split"])
    if segment == "dip_buying":
        from backend.backtest.dip_buying import settings as dip_settings
        from backend.backtest.sweep_older import check_dates as check_dips
        check_dips(start, end, dip_settings())
        if rule_set != "current" or max_symbols:
            raise ValueError("this test runs the current rules on every stock only")
        split_date = date.fromisoformat(dip_settings()["split"])
    if segment == "credit_spreads":
        from backend.backtest.credit_spreads import settings as credit_settings
        from backend.backtest.sweep_older import check_dates as check_credit
        check_credit(start, end, credit_settings())
        if rule_set != "current" or max_symbols:
            raise ValueError("this test runs the current rules on every stock only")
        split_date = date.fromisoformat(credit_settings()["split"])
    if segment == "sweep_older":
        from backend.backtest.sweep_older import check_dates as check_older, settings as older_settings
        check_older(start, end, older_settings())
        split_date = date.fromisoformat(older_settings()["split"])
    if segment == "sweep_2016":
        from backend.backtest.sweep_2016 import settings as settings_2016
        from backend.backtest.sweep_older import check_dates as check_2016
        check_2016(start, end, settings_2016())
        if rule_set != "current" or max_symbols:
            raise ValueError("this test runs the current rules on every stock only")
        split_date = date.fromisoformat(settings_2016()["split"])
    if segment == "sweep_score":
        from backend.backtest.sweep_older import check_dates as check_score
        from backend.backtest.sweep_score import settings as score_settings
        check_score(start, end, score_settings())
        if rule_set != "current" or max_symbols:
            raise ValueError("this test runs the current rules on every stock only")
        split_date = date.fromisoformat(score_settings()["split"])
    if segment == "index_breakout":
        from backend.backtest.index_breakout import settings as breakout_settings
        from backend.backtest.sweep_older import check_dates as check_breakout
        check_breakout(start, end, breakout_settings())
        if rule_set != "current" or max_symbols:
            raise ValueError("this test runs the current rules on both indices only")
        split_date = date.fromisoformat(breakout_settings()["split"])
    if segment == "sweep_bos":
        from backend.backtest.sweep_bos import settings as bos_settings
        from backend.backtest.sweep_older import check_dates as check_bos
        check_bos(start, end, bos_settings())
        if rule_set != "current" or max_symbols:
            raise ValueError("this test runs the current rules on every stock only")
        split_date = date.fromisoformat(bos_settings()["split"])
    if split_date and not (start < split_date <= end):
        raise ValueError("split date must be after the start date and on/before the end date")
    if _run_lock.locked():
        raise RuntimeError("a backtest is already running")
    run_id = create_run(segment, rule_set, start, end, daily_only, split_date)
    threading.Thread(target=_run_safely, args=(run_id, segment, sets[rule_set], start, end, max_symbols, daily_only,
                                               split_date),
                     daemon=True, name=f"backtest-{run_id}").start()
    return run_id


def create_run(segment: str, rule_set: str, start: date, end: date, daily_only: bool = False,
               split_date: date | None = None) -> int:
    """Insert a 'running' run row (``start_backtest`` and the all-setups batch)."""
    ensure_tables()
    with use_config(available_rule_sets()[rule_set]):
        version = get_config().rule_version
    with get_db() as conn:
        return conn.execute(
            """INSERT INTO rule_backtests (segment, rule_set, rule_version, start_date, end_date, status, progress,
                                          options)
               VALUES (?, ?, ?, ?, ?, 'running', 'starting', ?)""",
            (segment, rule_set, version, start.isoformat(), end.isoformat(),
             json.dumps({"daily_only": daily_only,
                         "split_date": split_date.isoformat() if split_date else None}))).lastrowid


def _run_safely(*args) -> None:
    try:
        run_backtest(*args)
    except Exception:
        pass  # already recorded on the run row


def run_backtest(run_id: int, segment: str, config_file, start: date, end: date,
                 max_symbols: int | None = None, daily_only: bool = False, split_date: date | None = None) -> dict:
    """Run synchronously (the API runs it in a thread). Returns the summary."""
    with _run_lock, use_config(config_file):
        try:
            nifty_inst = spot_instrument("NIFTY")
            nifty = get_candles(nifty_inst["instrument_token"], "day", limit=5000) if nifty_inst else []
            if len(nifty) < 300:
                raise RuntimeError("not enough NIFTY daily history; run the history download first")
            if segment == "nifty_options_proxy":
                symbols = [{"symbol": "NIFTY", "spot_token": inst["instrument_token"]}
                           for inst in [spot_instrument("NIFTY")] if inst]
            elif segment in ("index_futures_proxy", "index_breakout"):
                symbols = [{"symbol": name, "spot_token": inst["instrument_token"]}
                           for name in ("NIFTY", "BANKNIFTY") if (inst := spot_instrument(name))]
            elif segment in CASH_BACKTESTS:     # F&O + the NIFTY 500 (26 Nov 2026), like the live cash scans
                from backend.marketdata.cash_universe import cash_universe
                symbols = [s for s in cash_universe() if s.get("spot_token")]
            else:
                symbols = [s for s in fno_universe() if s.get("spot_token")]
            symbols = symbols[:max_symbols] if max_symbols else symbols
            if not symbols:
                raise RuntimeError("no instruments to test; run the history download first")
            runner = {"cash_swing": run_cash_swing, "cup_handle": run_cup_handle, "wolfe": run_wolfe, "orb_proxy": run_orb,
                      "cash_reversal": run_cash_reversal, "vcp": run_vcp,
                      "stock_futures_proxy": run_futures_proxy, "index_futures_proxy": run_index_futures,
                      "nifty_options_proxy": run_nifty_options, "nr7_proxy": run_nr7,
                      "rsi_fade_proxy": run_rsi_fade, "high52": run_high52, "fhm_proxy": run_fhm,
                      "sweep_proxy": run_sweep, "sweep_older": run_sweep_older, "sweep_2016": run_sweep_2016,
                      "sweep_score": run_sweep_score,
                      "sweep_bos": run_sweep_bos,
                      "index_breakout": run_index_breakout,
                      "trend_day_proxy": run_trend_day, "orb15_proxy": run_orb15,
                      "volume_reclaim": run_volume_reclaim, "turning_points": run_turning_points,
                      "bottoms_round2": run_bottoms_round2, "daily_sweep": run_daily_sweep, "dip_buying": run_dip_buying, "credit_spreads": run_credit_spreads, "triangles": run_triangles,
                      "winner_dip": run_winner_dip, "lowvol_mom": run_lowvol_mom,
                      "sector_leaders": run_sector_leaders}[segment]
            funnel = Funnel()
            trades = runner(start, end, symbols, nifty, lambda msg: _update(run_id, progress=msg),
                            daily_only=daily_only, funnel=funnel)
            cfg = get_config()
            stacking = None
            if cfg.global_.limits.one_open_trade_per_instrument:
                block_name, scan_key = _SHORTLIST[segment]
                per_scan = (cup_handle_settings()["shortlist"] if segment == "cup_handle"
                            else _nr7_settings()["shortlist_size"] if segment == "nr7_proxy"
                            # shadow RSI fade: every trigger counts (one open trade per stock per variant)
                            else RSI_FADE_PER_SCAN if segment in ("rsi_fade_proxy", "fhm_proxy", "sweep_proxy", "sweep_older", "sweep_2016", "sweep_score", "sweep_bos", "index_breakout", "trend_day_proxy",
                                                                  "orb15_proxy", "volume_reclaim", "turning_points",
                                                                  "bottoms_round2", "daily_sweep", "dip_buying", "credit_spreads", "triangles")
                            # every NIFTY option signal is a trade (one book per setup); the option
                            # block has no shortlist size, which made the batch headline 0 (4 Dec 2026)
                            else max(1, len(_nifty_option_setups())) if segment == "nifty_options_proxy"
                            else instrument_or_live(block_name).shortlist_per_scan)
                stacking = apply_position_books(trades, per_scan, scan_key)
            summary = summarize(trades, segment, split_date.isoformat() if split_date else None)
            if segment == "volume_reclaim":     # its own exit, from config/research.yaml
                from backend.backtest.volume_reclaim import settings as reclaim_settings
                exit_mode = reclaim_settings()["exit"].get("mode", "fixed")
            elif segment in ("turning_points", "bottoms_round2", "daily_sweep", "dip_buying", "credit_spreads"):
                exit_mode = "fixed"
            else:
                exit_mode = exit_rule_for(SEGMENT_INSTRUMENT.get(segment, segment))["mode"]
            summary.update({"symbols": len(symbols), "rule_version": get_config().rule_version,
                            "one_open_trade_per_instrument": stacking is not None, "stacking": stacking,
                            "daily_only": daily_only, "funnel": funnel.as_dict(),
                            "exit_mode": exit_mode})
            _update(run_id, status="done", progress="done", summary=summary, trades=trades)
            return summary
        except Exception as exc:
            _update(run_id, status="error", progress=f"{type(exc).__name__}: {exc}"[:300])
            raise


def cup_handle_settings() -> dict:
    from backend.signals import cup_handle
    return cup_handle.settings()


def compare(run_ids: list[int]) -> dict:
    """Side-by-side headline numbers for runs over the same segment and dates."""
    runs = [get_run(i) for i in run_ids]
    runs = [r for r in runs if r and r["status"] == "done"]
    keys = {(r["segment"], r["start_date"], r["end_date"]) for r in runs}
    rows = []
    for r in runs:
        s = r["summary"] or {}
        rows.append({"id": r["id"], "rule_set": r["rule_set"], "rule_version": r["rule_version"],
                     "groups": s.get("groups"), "by_setup": s.get("by_setup"), "trades": s.get("trades")})
    return {"comparable": len(keys) <= 1, "runs": rows}
