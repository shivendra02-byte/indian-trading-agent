"""History backfill for backtests: extends stored candles backwards in time.

The live sync only moves forward from the last stored bar. Backtests need
older bars, so this fetches [start, first stored bar) per series, in chunks
within Kite's per-request limits, and stores them in the same candles table.
"""

from __future__ import annotations

import logging
import time as _time
from datetime import datetime, timedelta
from typing import Callable

from backend.db import get_db
from backend.marketdata.candles import INTERVALS, REQUEST_GAP_SECONDS, _naive_ist, completed, save_candles, sync_candles
from backend.marketdata.instruments import fno_universe, spot_instrument
from tradingagents.utils.market_calendar import IST, NSE

log = logging.getLogger(__name__)

HISTORY_DAILY_YEARS = 3
HISTORY_HOURLY_MONTHS = 12
HISTORY_10MIN_MONTHS = 24        # trend-day backtest: the most liquid stocks + NIFTY / BANKNIFTY

# Live progress of the history download, read by GET /api/rule-backtests/history.
PROGRESS: dict = {"status": "idle"}


def _set_progress(**fields) -> None:
    PROGRESS.update(fields)


def progress_snapshot() -> dict:
    """Progress with elapsed time and a rough time left."""
    out = dict(PROGRESS)
    started = out.get("started_at")
    if started and out.get("status") == "running":
        elapsed = (datetime.now(IST).replace(tzinfo=None) - datetime.fromisoformat(started)).total_seconds()
        out["elapsed_s"] = int(elapsed)
        done, total = out.get("done") or 0, out.get("total") or 0
        out["eta_s"] = int(elapsed / done * (total - done)) if done and total else None
    return out


def first_stored(token: int, interval: str) -> datetime | None:
    with get_db() as conn:
        row = conn.execute("SELECT MIN(ts) AS ts FROM candles WHERE instrument_token = ? AND interval = ?",
                           (int(token), interval)).fetchone()
    return datetime.fromisoformat(row["ts"]) if row and row["ts"] else None


def backfill_series(client, token: int, interval: str, start: datetime, now: datetime | None = None,
                    sleep: Callable[[float], None] = _time.sleep) -> int:
    now = _naive_ist(now or datetime.now(IST))
    end = first_stored(token, interval) or now
    if start >= end:
        return 0
    chunk = timedelta(days=INTERVALS[interval][1])
    saved, cursor = 0, start
    while cursor < end:
        stop = min(cursor + chunk, end)
        rows = client.historical_data(token, cursor, stop, interval, continuous=False, oi=False)
        saved += save_candles(token, interval, completed(rows or [], interval, NSE, now))
        cursor = stop
        sleep(REQUEST_GAP_SECONDS)
    return saved


