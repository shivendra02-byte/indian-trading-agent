"""Market data jobs: morning instrument refresh and candle sync.

The scheduler (next step) calls these at fixed times; the API can also trigger
them by hand. Both respect the system pause switch and need today's Kite login.
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import date, datetime
from typing import Callable

from backend.brokers.kite import KiteAuthExpired, KiteConfigError, _is_auth_error, get_authenticated_client
from backend.db import get_db
from backend.marketdata.candles import sync_candles
from backend.marketdata.instruments import (
    active_future, fno_universe, refresh_ban_list, refresh_instruments, spot_instrument,
)
from backend.marketdata.store import MCX_UNDERLYINGS, SCANNED_INDICES, ensure_marketdata_tables
from backend.system_state import is_paused
from tradingagents.utils.market_calendar import IST, MCX, NSE

log = logging.getLogger(__name__)
_job_lock = threading.Lock()


def _now() -> datetime:
    return datetime.now(IST).replace(tzinfo=None)


def build_sync_plan(today: date | None = None) -> list[dict]:
    """Every (instrument, interval) the scanner needs, with backfill depth.

    Stocks: spot 1h (4H is resampled) + daily; the ORB stocks' active future
    also 10-minute with OI. Indices: spot 1h, daily and
    10m (for options), plus the active future's 1h with OI. MCX: active mini
    future 1h with OI, and continuous daily for long-range context.
    """
    plan: list[dict] = []

    def add(label, row, interval, exchange, lookback, continuous=False, oi=False):
        if row:
            plan.append({
                "label": label, "token": row["instrument_token"], "interval": interval,
                "exchange": exchange, "lookback_days": lookback,
                "continuous": continuous, "oi": oi,
            })

    for stock in fno_universe(today):
        if stock["spot_token"]:
            row = {"instrument_token": stock["spot_token"]}
            add(stock["symbol"], row, "60minute", NSE, 120)
            add(stock["symbol"], row, "day", NSE, 400)
        if stock["future_token"]:  # traded contract for the 1h futures scan, with OI
            add(f"{stock['symbol']} FUT", {"instrument_token": stock["future_token"]}, "60minute", NSE, 60, oi=True)
    try:  # NIFTY 500 stocks outside F&O: daily bars only, for the cash strategies (26 Nov 2026)
        from backend.marketdata.cash_universe import cash_universe
        for stock in cash_universe(today):
            if not stock["fno"] and stock["spot_token"]:
                add(stock["symbol"], {"instrument_token": stock["spot_token"]}, "day", NSE, 400)
    except Exception:  # never let the NIFTY 500 list break the main sync plan
        pass
    try:  # ORB: 10-minute bars (with OI) of the most liquid stocks' active futures
        from backend.signals.orb import orb_universe, settings as orb_settings
        if orb_settings()["enabled"]:
            for stock in orb_universe(today or date.today()):
                add(f"{stock['symbol']} FUT 10m", stock["contract"], "10minute", NSE, 35, oi=True)
    except Exception:  # never let the ORB list break the main sync plan
        pass
    for name in SCANNED_INDICES:
        spot = spot_instrument(name)
        add(name, spot, "60minute", NSE, 120)
        add(name, spot, "day", NSE, 400)
        add(name, spot, "10minute", NSE, 30)
        fut = active_future(name, today=today)
        add(f"{name} FUT", fut, "60minute", NSE, 60, oi=True)
        add(f"{name} FUT 10m", fut, "10minute", NSE, 10)   # first-half-hour momentum entries/exits (7 Dec 2026)
    for name in MCX_UNDERLYINGS:
        fut = active_future(name, segment="MCX-FUT", today=today)
        add(f"{name} FUT", fut, "60minute", MCX, 90, oi=True)
        add(f"{name} FUT", fut, "day", MCX, 400, continuous=True)
    try:  # 15 Dec 2026: continuous daily of the research-only MCX markets (trend portfolio)
        from backend.research.data import RESEARCH_MCX_EXTRA
        for name in RESEARCH_MCX_EXTRA:
            add(f"{name} FUT", active_future(name, segment="MCX-FUT", today=today), "day", MCX, 400, continuous=True)
    except Exception:  # never let it break the main sync plan
        pass
    try:  # NIFTY option buying: index 5-minute bars + the options of pending/open signals
        from backend.signals.nifty_options import open_option_contracts, settings as opt_settings
        if opt_settings()["enabled"]:
            add(f"{opt_settings()['underlying']} 5m", spot_instrument(opt_settings()["underlying"]), "5minute", NSE, 20)
            # 21 Dec 2026: the index future's 5-minute bars + volume (VWAP and volume of the pullback books)
            if (opt_settings().get("pullback") or {}).get("enabled"):
                add(f"{opt_settings()['underlying']} FUT 5m", active_future(opt_settings()["underlying"], today=today),
                    "5minute", NSE, 30, oi=True)
            for o in open_option_contracts():
                add(f"{o['tradingsymbol']} 5m", o, "5minute", NSE, 3)
    except Exception:  # never let it break the main sync plan
        pass
    try:  # option spreads (intraday): 15-minute bars of the indices whose trend picks the spreads
        from backend.options.spreads import intraday_on, trend_sources
        if intraday_on():
            for name in trend_sources():
                add(f"{name} 15m", spot_instrument(name), "15minute", NSE, 20)
    except Exception:  # never let it break the main sync plan
        pass
    try:  # option spreads (4 Dec 2026): SENSEX daily bars so SENSEX gets its own regime (was NIFTY's)
        from backend.options.spreads import settings as spread_settings
        if spread_settings()["enabled"]:
            have = {(p["token"], p["interval"]) for p in plan}
            for name in spread_settings()["symbols"]:
                inst = spot_instrument(name)
                if inst and (inst["instrument_token"], "day") not in have:
                    add(name, inst, "day", NSE, 400)
    except Exception:  # never let it break the main sync plan
        pass
    try:  # shadow v2 spreads (4 Dec 2026): 15-minute bars, plus 5-minute for the 1H-regime variant
        from backend.options import spread_v2
        if spread_v2.enabled():
            have = {(p["token"], p["interval"]) for p in plan}
            for name in spread_v2.trend_sources():
                inst = spot_instrument(name)
                if inst and (inst["instrument_token"], "15minute") not in have:
                    add(f"{name} 15m", inst, "15minute", NSE, 20)
                if inst and spread_v2.needs_5m() and (inst["instrument_token"], "5minute") not in have:
                    add(f"{name} 5m", inst, "5minute", NSE, 20)
    except Exception:  # never let it break the main sync plan
        pass
    try:  # sector leaders (9 Dec 2026): daily bars of every sector / size-gate index in the YAML
        from backend.signals.sector_leaders import settings as sl_settings
        if sl_settings()["enabled"]:
            from backend.marketdata.sectors import index_tokens
            have = {(p["token"], p["interval"]) for p in plan}
            for name, token in index_tokens():
                if (token, "day") not in have:
                    add(name, {"instrument_token": token}, "day", NSE, 400)
    except Exception:  # never let it break the main sync plan
        pass
    try:  # your own trades: keep their contract's bars current (any expiry, any interval they trail on)
        from backend.my_trades import open_contracts
        have = {(p["token"], p["interval"]) for p in plan}
        for t in open_contracts():
            if (t["instrument_token"], t["interval"]) not in have:
                add(f"{t['contract']} (my trade)", t, t["interval"], MCX if t["exchange"] == "MCX" else NSE, 30)
    except Exception:  # never let it break the main sync plan
        pass
    try:  # 17 Dec 2026: the system's own open futures trades, on the contract they were opened on.
        # The active future rolls 3 trading days before expiry; the old contract lost its prices.
        from backend.marketdata.open_trades import contracts as open_trade_contracts
        have = {(p["token"], p["interval"]) for p in plan}
        for t in open_trade_contracts(today or _now().date()):
            if (t["token"], t["interval"]) not in have:
                add(f"{t['contract']} (open trade)", {"instrument_token": t["token"]}, t["interval"],
                    t["exchange"], 30, oi=True)
    except Exception:  # never let it break the main sync plan
        log.exception("open trades' contracts could not be added to the sync plan")
    return plan


def _record(job: str, started: datetime, status: str, detail: dict) -> None:
    with get_db() as conn:
        conn.execute(
            "INSERT INTO marketdata_runs (job, started_at, finished_at, status, detail) VALUES (?, ?, ?, ?, ?)",
            (job, started.isoformat(timespec="seconds"), _now().isoformat(timespec="seconds"),
             status, json.dumps(detail)[:4000]),
        )


def _run(job: str, body: Callable[[object], dict], client=None) -> dict:
    ensure_marketdata_tables()
    started = _now()
    if is_paused():
        result = {"status": "skipped", "reason": "paused"}
        _record(job, started, "skipped", result)
        return result
    if not _job_lock.acquire(blocking=False):
        return {"status": "busy", "reason": "another market data job is running"}
    try:
        client = client or get_authenticated_client()
        detail = body(client)
        status = "error" if detail.get("errors") else "ok"
        _record(job, started, status, detail)
        return {"status": status, **detail}
    except (KiteConfigError, KiteAuthExpired) as exc:
        result = {"status": "error", "reason": str(exc)}
        _record(job, started, "error", result)
        return result
    finally:
        _job_lock.release()


def morning_refresh(client=None) -> dict:
    """NIFTY 500 list (monthly) + surveillance list + instrument master + F&O ban list + results
    dates. Run before 09:15 on trading days."""
    def body(c):
        try:   # before the master, so the NIFTY 500 equities are kept in it (26 Nov 2026)
            from backend.marketdata.cash_universe import refresh_nifty500, refresh_surveillance
            n500 = refresh_nifty500()
            surv = refresh_surveillance()
        except Exception as exc:  # never block the morning refresh
            n500 = surv = {"status": "error", "error": type(exc).__name__}
        try:   # Midcap 100 / Smallcap 100 member lists for the sector-leaders size gates (9 Dec 2026)
            from backend.marketdata.sectors import refresh_size_lists
            size_lists = {k: v.get("status") for k, v in refresh_size_lists().items()}
        except Exception as exc:  # never block the morning refresh
            size_lists = {"error": type(exc).__name__}
        try:   # NIFTY 200 list for the book strategies (28 Dec 2026)
            from backend.books.universe import refresh as refresh_nifty200
            nifty200 = refresh_nifty200().get("status")
        except Exception as exc:  # never block the morning refresh
            nifty200 = f"error: {type(exc).__name__}"
        size_lists["NIFTY 200"] = nifty200
        summary = refresh_instruments(c)
        ban = refresh_ban_list()
        try:
            from backend.marketdata.instruments import fno_stock_names
            from backend.signals.events import refresh_results
            results = refresh_results(fno_stock_names())
        except Exception as exc:  # results dates are re-checked later; never block the refresh
            results = {"error": type(exc).__name__}
        try:
            repaired = repair_continuous(c)
        except Exception as exc:     # never block the morning refresh
            repaired = {"error": type(exc).__name__}
        try:   # the long history the trend books need, on the contract traded now (29 Dec 2026)
            from backend.research.data import extend_after_roll
            long_daily = extend_after_roll(c)
        except Exception as exc:     # never block the morning refresh
            long_daily = {"error": type(exc).__name__}
        return {"instruments": summary, "ban_list": {k: v for k, v in ban.items() if k != "symbols"},
                "results_dates": results, "continuous_daily": repaired, "nifty500": n500, "surveillance": surv,
                "size_lists": size_lists, "long_daily": long_daily}
    return _run("morning_refresh", body, client)


_REPAIRED: dict[int, date] = {}      # token → day a full re-download was last tried


def _min_daily_bars() -> int:
    try:
        from backend.decision.config import get_config
        return get_config().global_.regime.min_daily_bars
    except Exception:
        return 200


def repair_continuous(c, exchanges: tuple[str, ...] | None = None, now: datetime | None = None,
                      force: bool = False) -> list[dict]:
    """Continuous daily series (MCX minis) with fewer bars than the regime needs are
    downloaded again over the whole lookback (24 Nov 2026: every MCX contract was
    rejected with "only N daily bars" because its daily history had come back short).
    Tried once per token per day unless ``force``. Returns one row per series checked."""
    from backend.marketdata.candles import count_stored
    need, today = _min_daily_bars(), (now or _now()).date()
    out = []
    for item in build_sync_plan():
        if not item["continuous"] or (exchanges and item["exchange"] not in exchanges):
            continue
        before = count_stored(item["token"], item["interval"])
        row = {"label": item["label"], "token": item["token"], "before": before, "after": before, "need": need}
        if before < need and (force or _REPAIRED.get(item["token"]) != today):
            _REPAIRED[item["token"]] = today
            sync_candles(c, item["token"], item["interval"], item["exchange"], item["lookback_days"],
                         now=now, continuous=True, oi=item["oi"], full=True)
            row["after"] = count_stored(item["token"], item["interval"])
            row["repaired"] = True
        out.append(row)
    return out


def repair_continuous_job(client=None, exchanges: tuple[str, ...] | None = None, force: bool = False) -> dict:
    return _run("repair_daily", lambda c: {"series": repair_continuous(c, exchanges, force=force)}, client)


_SECTOR_TRIED: dict[str, date] = {}   # what sector_index_data() last tried, per day


def sector_index_data(c, now: datetime | None = None, force: bool = False) -> dict:
    """Sector leaders (9 Dec 2026): make sure every sector / size-gate index of the YAML is in the
    instrument master and has enough daily bars for the regime. The first deploy showed every index
    but NIFTY BANK as "not in the Kite instrument list" because the master was downloaded before the
    change that keeps all NSE indices; their daily bars would only arrive with the evening sync.
    Re-downloads the master when names are missing (once a day unless ``force``), then the daily
    history of each index with too few bars (once per index per day unless ``force``)."""
    from backend.marketdata import sectors
    from backend.marketdata.candles import count_stored
    today, need = (now or _now()).date(), _min_daily_bars()
    out: dict = {"instruments": None, "indices": []}
    missing = sectors.resolve()["missing"]
    if missing and (force or _SECTOR_TRIED.get("master") != today):
        _SECTOR_TRIED["master"] = today
        out["instruments"] = refresh_instruments(c)
        missing = sectors.resolve()["missing"]
    out["missing"] = missing
    for name, token in sectors.index_tokens():
        before = count_stored(token, "day")
        row = {"index": name, "before": before, "after": before}
        key = f"day:{token}"
        if before < need and (force or _SECTOR_TRIED.get(key) != today):
            _SECTOR_TRIED[key] = today
            try:
                sync_candles(c, token, "day", NSE, 400, now=now, full=True)
            except Exception as exc:  # one index never stops the rest
                if _is_auth_error(exc):
                    raise
                row["error"] = type(exc).__name__
            row["after"] = count_stored(token, "day")
        out["indices"].append(row)
    out["short"] = [r["index"] for r in out["indices"] if r["after"] < need]
    return out


def sector_index_data_job(client=None, force: bool = False) -> dict:
    return _run("sector_index_data", lambda c: sector_index_data(c, force=force), client)


def _naive(now: datetime) -> datetime:
    from backend.marketdata.candles import _naive_ist
    return _naive_ist(now)


def _nse_stocks() -> dict[int, str]:
    """Spot token -> symbol of every NSE share in the instrument master (no indices, no futures)."""
    from backend.db import get_db
    with get_db() as conn:
        return {r[0]: r[1] for r in conn.execute(
            "SELECT instrument_token, tradingsymbol FROM instruments WHERE exchange = 'NSE' AND segment = 'NSE'")}


def candle_sync(client=None, intervals: tuple[str, ...] | None = None,
                exchanges: tuple[str, ...] | None = None, now: datetime | None = None) -> dict:
    """Bring stored candles up to date for the whole sync plan."""
    def body(c):
        saved, errors, done = 0, [], 0
        stocks = _nse_stocks()
        synced: dict[int, str] = {}
        for item in build_sync_plan():
            if intervals and item["interval"] not in intervals:
                continue
            if exchanges and item["exchange"] not in exchanges:
                continue
            try:
                full = False
                if item["continuous"]:
                    from backend.marketdata.candles import count_stored
                    today = (now or _now()).date()
                    if count_stored(item["token"], item["interval"]) < _min_daily_bars() and \
                            _REPAIRED.get(item["token"]) != today:
                        _REPAIRED[item["token"]] = today
                        full = True
                saved += sync_candles(
                    c, item["token"], item["interval"], item["exchange"], item["lookback_days"],
                    now=now, continuous=item["continuous"], oi=item["oi"], full=full,
                )
                done += 1
                if item["interval"] in ("60minute", "day") and item["token"] in stocks:
                    synced[item["token"]] = stocks[item["token"]]
            except Exception as exc:
                if _is_auth_error(exc):
                    raise KiteAuthExpired("Kite session expired. Please connect Kite again.") from exc
                errors.append(f"{item['label']} {item['interval']}: {type(exc).__name__}")
                if len(errors) >= 20:
                    break
        out = {"series_synced": done, "candles_saved": saved, "errors": errors}
        if synced:      # 31 Dec 2026: old bars after a split or bonus
            from backend.marketdata import splits
            try:
                found = splits.check(c, [(sym, tok) for tok, sym in synced.items()], _naive(now or _now()))
                if found["adjusted"] or found["checking"] or found["left"]:
                    out["splits"] = found
            except Exception as exc:        # the bars are in: a failed check never fails the sync
                if _is_auth_error(exc):
                    raise KiteAuthExpired("Kite session expired. Please connect Kite again.") from exc
                log.exception("split / bonus check failed")
                out["splits"] = {"error": type(exc).__name__}
        return out
    return _run("candle_sync", body, client)


def recent_runs(limit: int = 10) -> list[dict]:
    ensure_marketdata_tables()
    with get_db() as conn:
        rows = conn.execute(
            "SELECT job, started_at, finished_at, status, detail FROM marketdata_runs ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    out = []
    for r in rows:
        item = dict(r)
        try:
            item["detail"] = json.loads(item["detail"] or "{}")
        except ValueError:
            pass
        out.append(item)
    return out


def history_backfill(client=None) -> dict:
    """Download older daily/hourly spot history for backtests (Backtest page button)."""
    from backend.backtest.data import backfill_for_backtests
    from backend.marketdata.instruments import fno_universe

    def body(c):
        refreshed = None
        if not fno_universe():  # first run (e.g. a weekend before any morning refresh)
            refreshed = refresh_instruments(c)
        return {**backfill_for_backtests(c), "instruments_refreshed": refreshed}
    return _run("history_backfill", body, client)


def older_daily_history(client=None) -> dict:
    """Daily prices from 2015 for the F&O stocks and NIFTY, in their own store (daily bottoms, round 2)."""
    from backend.backtest.data import download_older_daily
    from backend.marketdata.instruments import fno_universe

    def body(c):
        if not fno_universe():
            refresh_instruments(c)
        return download_older_daily(c)
    return _run("older_daily_history", body, client)


def index_hourly_history(client=None) -> dict:
    """1H and daily prices of NIFTY and BANKNIFTY from 2015, in their own store (the index breakout test, 1 Jan 2027)."""
    from backend.backtest.data import download_index_hourly
    return _run("index_hourly_history", download_index_hourly, client)


def older_hourly_history(client=None, test: str = "sweep_older") -> dict:
    """1H prices from before December 2025 for the F&O stocks, in their own store (the sweep on older prices)."""
    from backend.backtest.data import download_older_hourly
    from backend.marketdata.instruments import fno_universe

    def body(c):
        if not fno_universe():
            refresh_instruments(c)
        return download_older_hourly(c, test=test)
    return _run("older_hourly_history", body, client)
