"""Market data scheduler: runs data jobs at candle closes on trading days.

A single background thread wakes every ``TICK_SECONDS`` and asks
``due_jobs()`` what should run now. Decisions are pure functions of the clock,
the market calendar and what has already run, so a missed tick (restart, slow
job, busy lock) simply catches up on the next one.

Jobs:
* ``morning_refresh`` — instrument master + ban list, once per trading day,
  from 08:30 or as soon as Kite is logged in after that.
* ``candles:<EXCHANGE>:<interval>`` — after each candle closes (+ a short
  buffer so Kite has the bar): NSE 10-minute (indices) and 1-hour; MCX 1-hour;
  daily bars after each exchange's close.
* ``scan:cash_swing`` — once per NSE trading day from 15:45 (followed by the
  reversal / VCP scans on the same daily bars), after today's
  daily candles are stored.
* ``scan:orb`` — after each synced 10-minute NSE bar from 09:55 to 14:50
  (opening range breakout on the most liquid stock futures).
* ``scan:fhm_nse`` / ``scan:fhm_mcx`` — first-half-hour momentum (7 Dec 2026): after the 10-minute
  NSE bar ending 15:05 and the MCX hourly bar ending at the start of the session's last bar.
* ``scan:high52`` — 52-week-high cash breakouts (retired 8 Dec 2026; skipped while switched off).
* ``scan:winner_dip`` — dip-in-a-winner cash buys, right after the cash swing scan.
* ``scan:sector_leaders`` — strongest stocks of trending sector indices (shadow), with the cash scans.
* ``scan:triangles`` — ascending / descending triangles in the NIFTY 500 (on trial), with the cash scans.
* ``scan:lowvol_mom`` — the low-vol momentum portfolio, on the last trading day of each month.
* ``scan:nse_1h`` / ``scan:mcx_1h`` — after each completed 1h bar has been
  synced (futures and MCX hourly scans; open journal records are tracked too).
  After the NSE scan, open option spreads are checked on that 1H close.
* ``candles:NSE:15minute`` then ``scan:spreads`` — option spreads in intraday mode
  (24 Nov 2026): index 15-minute bars, then the multi-timeframe entry scan, for bars
  ending inside the spread entry window.
* ``scan:spreads_v2`` — SHADOW multi-timeframe spreads (4 Dec 2026, ``options/spread_v2.py``): after
  each synced 15-minute bar (2H/1H/15m variant) and, with the 1H-regime variant, each 5-minute bar
  (15m/5m); open v2 spreads are followed on each NSE 1H close with the live ones.
* ``postmortem:weekly`` — Saturday from 08:00 (Sunday catches up), once a week:
  the weekly post-mortem over the journal. Runs on weekends and while paused
  (it only reads the journal; its AI review is skipped while paused).

Nothing runs while the system is paused, on weekends/holidays, or before
today's Kite login. Disable with ``TRADINGAGENTS_SCHEDULER=off``.
"""

from __future__ import annotations

import logging
import os
import threading
from datetime import date, datetime, time, timedelta
from typing import Iterator

from tradingagents.utils.market_calendar import IST, MCX, NSE, session_windows

log = logging.getLogger(__name__)

TICK_SECONDS = 30
CANDLE_BUFFER = timedelta(minutes=2)       # Kite publishes a bar shortly after it closes
DAILY_BUFFER = timedelta(minutes=10)
MORNING_REFRESH_AT = time(8, 30)
MORNING_RETRY = timedelta(minutes=15)
CASH_SWING_SCAN_AT = time(15, 45)
BAR_LENGTH = {"5minute": timedelta(minutes=5), "10minute": timedelta(minutes=10), "15minute": timedelta(minutes=15),
              "60minute": timedelta(hours=1)}
# (exchange, interval) pairs the scheduler keeps fresh.
# ORB: first possible signal bar ends 09:55 (after the 30-minute range); no entry in the last 30 minutes.
ORB_FIRST_SIGNAL_END = time(9, 55)
ORB_LAST_SIGNAL_END = time(14, 50)
SCHEDULE = ((NSE, "10minute"), (NSE, "60minute"), (NSE, "day"), (MCX, "60minute"), (MCX, "day"))


def _nifty_options_on() -> bool:
    try:
        from backend.signals.nifty_options import settings
        return bool(settings()["enabled"])
    except Exception:
        return False


def _orb_on() -> bool:
    """ORB retired 14 Dec 2026 (``orb_enabled: false``): the scheduler no longer queues its scan."""
    try:
        from backend.signals.orb import settings
        return bool(settings()["enabled"])
    except Exception:
        return False