def backfill_for_backtests(client, daily_years: float = HISTORY_DAILY_YEARS,
                           hourly_months: int = HISTORY_HOURLY_MONTHS,
                           progress: Callable[[str], None] | None = None) -> dict:
    """Daily and hourly spot history for every F&O stock and NIFTY; daily only for the NIFTY 500
    stocks outside F&O (cash backtests).

    Daily: ``daily_years`` (the first ~300 sessions are indicator warm-up).
    Hourly: ``hourly_months``. 10-minute: 24 months for the ORB stocks and NIFTY
    (the most liquid stocks by today's turnover). About 2 requests per series per year at 3/s;
    ~200 series take roughly 5-10 minutes the first time, seconds afterwards."""
    now = _naive_ist(datetime.now(IST))
    daily_start = now - timedelta(days=int(daily_years * 365))
    hourly_start = now - timedelta(days=hourly_months * 31)
    tokens = []
    for index in ("NIFTY", "BANKNIFTY"):          # BANKNIFTY for the index futures backtest
        inst = spot_instrument(index)
        if inst:
            tokens.append((index, inst["instrument_token"]))
    tokens += [(s["symbol"], s["spot_token"]) for s in fno_universe() if s["spot_token"]]
    daily_only = set()
    try:   # NIFTY 500 stocks outside F&O: daily history only, for the cash backtests (26 Nov 2026)
        from backend.marketdata.cash_universe import cash_universe
        extra = [(s["symbol"], s["spot_token"]) for s in cash_universe() if not s["fno"] and s["spot_token"]]
        tokens += extra
        daily_only = {t for _, t in extra}
    except Exception:
        pass
    try:   # sector / size-gate indices for the sector-leaders backtest (9 Dec 2026): daily only
        from backend.marketdata.sectors import index_tokens
        have = {t for _, t in tokens}
        idx = [(n, t) for n, t in index_tokens() if t not in have]
        tokens += idx
        daily_only |= {t for _, t in idx}
    except Exception:
        pass
    ten_min = set()
    try:
        from backend.signals.orb import liquid_universe, settings as orb_settings
        if orb_settings()["enabled"]:   # 7 Dec 2026: the whole stocks-in-play candidate pool
            oc = orb_settings()
            pool = oc["candidate_pool"] if oc["ranking"] == "relative_volume" else oc["universe_size"]
            ten_min = {s["spot_token"] for s in liquid_universe(now.date(), pool)}
            for index in ("NIFTY", "BANKNIFTY"):   # BANKNIFTY: first-half-hour momentum backtest
                inst = spot_instrument(index)
                if inst:
                    ten_min.add(inst["instrument_token"])
    except Exception:
        pass
    try:   # 16 Dec 2026: the trend-day backtest (ORB is retired, so it no longer keeps these)
        from backend.backtest.trend_day import settings as trend_day_settings
        from backend.signals.orb import liquid_universe
        tc = trend_day_settings()
        if tc["history_enabled"]:
            ten_min |= {s["spot_token"] for s in liquid_universe(now.date(), tc["candidate_pool"])}
            ten_min |= {inst["instrument_token"] for index in ("NIFTY", "BANKNIFTY")
                        if (inst := spot_instrument(index))}
    except Exception:
        log.exception("10-minute history for the trend-day backtest was skipped")
    fifteen_min = set()
    try:   # 16 Dec 2026: the opening-range backtest with 15-minute entries
        from backend.backtest.orb15 import INDICES, settings as orb15_settings
        from backend.signals.orb import liquid_universe
        fc = orb15_settings()
        if fc["history_enabled"]:
            fifteen_min |= {s["spot_token"] for s in liquid_universe(now.date(), fc["history_pool"])}
            fifteen_min |= {inst["instrument_token"] for index in INDICES if (inst := spot_instrument(index))}
    except Exception:
        log.exception("15-minute history for the opening-range backtest was skipped")
    five_min = set()
    try:  # NIFTY option buying: 5-minute index history (same depth as the 10-minute history)
        from backend.signals.nifty_options import settings as opt_settings
        if opt_settings()["enabled"]:
            inst = spot_instrument(opt_settings()["underlying"])
            if inst:
                five_min.add(inst["instrument_token"])
    except Exception:
        pass
    ten_min_start = now - timedelta(days=HISTORY_10MIN_MONTHS * 31)
    saved, errors = 0, []
    _set_progress(status="running", started_at=now.isoformat(timespec="seconds"), finished_at=None,
                  done=0, total=len(tokens), current=None, candles_saved=0, errors=[], message=None)
    try:
        for i, (name, token) in enumerate(tokens, 1):
            _set_progress(current=name)
            try:
                saved += backfill_series(client, token, "day", daily_start, now)
                if token not in daily_only:
                    saved += backfill_series(client, token, "60minute", hourly_start, now)
                if token in ten_min:
                    saved += backfill_series(client, token, "10minute", ten_min_start, now)
                    # nothing live keeps the stocks' 10-minute bars current any more: fill up to now
                    saved += sync_candles(client, token, "10minute", NSE, HISTORY_10MIN_MONTHS * 31, now=now)
                if token in fifteen_min:
                    saved += backfill_series(client, token, "15minute", ten_min_start, now)
                    saved += sync_candles(client, token, "15minute", NSE, HISTORY_10MIN_MONTHS * 31, now=now)
                if token in five_min:
                    saved += backfill_series(client, token, "5minute", ten_min_start, now)
            except Exception as exc:
                from backend.brokers.kite import KiteAuthExpired, _is_auth_error
                if _is_auth_error(exc):
                    raise KiteAuthExpired("Kite session expired. Please connect Kite again.") from exc
                errors.append(f"{name}: {type(exc).__name__}")
            _set_progress(done=i, candles_saved=saved, errors=errors[-20:])
            if progress:
                progress(f"history {i}/{len(tokens)}")
    except Exception as exc:
        _set_progress(status="error", message=str(exc)[:200],
                      finished_at=datetime.now(IST).replace(tzinfo=None).isoformat(timespec="seconds"))
        raise
    _set_progress(status="done", current=None,
                  finished_at=datetime.now(IST).replace(tzinfo=None).isoformat(timespec="seconds"))
    return {"series": len(tokens), "candles_saved": saved, "errors": errors[:20]}