def _spreads_intraday() -> dict | None:
    """Entry window of the intraday option-spread scan, or None when it's off."""
    try:
        from backend.options.spreads import intraday_on, settings
        if not intraday_on():
            return None
        ic = settings()["intraday"]
        return {"first": time.fromisoformat(ic["first_signal"]), "last": time.fromisoformat(ic["last_signal"])}
    except Exception:
        return None


def _spreads_v2() -> dict | None:
    """Entry window of the shadow v2 spread scan and whether it needs 5-minute bars, or None."""
    try:
        from backend.options.spread_v2 import settings
        cfg = settings()
        if not cfg["enabled"]:
            return None
        return {"first": time.fromisoformat(cfg["first_signal"]), "last": time.fromisoformat(cfg["last_signal"]),
                "need_5m": "1h" in cfg["variants"]}
    except Exception:
        return None


def _fhm(today: date) -> dict | None:
    """Entry bar ends of the first-half-hour momentum scans today (7 Dec 2026), or None when off."""
    try:
        from backend.signals import fhm
        cfg = fhm.settings()
        if not cfg["enabled"]:
            return None
        return {"nse": fhm.nse_signal_end(today) if cfg["nse_enabled"] else None,
                "mcx": fhm.mcx_signal_end(today) if cfg["mcx_enabled"] else None}
    except Exception:
        return None


def scheduler_enabled() -> bool:
    return os.getenv("TRADINGAGENTS_SCHEDULER", "on").strip().lower() not in {"off", "0", "false", "no"}


def bar_ends(exchange: str, interval: str, d: date) -> Iterator[datetime]:
    """Close times of every bar on ``d``; the last bar of a session is cut at the close."""
    if interval == "day":
        windows = session_windows(exchange, d)
        if windows:
            yield datetime.combine(d, windows[-1][1])
        return
    step = BAR_LENGTH[interval]
    for open_t, close_t in session_windows(exchange, d):
        t = datetime.combine(d, open_t) + step
        close = datetime.combine(d, close_t)
        while t < close:
            yield t
            t += step
        yield close


def latest_closed_bar(exchange: str, interval: str, now: datetime) -> datetime | None:
    buffer = DAILY_BUFFER if interval == "day" else CANDLE_BUFFER
    ends = [e for e in bar_ends(exchange, interval, now.date()) if e + buffer <= now]
    return ends[-1] if ends else None


def latest_sync_bar(exchange: str, interval: str, now: datetime) -> datetime | None:
    """The bar a candle sync job should have handled by ``now``.

    Daily bars also look back over the previous sessions: the MCX evening session closes at 23:55
    outside US daylight saving, so its daily bar is only due at 00:05 the next day, which
    ``latest_closed_bar`` (today's bars only) never saw — MCX daily bars went stale from 25 Nov
    2026. Intraday intervals are unchanged."""
    if interval != "day":
        return latest_closed_bar(exchange, interval, now)
    for back in range(0, 7):
        d = now.date() - timedelta(days=back)
        ends = [e for e in bar_ends(exchange, "day", d) if e + DAILY_BUFFER <= now]
        if ends:
            return ends[-1]
    return None


def due_jobs(now: datetime, state: dict) -> list[str]:
    """Jobs to run at ``now`` (naive IST). ``state`` keys:

    instruments_fresh (bool), kite_connected (bool), paused (bool),
    last_morning_attempt (datetime|None), done (dict job -> bar end handled).
    """
    if state.get("paused"):
        return []
    today = now.date()
    trading = [ex for ex in (NSE, MCX) if session_windows(ex, today)]
    if not trading or not state.get("kite_connected"):
        return []
    jobs = []
    last_try = state.get("last_morning_attempt")
    if (not state.get("instruments_fresh") and now.time() >= MORNING_REFRESH_AT
            and (last_try is None or now - last_try >= MORNING_RETRY)):
        jobs.append("morning_refresh")
        return jobs  # candles wait for today's instrument master (active contracts)
    if not state.get("instruments_fresh"):
        return jobs
    done = state.get("done", {})
    for exchange, interval in SCHEDULE:
        bar = latest_sync_bar(exchange, interval, now)
        key = f"candles:{exchange}:{interval}"
        if bar and (done.get(key) is None or done[key] < bar):
            jobs.append(key)
    for exchange, key in ((NSE, "nse_1h"), (MCX, "mcx_1h")):
        bar = latest_closed_bar(exchange, "60minute", now)
        synced = done.get(f"candles:{exchange}:60minute")
        if (bar and synced and synced >= bar and f"candles:{exchange}:60minute" not in jobs
                and state.get("scans_done", {}).get(key) != bar):
            jobs.append(f"scan:{key}")
    bar10 = latest_closed_bar(NSE, "10minute", now)
    synced10 = done.get("candles:NSE:10minute")
    if (state.get("orb", True) and bar10 and synced10 and synced10 >= bar10 and "candles:NSE:10minute" not in jobs
            and ORB_FIRST_SIGNAL_END <= bar10.time() <= ORB_LAST_SIGNAL_END
            and state.get("scans_done", {}).get("orb") != bar10):
        jobs.append("scan:orb")
    fhm = state.get("fhm") or {}
    if (fhm.get("nse") and bar10 == fhm["nse"] and synced10 and synced10 >= bar10
            and "candles:NSE:10minute" not in jobs and state.get("scans_done", {}).get("fhm_nse") != bar10):
        jobs.append("scan:fhm_nse")   # first-half-hour momentum: entry at the 15:05 close (7 Dec 2026)
    bar60m = latest_closed_bar(MCX, "60minute", now)
    synced60m = done.get("candles:MCX:60minute")
    if (fhm.get("mcx") and bar60m == fhm["mcx"] and synced60m and synced60m >= bar60m
            and "candles:MCX:60minute" not in jobs and state.get("scans_done", {}).get("fhm_mcx") != bar60m):
        jobs.append("scan:fhm_mcx")   # MCX: entry at the hourly close before the session's last bar
    if state.get("nifty_options"):   # NIFTY option buying: 5-minute bars, then the scan
        bar5 = latest_closed_bar(NSE, "5minute", now)
        if bar5 and (done.get("candles:NSE:5minute") is None or done["candles:NSE:5minute"] < bar5):
            jobs.append("candles:NSE:5minute")
        elif bar5 and state.get("scans_done", {}).get("nifty_opt") != bar5:
            jobs.append("scan:nifty_opt")
    spreads_win = state.get("spreads_intraday")
    if spreads_win:   # option spreads: index 15-minute bars, then the multi-timeframe scan
        bar15 = latest_closed_bar(NSE, "15minute", now)
        if bar15 and (done.get("candles:NSE:15minute") is None or done["candles:NSE:15minute"] < bar15):
            jobs.append("candles:NSE:15minute")
        elif (bar15 and spreads_win["first"] <= bar15.time() <= spreads_win["last"]
              and state.get("scans_done", {}).get("spreads") != bar15
              and "candles:NSE:60minute" not in jobs):
            jobs.append("scan:spreads")
    v2 = state.get("spreads_v2")
    if v2:   # shadow v2 spreads: 15-minute (and 5-minute) index bars, then the scan
        bar15 = latest_closed_bar(NSE, "15minute", now)
        if bar15 and (done.get("candles:NSE:15minute") is None or done["candles:NSE:15minute"] < bar15) \
                and "candles:NSE:15minute" not in jobs:
            jobs.append("candles:NSE:15minute")
        bar5 = latest_closed_bar(NSE, "5minute", now) if v2["need_5m"] else None
        if bar5 and (done.get("candles:NSE:5minute") is None or done["candles:NSE:5minute"] < bar5) \
                and "candles:NSE:5minute" not in jobs:
            jobs.append("candles:NSE:5minute")
        trigger = bar5 or bar15
        pending = any(j in jobs for j in ("candles:NSE:15minute", "candles:NSE:5minute", "candles:NSE:60minute"))
        if (trigger and not pending and v2["first"] <= trigger.time() <= v2["last"]
                and state.get("scans_done", {}).get("spreads_v2") != trigger):
            jobs.append("scan:spreads_v2")
    nse_close = latest_closed_bar(NSE, "day", now)
    day_synced = done.get("candles:NSE:day")
    if (nse_close and now.time() >= CASH_SWING_SCAN_AT and day_synced and day_synced >= nse_close
            and "candles:NSE:day" not in jobs and state.get("scans_done", {}).get("cash_swing") != today):
        jobs.append("scan:cash_swing")
    return jobs