def download_older_daily(client, now: datetime | None = None, sleep: Callable[[float], None] = _time.sleep) -> dict:
    """Daily prices from ``bottoms_round2.history_from`` for NIFTY and the F&O stocks (23 Dec 2026), stored under
    their own interval ``day_long``: no live scan or other backtest reads them. The whole series is fetched afresh,
    never joined to the stored daily bars, because Kite adjusts past prices for splits on the day of the download.
    A series already downloaded in the last three days is skipped, so pressing the button again resumes."""
    from backend.backtest.bottoms_round2 import INTERVAL, settings
    from backend.brokers.kite import KiteAuthExpired, _is_auth_error
    from backend.marketdata.candles import last_stored
    now = _naive_ist(now or datetime.now(IST))
    begin = datetime.fromisoformat(settings()["history_from"])
    nifty = spot_instrument("NIFTY")
    tokens = [("NIFTY", nifty["instrument_token"])] if nifty else []
    bank = spot_instrument("BANKNIFTY")                # 3 Jan 2027: for the credit spread test
    tokens += [("BANKNIFTY", bank["instrument_token"])] if bank else []
    tokens += [(s["symbol"], s["spot_token"]) for s in fno_universe() if s["spot_token"]]
    from backend.books.universe import members         # 28 Dec 2026: also the NIFTY 200 stocks outside F&O
    known = {t for _, t in tokens}
    tokens += [(s["symbol"], s["token"]) for s in members()["stocks"] if s["token"] not in known]
    known = {t for _, t in tokens}                     # 29 Dec 2026: and the rest of the NIFTY 500 (Auto-Tune's "wide" versions)
    tokens += [(s["symbol"], s["token"]) for s in members("wide")["stocks"] if s["token"] not in known]
    chunk = timedelta(days=INTERVALS["day"][1])
    saved, skipped, errors = 0, 0, []
    _set_progress(status="running", started_at=now.isoformat(timespec="seconds"), finished_at=None, done=0,
                  total=len(tokens), current=None, candles_saved=0, errors=[], message=None)

    def finished(**kw) -> None:
        _set_progress(finished_at=datetime.now(IST).replace(tzinfo=None).isoformat(timespec="seconds"), **kw)
    try:
        for i, (name, token) in enumerate(tokens, 1):
            _set_progress(current=name)
            last = last_stored(token, INTERVAL)
            if last and now - last < timedelta(days=4):
                skipped += 1
            else:
                try:
                    rows, cursor = {}, begin
                    while cursor < now:
                        stop = min(cursor + chunk, now)
                        for r in client.historical_data(token, cursor, stop, "day", continuous=False, oi=False) or []:
                            rows[_naive_ist(r["date"])] = r
                        cursor = stop
                        sleep(REQUEST_GAP_SECONDS)
                    done = completed(rows.values(), "day", NSE, now)
                    if done:      # replace the series only once all of it has arrived
                        with get_db() as conn:
                            conn.execute("DELETE FROM candles WHERE instrument_token = ? AND interval = ?",
                                         (int(token), INTERVAL))
                        saved += save_candles(token, INTERVAL, done)
                except Exception as exc:
                    if _is_auth_error(exc):
                        raise KiteAuthExpired("Kite session expired. Please connect Kite again.") from exc
                    errors.append(f"{name}: {type(exc).__name__}")
            _set_progress(done=i, candles_saved=saved, errors=errors[-20:])
    except Exception as exc:
        finished(status="error", message=str(exc)[:200])
        raise
    finished(status="done", current=None)
    return {"series": len(tokens), "already_there": skipped, "candles_saved": saved, "errors": errors[:20]}


def _whole_series(client, token: int, interval: str, store_as: str, begin: datetime, end: datetime, now: datetime,
                  sleep: Callable[[float], None]) -> int:
    """Fetches one series afresh and replaces what is stored under ``store_as`` once all of it has arrived."""
    rows, cursor = {}, begin
    while cursor < end:
        stop = min(cursor + timedelta(days=INTERVALS[interval][1]), end)
        for r in client.historical_data(token, cursor, stop, interval, continuous=False, oi=False) or []:
            rows[_naive_ist(r["date"])] = r
        cursor = stop
        sleep(REQUEST_GAP_SECONDS)
    done = completed(rows.values(), interval, NSE, now)
    if not done:
        return 0
    with get_db() as conn:
        conn.execute("DELETE FROM candles WHERE instrument_token = ? AND interval = ?", (int(token), store_as))
    return save_candles(token, store_as, done)