class MarketDataScheduler:
    def __init__(self):
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.done: dict[str, datetime] = {}
        self.last_morning_attempt: datetime | None = None
        self.last_tick: datetime | None = None
        self.last_results: dict[str, dict] = {}
        self.waiting_for: str | None = None
        self.scans_done: dict[str, date | datetime] = {}
        self.options_attempt: datetime | None = None
        self.premium_attempt: datetime | None = None
        self.started_at: datetime | None = None
        self.scan_ok_at: dict[str, datetime] = {}      # exchange -> last hourly scan that completed
        self.stall_alerted: dict[str, datetime] = {}   # exchange -> stall already warned about
        self.stall: dict[str, str] = {}                # exchange -> current stall message

    # --- lifecycle -------------------------------------------------------------
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="marketdata-scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:  # never let one bad tick kill the scheduler
                log.exception("scheduler tick failed")
            self._stop.wait(TICK_SECONDS)

    # --- one tick --------------------------------------------------------------
    def _state(self, now: datetime) -> dict:
        from backend.brokers.kite import get_kite_status
        from backend.marketdata.instruments import instrument_summary
        from backend.system_state import is_paused

        return {
            "paused": is_paused(),
            "kite_connected": get_kite_status()["connected_today"],
            "instruments_fresh": instrument_summary()["fresh_today"],
            "last_morning_attempt": self.last_morning_attempt,
            "done": self.done,
            "scans_done": self.scans_done,
            "nifty_options": _nifty_options_on(),
            "orb": _orb_on(),
            "spreads_intraday": _spreads_intraday(),
            "spreads_v2": _spreads_v2(),
            "fhm": _fhm(now.date()),
        }

    def tick(self, now: datetime | None = None) -> list[str]:
        from backend.marketdata import jobs

        now = now or datetime.now(IST).replace(tzinfo=None)
        self.last_tick = now
        if self.started_at is None:
            self.started_at = now
        if self.scans_done.get("cash_swing") != now.date():
            from backend.signals.cash_swing import latest_run
            run = latest_run(now.date().isoformat())
            if run and run["status"] in ("ok", "blocked"):
                self.scans_done["cash_swing"] = now.date()  # already ran today (e.g. before a restart)
        ran = []
        week = self._postmortem_week(now)
        if week:
            from backend.journal.postmortem import run_weekly_postmortem
            try:
                result = run_weekly_postmortem(week)
            except Exception as exc:   # never let it stop the scheduler
                result = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:200]}
            self.scans_done["postmortem"] = week
            self.last_results["postmortem:weekly"] = {"at": now.isoformat(timespec="seconds"), **_brief(result)}
            ran.append("postmortem:weekly")
        ran += self._research_postmortem(now)
        ran += self._books_review(now)
        ran += self._option_data(now)
        ran += self._premium_recording(now)
        ran += self._weekly_backup(now)
        ran += self._autotune_shadow(now)
        state = self._state(now)
        self.waiting_for = self._waiting_reason(now, state)
        for job in due_jobs(now, state):
            if job == "morning_refresh":
                self.last_morning_attempt = now
                result = jobs.morning_refresh()
            elif job in ("scan:nse_1h", "scan:mcx_1h"):
                from backend.signals.fno import run_hourly_scan
                key = job.split(":")[1]
                exchange = NSE if key == "nse_1h" else MCX
                result = run_hourly_scan("nse" if key == "nse_1h" else "mcx", now=now)
                self.scans_done[key] = latest_closed_bar(exchange, "60minute", now)
                if key == "nse_1h":
                    self._momentum("hourly", now)
                    self._spreads_follow(now)
                    self._books("check", now)
                    self._nr7("trigger", now)
                self._research_hourly("nse" if key == "nse_1h" else "mcx", now)
                if result.get("status") not in ("error", "busy") and result.get("reason") != "paused":
                    self.scan_ok_at[exchange] = now
            elif job == "scan:spreads":
                from backend.options.spreads import scan_intraday
                try:
                    result = scan_intraday(now=now)
                except Exception as exc:  # never let it stop the scheduler
                    result = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:200]}
                self.scans_done["spreads"] = latest_closed_bar(NSE, "15minute", now)
            elif job == "scan:spreads_v2":
                from backend.options.spread_v2 import scan as scan_v2
                try:
                    result = scan_v2(now=now)
                except Exception as exc:  # never let it stop the scheduler
                    result = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:200]}
                v2 = state.get("spreads_v2") or {}
                self.scans_done["spreads_v2"] = (latest_closed_bar(NSE, "5minute", now) if v2.get("need_5m")
                                                 else latest_closed_bar(NSE, "15minute", now))
            elif job == "scan:orb":
                from backend.signals.orb import run_orb_scan
                result = run_orb_scan(now=now)
                self.scans_done["orb"] = latest_closed_bar(NSE, "10minute", now)
            elif job in ("scan:fhm_nse", "scan:fhm_mcx"):
                from backend.signals.fhm import run_scan as run_fhm
                group = job.split("_")[-1]
                try:
                    result = run_fhm(group, now=now)
                except Exception as exc:  # never let it stop the scheduler
                    result = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:200]}
                self.scans_done[f"fhm_{group}"] = latest_closed_bar(NSE if group == "nse" else MCX,
                                                                     "10minute" if group == "nse" else "60minute", now)
            elif job == "scan:nifty_opt":
                from backend.signals.nifty_options import run_scan as run_opt_scan
                try:
                    result = run_opt_scan(now=now)
                except Exception as exc:  # never let it stop the scheduler
                    result = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:200]}
                self.scans_done["nifty_opt"] = latest_closed_bar(NSE, "5minute", now)
            elif job == "scan:cash_swing":
                from backend.signals.cash_swing import run_scan
                result = run_scan(now=now)
                if result.get("status") != "skipped" or result.get("reason") != "paused":
                    self.scans_done["cash_swing"] = now.date()
                    # 26 Nov 2026: the cup and handle scan is retired (VCP covers the same bases);
                    # its records and backtest segment are kept.
                    # 25 Nov 2026: the reversal and VCP scans (shadow) replace the Wolfe Wave scan;
                    # then Minervini top-signal exit warnings for the longs you hold.
                    # 7 Dec 2026: a scan switched off in the YAML (cash reversal and VCP retired
                    # 4 Dec) is skipped, so the job status no longer fills with "disabled".
                    for name, module, fn, on in (("scan:cash_reversal", "backend.signals.reversal", "run_scan",
                                                  "cash_settings"),
                                                 ("scan:vcp", "backend.signals.vcp", "run_scan", "settings"),
                                                 # 7 Dec 2026: 52-week-high cash buying (retired 8 Dec 2026)
                                                 ("scan:high52", "backend.signals.high52", "run_scan", "settings"),
                                                 # 8 Dec 2026: dip in a winner (daily, AI-reviewed) and the
                                                 # low-vol momentum portfolio (month-end only, rules only)
                                                 ("scan:winner_dip", "backend.signals.winner_dip", "run_scan", "settings"),
                                                 ("scan:lowvol_mom", "backend.signals.lowvol_mom", "run_scan", "settings"),
                                                 # 9 Dec 2026: sector leaders (shadow, daily)
                                                 ("scan:sector_leaders", "backend.signals.sector_leaders", "run_scan", "settings"),
                                                 # 24 Dec 2026: triangle shortlist + breakout trades (on trial)
                                                 ("scan:triangles", "backend.signals.triangles", "run_scan", "settings"),
                                                 ("exit_warnings", "backend.signals.exit_warnings", "run", "settings")):
                        try:
                            import importlib
                            mod = importlib.import_module(module)
                            if on and not getattr(mod, on)().get("enabled"):
                                self.last_results.pop(name, None)
                                continue
                            res = getattr(mod, fn)(now=now)
                        except Exception as exc:  # never let it stop the scheduler
                            res = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:200]}
                        self.last_results[name] = {"at": now.isoformat(timespec="seconds"), **_brief(res)}
                    self._nr7("shortlist", now)
                    self._divergence("nse", now)
                    self._momentum("daily", now)
                    self._research("nse", now)
                    self._books("stocks", now)
            else:
                _, exchange, interval = job.split(":")
                bar = latest_sync_bar(exchange, interval, now)
                result = jobs.candle_sync(intervals=(interval,), exchanges=(exchange,), now=now)
                # a sync that never ran (Kite refused the login) is tried again, not marked done: on
                # 23 Dec 2026 MCX's daily bars would have waited a whole session for the next try
                refused = result.get("status") == "error" and "series_synced" not in result
                if result.get("status") != "busy" and not refused:
                    self.done[job] = bar
                    if exchange == MCX and interval == "day":
                        self._divergence("mcx", now)   # MCX daily bars are complete after the evening close
                        self._research("mcx", now)
                    if interval in ("10minute", "60minute"):
                        self._my_trades(exchange, interval, now)
                        self._missing_prices(exchange, interval, bar, now)
            self.last_results[job] = {"at": now.isoformat(timespec="seconds"), **_brief(result)}
            ran.append(job)
            if result.get("status") == "busy":
                break  # try the rest on the next tick
        self._watchdog(now, state)
        return ran

    def _spreads_follow(self, now: datetime) -> None:
        """Open option spreads on each NSE 1H close: target / stop / invalidation / exit day."""
        try:
            from backend.options.spreads import follow_intraday
            result = follow_intraday(now=now)
        except Exception as exc:  # never let it stop the scheduler
            result = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:200]}
        self.last_results["options:spreads_1h"] = {"at": now.isoformat(timespec="seconds"), **_brief(result)}
        try:   # shadow v2 spreads (4 Dec 2026)
            from backend.options.spread_v2 import follow as follow_v2
            result = follow_v2(now=now)
        except Exception as exc:  # never let it stop the scheduler
            result = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:200]}
        self.last_results["options:spreads_v2_1h"] = {"at": now.isoformat(timespec="seconds"), **_brief(result)}

    def _my_trades(self, exchange: str, interval: str, now: datetime) -> None:
        """Trailing stops of your own futures trades after each synced bar."""
        try:
            from backend.my_trades import update_trades
            result = update_trades(exchange=exchange, interval=interval)
        except Exception as exc:  # never let it stop the scheduler
            result = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:200]}
        self.last_results[f"my_trades:{exchange}"] = {"at": now.isoformat(timespec="seconds"), **_brief(result)}

    def _missing_prices(self, exchange: str, interval: str, bar: datetime, now: datetime) -> None:
        """Telegram when an open trade you were told about gets no new bars (17 Dec 2026)."""
        try:
            from backend.marketdata.open_trades import warn_missing_prices
            result = warn_missing_prices(exchange, interval, bar)
        except Exception as exc:  # never let it stop the scheduler
            result = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:200]}
        self.last_results[f"missing_prices:{exchange}:{interval}"] = {"at": now.isoformat(timespec="seconds"),
                                                                      **_brief(result)}

    def _watchdog(self, now: datetime, state: dict) -> None:
        """Telegram warning when the hourly scans go quiet during market hours (one per stall)."""
        from backend.watchdog import check_and_warn, stall_reason
        for exchange in (NSE, MCX):
            try:
                found = stall_reason(now, exchange, self.scan_ok_at.get(exchange), self.started_at,
                                     state["paused"], state["kite_connected"])
                if found is None:
                    self.stall.pop(exchange, None)
                    continue
                self.stall[exchange] = found[0]
                status = check_and_warn(now, exchange, self.scan_ok_at.get(exchange), self.started_at,
                                        state["paused"], state["kite_connected"], self.stall_alerted)
                if status:
                    self.last_results[f"watchdog:{exchange}"] = {"at": now.isoformat(timespec="seconds"),
                                                                 "status": status, "reason": found[0][:200]}
            except Exception:   # never let it stop the scheduler
                log.exception("scan watchdog failed")

    def _divergence(self, group: str, now: datetime) -> None:
        """Information-only daily alerts on the day's completed bars: RSI divergence and
        chart patterns; after the NSE close also the ideas tracker."""
        from backend.decision.config import get_config
        from backend.signals.chart_patterns import run_scan as run_patterns
        from backend.signals.divergence import run_scan as run_divergence
        g = get_config().global_
        jobs_ = [(f"divergence:{group}", g.divergence.enabled, lambda: run_divergence(group, now=now)),
                 (f"patterns:{group}", g.chart_patterns.enabled, lambda: run_patterns(group, now=now))]
        if group == "nse":
            from backend.ideas import refresh_ideas
            jobs_.append(("ideas:refresh", g.ideas.enabled, refresh_ideas))
        for name, on, job in jobs_:
            if not on:   # retired 11 Dec 2026 (alerts section): not run and not logged
                self.last_results.pop(name, None)
                continue
            try:
                result = job()
            except Exception as exc:  # never let it stop the scheduler
                result = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:200]}
            self.last_results[name] = {"at": now.isoformat(timespec="seconds"), **_brief(result)}

    def _research(self, group: str, now: datetime) -> None:
        """Research strategies (shadow, asked 27 Nov 2026): re-run over the day's completed daily
        bars and update the research journal. No AI, no Telegram."""
        if os.getenv("TRADINGAGENTS_RESEARCH", "on").lower() == "off":
            return
        try:
            from backend.research.registry import run_live
            result = run_live(group)
        except Exception as exc:  # never let it stop the scheduler
            result = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:200]}
        self.last_results[f"research:{group}"] = {"at": now.isoformat(timespec="seconds"), **_brief(result)}

    def _books(self, kind: str, now: datetime) -> None:
        """Strategies from the books (paper only, 28 Dec 2026): stocks after the NSE close, options after the
        evening option files; "check" = open option trades after each NSE 1H bar."""
        if os.getenv("TRADINGAGENTS_RESEARCH", "on").lower() == "off":
            return
        try:
            from backend.books.journal import check_options, run
            result = check_options(now) if kind == "check" else run(kind)
        except Exception as exc:  # never let it stop the scheduler
            result = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:200]}
        self.last_results[f"books:{kind}"] = {"at": now.isoformat(timespec="seconds"), **_brief(result)}

    def _books_review(self, now: datetime) -> list[str]:
        """Their weekly AI review: Saturday from 08:45, Sunday catches up; one AI call a week."""
        if os.getenv("TRADINGAGENTS_RESEARCH", "on").lower() == "off" or now.weekday() < 5:
            return []
        try:
            from backend.books.review import due, run
            week = due(now) if self.scans_done.get("books_review") != now.date() else None
            if not week:
                return []
            self.scans_done["books_review"] = now.date()      # one try a day
            result = run(week)
        except Exception as exc:  # never let it stop the scheduler
            result = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:200]}
        self.last_results["books:review"] = {"at": now.isoformat(timespec="seconds"), **_brief(result)}
        return ["books:review"]

    def _research_hourly(self, group: str, now: datetime) -> None:
        """Research in the live market (asked 27 Nov 2026): hourly strategies and the daily trend books'
        stops/targets after each completed 1H bar. Shadow only."""
        if os.getenv("TRADINGAGENTS_RESEARCH", "on").lower() == "off":
            return
        try:
            from backend.research.registry import run_hourly
            result = run_hourly(group)
        except Exception as exc:  # never let it stop the scheduler
            result = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:200]}
        self.last_results[f"research:hourly:{group}"] = {"at": now.isoformat(timespec="seconds"), **_brief(result)}

    def _research_postmortem(self, now: datetime) -> list[str]:
        """Weekly AI review of the research strategies: Saturday from 08:30 (after the main
        post-mortem), Sunday catches up; one AI call a week."""
        if os.getenv("TRADINGAGENTS_RESEARCH", "on").lower() == "off":
            return []
        try:
            from backend.research import config as rcfg
            from backend.research.postmortem import due, exists, run
            if not (rcfg.load().get("postmortem") or {}).get("enabled", True):
                return []
            week = due(now, self.scans_done.get("research_postmortem"))
            if not week:
                return []
            if exists(week):
                self.scans_done["research_postmortem"] = week
                return []
            self.scans_done["research_postmortem"] = week
            result = run(week)
        except Exception as exc:   # never let it stop the scheduler
            result = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:200]}
        self.last_results["research:postmortem"] = {"at": now.isoformat(timespec="seconds"), **_brief(result)}
        return ["research:postmortem"]

    def _nr7(self, kind: str, now: datetime) -> None:
        """NR7 book (4 Dec 2026): the watchlist after the NSE close, the 1H trigger after each NSE 1H scan."""
        from backend.signals import nr7
        try:
            if not nr7.settings()["enabled"]:   # retired 4 Dec 2026: skip instead of logging "disabled"
                self.last_results.pop(f"nr7:{kind}", None)
                return
            result = (nr7.run_shortlist if kind == "shortlist" else nr7.run_trigger)(now=now)
        except Exception as exc:  # never let it stop the scheduler
            result = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:200]}
        self.last_results[f"nr7:{kind}"] = {"at": now.isoformat(timespec="seconds"), **_brief(result)}

    def _momentum(self, kind: str, now: datetime) -> None:
        """Momentum book: entries/stops after each NSE hourly bar; ranking and
        end-of-day exits after the close."""
        from backend.momentum.book import daily_run, hourly_run
        try:
            result = (hourly_run if kind == "hourly" else daily_run)(now=now)
        except Exception as exc:  # never let it stop the scheduler
            result = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:200]}
        self.last_results[f"momentum:{kind}"] = {"at": now.isoformat(timespec="seconds"), **_brief(result)}

    def _autotune_shadow(self, now: datetime) -> list[str]:
        """Weekend refresh of the Auto-Tune shadow versions: Saturday from 10:00 (Sunday catches up)."""
        if now.weekday() < 5 or now.hour < 10:
            return []
        week = (now.date() - timedelta(days=now.weekday())).isoformat()
        if self.scans_done.get("autotune_shadow") == week:
            return []
        try:
            from backend.autotune.promote import update_all
            result = update_all()
            if result["status"] == "busy":
                return []                 # a backtest is running: tried again on the next tick
        except Exception as exc:          # never let it stop the scheduler
            result = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:200]}
        self.scans_done["autotune_shadow"] = week
        if result.get("updating") == 0:       # nothing in shadow
            return []
        self.last_results["autotune:shadow"] = {"at": now.isoformat(timespec="seconds"), **_brief(result)}
        return ["autotune:shadow"]

    def _weekly_backup(self, now: datetime) -> list[str]:
        """Weekly backups of the app's data (runs while paused and without Kite)."""
        from backend import backup
        if not backup.enabled():
            return []
        last = self.scans_done.get("backup")
        if isinstance(last, datetime) and now - last < timedelta(hours=6):
            return []                     # failed or busy recently: retry later
        try:
            if not backup.backup_due(now, backup.last_backup_at("essentials")):
                return []
            self.scans_done["backup"] = now
            result = backup.run_weekly_backup(now)
        except Exception as exc:   # never let it stop the scheduler
            self.scans_done["backup"] = now
            result = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:200]}
        self.last_results["backup:weekly"] = {"at": now.isoformat(timespec="seconds"), **_brief(result)}
        return ["backup:weekly"]

    def _option_data(self, now: datetime) -> list[str]:
        """Evening NSE/BSE option file download (data only: no Kite login needed,
        runs while paused)."""
        from backend.options.jobs import daily_update, eod_due
        if not eod_due(now, self.scans_done.get("options_eod"), self.options_attempt):
            return []
        self.options_attempt = now
        try:
            result = daily_update(now=now)
        except Exception as exc:   # never let it stop the scheduler
            result = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:200]}
        ran = ["options:eod"]
        if result.get("complete"):
            self.scans_done["options_eod"] = now.date()
            try:
                from backend.options.spreads import run_eod
                spread = run_eod(now.date())
            except Exception as exc:   # never let it stop the scheduler
                spread = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:200]}
            self.last_results["options:spreads"] = {"at": now.isoformat(timespec="seconds"), **_brief(spread)}
            ran.append("options:spreads")
            self._books("options", now)
        self.last_results["options:eod"] = {"at": now.isoformat(timespec="seconds"), **_brief(result)}
        return ran

    def _premium_recording(self, now: datetime) -> list[str]:
        """Real 5-minute option premiums, once a day after the close (data only: runs while
        paused; needs today's Kite login; retries every ``retry_minutes``)."""
        if self.scans_done.get("premiums") == now.date():
            return []
        try:
            from backend.options.premium_recorder import due_days, run, settings as rec_settings
            cfg = rec_settings()
            if not cfg["enabled"]:
                return []
            if self.premium_attempt and now - self.premium_attempt < timedelta(minutes=int(cfg["retry_minutes"])):
                return []
            from backend.options.premium_recorder import _hm
            from tradingagents.utils.market_calendar import is_trading_day
            if is_trading_day(now.date()) and now.time() < _hm(cfg["after"]):
                return []   # trading days: only after the close (never alongside the morning refresh or scans)
            from backend.brokers.kite import get_kite_status
            if not get_kite_status()["connected_today"] or not due_days(now, cfg):
                return []
        except Exception:   # never let it stop the scheduler
            return []
        self.premium_attempt = now
        try:
            result = run(now=now)
        except Exception as exc:   # never let it stop the scheduler
            result = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:200]}
        if result.get("complete"):
            self.scans_done["premiums"] = now.date()
        self.last_results["options:premiums"] = {"at": now.isoformat(timespec="seconds"), **_brief(result)}
        return ["options:premiums"]

    def _postmortem_week(self, now: datetime) -> date | None:
        from backend.journal.postmortem import exists, postmortem_due
        week = postmortem_due(now, self.scans_done.get("postmortem"))
        if week and exists(week):
            self.scans_done["postmortem"] = week   # already done (e.g. before a restart, or by hand)
            return None
        return week

    @staticmethod
    def _waiting_reason(now: datetime, state: dict) -> str | None:
        if state["paused"]:
            return "paused"
        if not any(session_windows(ex, now.date()) for ex in (NSE, MCX)):
            return "market holiday or weekend"
        if not state["kite_connected"]:
            return "Kite login for today"
        if not state["instruments_fresh"] and now.time() < MORNING_REFRESH_AT:
            return "morning refresh at 08:30"
        return None

    def status(self) -> dict:
        return {
            "enabled": scheduler_enabled(),
            "running": self.running,
            "last_tick": self.last_tick.isoformat(timespec="seconds") if self.last_tick else None,
            "waiting_for": self.waiting_for,
            "last_bar_synced": {k: v.isoformat(timespec="minutes") for k, v in self.done.items() if v},
            "last_scan_ok": {k: v.isoformat(timespec="minutes") for k, v in self.scan_ok_at.items()},
            "stalled": dict(self.stall),
            "last_results": self.last_results,
        }


def _brief(result: dict) -> dict:
    keep = ("status", "reason", "series_synced", "candles_saved", "valid_setups", "above_60", "shortlisted",
            "closed", "ai_status", "counts", "complete", "telegram", "new", "alert", "checked", "by_pattern", "moved", "hit", "warned")
    out = {k: result[k] for k in keep if k in result}
    if result.get("errors"):
        out["errors"] = result["errors"][:5]
    return out


scheduler = MarketDataScheduler()