def download_older_hourly(client, now: datetime | None = None, sleep: Callable[[float], None] = _time.sleep,
                          test: str = "sweep_older") -> dict:
    """1H prices of the F&O stocks for the sweep test on older prices (31 Dec 2026), stored under their own interval
    ``60minute_long``: nothing live reads them. A stock without the older daily prices (``day_long``) gets those too.
    Series already there are skipped, so pressing the button again resumes. ``test="sweep_2016"``: the same for the
    2016-2021 test, under ``60minute_2016``."""
    from importlib import import_module
    from backend.backtest.bottoms_round2 import settings as daily_settings
    module = import_module(f"backend.backtest.{'sweep_2016' if test == 'sweep_2016' else 'sweep_older'}")
    DAILY, HOURLY, settings = module.DAILY, module.HOURLY, module.settings
    from backend.brokers.kite import KiteAuthExpired, _is_auth_error
    from backend.marketdata.candles import first_stored, last_stored
    now = _naive_ist(now or datetime.now(IST))
    x = settings()
    begin, end = datetime.fromisoformat(x["history_from"]), datetime.fromisoformat(x["history_to"])
    enough = datetime.fromisoformat(x["end"])
    daily_begin = datetime.fromisoformat(daily_settings()["history_from"])
    nifty = spot_instrument("NIFTY")
    tokens = [("NIFTY", nifty["instrument_token"], False)] if nifty else []
    tokens += [(s["symbol"], s["spot_token"], True) for s in fno_universe() if s["spot_token"]]
    saved, skipped, errors = 0, 0, []
    _set_progress(status="running", started_at=now.isoformat(timespec="seconds"), finished_at=None, done=0,
                  total=len(tokens), current=None, candles_saved=0, errors=[], message=None)

    def finished(**kw) -> None:
        _set_progress(finished_at=datetime.now(IST).replace(tzinfo=None).isoformat(timespec="seconds"), **kw)
    try:
        for i, (name, token, hourly) in enumerate(tokens, 1):
            _set_progress(current=name)
            try:
                last = last_stored(token, HOURLY)
                need_daily, need_hourly = last_stored(token, DAILY) is None, hourly and (last is None or last < enough)
                if need_daily:
                    saved += _whole_series(client, token, "day", DAILY, daily_begin, now, now, sleep)
                if need_hourly and (listed := first_stored(token, DAILY)) and listed > enough:
                    need_hourly = False                        # not listed yet in this test's years
                if need_hourly:
                    saved += _whole_series(client, token, "60minute", HOURLY, begin, end, now, sleep)
                skipped += not (need_daily or need_hourly)
            except Exception as exc:
                if _is_auth_error(exc):
                    raise KiteAuthExpired("Kite session expired. Please connect Kite again.") from exc
                errors.append(f"{name}: {type(exc).__name__}")
            _set_progress(done=i, candles_saved=saved, errors=errors[-20:])
    except Exception as exc:
        finished(status="error", message=str(exc)[:200])
        raise
    finished(status="done", current=None)
    return {"series": len(tokens), "already_there": skipped, "candles_saved": saved, "errors": errors[:20]}


def download_index_hourly(client, now: datetime | None = None, sleep: Callable[[float], None] = _time.sleep) -> dict:
    """NIFTY's and BANKNIFTY's 1H prices for the index breakout test (1 Jan 2027), stored as ``60minute_index``: nothing
    live reads them. Missing older daily prices (``day_long``) come too. Series already there are skipped."""
    from backend.backtest.bottoms_round2 import settings as daily_settings
    from backend.backtest.index_breakout import DAILY, HOURLY, INDICES, settings
    from backend.marketdata.candles import last_stored
    now, x = _naive_ist(now or datetime.now(IST)), settings()
    enough, begin, end = (datetime.fromisoformat(x[k]) for k in ("end", "history_from", "history_to"))
    _set_progress(status="running", started_at=now.isoformat(timespec="seconds"), finished_at=None, done=0,
                  total=len(INDICES), current=None, candles_saved=0, errors=[], message=None)
    saved = skipped = 0
    try:
        for i, name in enumerate(INDICES, 1):
            _set_progress(current=name)
            inst = spot_instrument(name)
            if inst is None:
                raise RuntimeError(f"{name} is missing from the instrument list; refresh the instruments first")
            token = inst["instrument_token"]
            need_daily, last = last_stored(token, DAILY) is None, last_stored(token, HOURLY)
            need_hourly = last is None or last < enough
            if need_daily:
                saved += _whole_series(client, token, "day", DAILY, datetime.fromisoformat(daily_settings()["history_from"]), now, now, sleep)
            if need_hourly:
                saved += _whole_series(client, token, "60minute", HOURLY, begin, end, now, sleep)
            skipped += not (need_daily or need_hourly)
            _set_progress(done=i, candles_saved=saved)
    except Exception as exc:
        _set_progress(status="error", message=str(exc)[:200], finished_at=datetime.now(IST).replace(tzinfo=None).isoformat(timespec="seconds"))
        raise
    _set_progress(status="done", current=None, finished_at=datetime.now(IST).replace(tzinfo=None).isoformat(timespec="seconds"))
    return {"series": len(INDICES), "already_there": skipped, "candles_saved": saved, "errors": []}
