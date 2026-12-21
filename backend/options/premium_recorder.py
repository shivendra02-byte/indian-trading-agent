"""Record real option premiums on 5-minute bars (asked 4 Dec 2026).

Option buying can't be judged on the index alone: decay, IV and the option's own spread
decide the result, and expired options' intraday history can't be downloaded later. So every
trading day after the close this records the 5-minute bars (with OI) of the calls and puts
near the money — every strike within ``strikes_each_side`` steps of the day's index range —
for the nearest ``expiries`` expiries of each configured index, while the contracts still
exist. After a few weeks the NIFTY option buying backtest can price its trades on the real
premium (``premium_result()``, ``engine._add_premium_results``).

Config ``instruments.nifty_options.premium_recording``. Data only: it runs while paused, needs
today's Kite login, catches up the last ``catchup_days`` trading days whose contracts are still
listed, and shares the market-data job lock so it never runs alongside a candle sync.
Tables ``option_premium_days`` (one row per day/index/expiry) and ``option_premium_contracts``
(token → index/expiry/strike/type, kept after expiry so stored bars stay usable).
"""

from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta
from typing import Callable

from backend.db import get_db

log = logging.getLogger(__name__)

DEFAULTS = {"enabled": False, "symbols": ["NIFTY"], "strikes_each_side": 6, "expiries": 2, "after": "15:45",
            "futures": True,   # 21 Dec 2026: also the active index future's 5-minute bars (VWAP + volume)
            "retry_minutes": 30, "catchup_days": 5,
            "strike_steps": {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}}
SESSION_START, SESSION_END = time(9, 15), time(15, 30)


def settings() -> dict:
    from backend.signals.nifty_options import settings as opt_settings
    rec = (opt_settings().get("premium_recording") or {})
    out = {**DEFAULTS, **rec}
    out["strike_steps"] = {**DEFAULTS["strike_steps"], **(rec.get("strike_steps") or {})}
    return out


def ensure_tables() -> None:
    with get_db() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS option_premium_days (
            day TEXT NOT NULL, symbol TEXT NOT NULL, expiry TEXT NOT NULL,
            status TEXT, contracts INTEGER, bars INTEGER, strike_from REAL, strike_to REAL,
            detail TEXT, recorded_at TEXT DEFAULT (datetime('now', 'localtime')),
            PRIMARY KEY (day, symbol, expiry))""")
        conn.execute("""CREATE TABLE IF NOT EXISTS option_premium_contracts (
            instrument_token INTEGER PRIMARY KEY, symbol TEXT, expiry TEXT, strike REAL,
            option_type TEXT, tradingsymbol TEXT, lot_size INTEGER)""")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_opc_lookup ON option_premium_contracts "
                     "(symbol, option_type, strike, expiry)")
        # 21 Dec 2026: the index future's 5-minute bars of each day (VWAP + volume for option buying v2)
        conn.execute("""CREATE TABLE IF NOT EXISTS option_premium_futures (
            day TEXT NOT NULL, symbol TEXT NOT NULL, instrument_token INTEGER, tradingsymbol TEXT,
            expiry TEXT, status TEXT, bars INTEGER, detail TEXT,
            recorded_at TEXT DEFAULT (datetime('now', 'localtime')), PRIMARY KEY (day, symbol))""")


# --- pure helpers ------------------------------------------------------------------------

def strike_band(low: float, high: float, step: int, each_side: int) -> list[float]:
    """Every strike from ``each_side`` steps below the day's low to as far above its high."""
    lo = (int(low // step) - each_side) * step
    hi = (int(-(-high // step)) + each_side) * step
    return [float(s) for s in range(int(lo), int(hi) + step, step)]


def _hm(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


# --- what to record ------------------------------------------------------------------------

def day_range(symbol: str, day: date) -> tuple[float, float] | None:
    """The index's low/high that day: stored 5-minute bars, else 15/60-minute, else the daily bar."""
    from backend.marketdata.candles import get_candles
    from backend.marketdata.instruments import spot_instrument
    inst = spot_instrument(symbol)
    if not inst:
        return None
    since = datetime.combine(day, time(0, 0))
    for interval in ("5minute", "15minute", "60minute", "day"):
        bars = [b for b in get_candles(inst["instrument_token"], interval, since=since, limit=None)
                if b["ts"][:10] == day.isoformat()]
        if bars:
            return min(b["low"] for b in bars), max(b["high"] for b in bars)
    return None


def plan_day(symbol: str, day: date, cfg: dict | None = None) -> dict:
    """Contracts to record for one index on one day (live contracts in today's master only)."""
    from backend.marketdata.instruments import option_contracts, option_expiries
    cfg = cfg or settings()
    rng = day_range(symbol, day)
    if not rng:
        return {"symbol": symbol, "day": day.isoformat(), "status": "no_index_bars", "expiries": []}
    step = int(cfg["strike_steps"].get(symbol, 50))
    strikes = set(strike_band(rng[0], rng[1], step, int(cfg["strikes_each_side"])))
    out = []
    for expiry in option_expiries(symbol, day)[:int(cfg["expiries"])]:
        rows = [c for c in option_contracts(symbol, expiry) if float(c["strike"]) in strikes]
        out.append({"expiry": expiry, "contracts": rows})
    return {"symbol": symbol, "day": day.isoformat(), "status": "ok", "range": rng,
            "strikes": [min(strikes), max(strikes)], "expiries": out}


def recorded_days(symbol: str | None = None) -> set[str]:
    ensure_tables()
    # 'no_data' counts as done (the exchange had nothing to give); 'error' is retried
    q = "SELECT DISTINCT day FROM option_premium_days WHERE status IN ('ok', 'no_data')"
    args: tuple = ()
    if symbol:
        q += " AND symbol = ?"
        args = (symbol,)
    with get_db() as conn:
        return {r[0] for r in conn.execute(q, args)}


def due_days(now: datetime, cfg: dict | None = None) -> list[date]:
    """Trading days to record: today once ``after`` has passed, plus the last ``catchup_days``
    trading days not yet recorded for every index (oldest first)."""
    from tradingagents.utils.market_calendar import is_trading_day, previous_trading_day
    cfg = cfg or settings()
    days = []
    d = now.date()
    if is_trading_day(d) and now.time() >= _hm(cfg["after"]):
        days.append(d)
    p = d
    for _ in range(int(cfg["catchup_days"])):
        p = previous_trading_day(p)
        days.append(p)
    done = {s: recorded_days(s) for s in cfg["symbols"]}
    fut = {s: futures_recorded_days(s) for s in cfg["symbols"]} if cfg.get("futures", True) else {}
    return sorted(x for x in days if any(x.isoformat() not in done[s] for s in cfg["symbols"])
                  or any(x.isoformat() not in fut[s] for s in fut))


def futures_recorded_days(symbol: str) -> set[str]:
    """Days whose index-future bars are stored ('no_data' counts as done, 'error' is retried)."""
    ensure_tables()
    with get_db() as conn:
        return {r[0] for r in conn.execute("SELECT day FROM option_premium_futures WHERE symbol = ? "
                                           "AND status IN ('ok', 'no_data')", (symbol,))}


# --- recording ---------------------------------------------------------------------------------

def _save_contract(c: dict, symbol: str) -> None:
    with get_db() as conn:
        conn.execute("INSERT OR REPLACE INTO option_premium_contracts VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (int(c["instrument_token"]), symbol, c["expiry"], float(c["strike"]), c["instrument_type"],
                      c.get("tradingsymbol"), c.get("lot_size")))


def record_day(client, day: date, cfg: dict | None = None, now: datetime | None = None,
               sleep: Callable[[float], None] | None = None) -> dict:
    """Download and store the day's 5-minute bars of every planned contract."""
    import time as _time
    from backend.marketdata.candles import REQUEST_GAP_SECONDS, completed, save_candles
    from tradingagents.utils.market_calendar import NSE
    cfg = cfg or settings()
    ensure_tables()
    now = now or datetime.now()
    sleep = sleep or _time.sleep
    out, fut_out = [], []
    for symbol in cfg["symbols"]:
        if cfg.get("futures", True) and day.isoformat() not in futures_recorded_days(symbol):
            fut_out.append(record_futures_day(client, symbol, day, now))
            if fut_out[-1]["status"] != "no_data" or fut_out[-1]["futures"]:
                sleep(REQUEST_GAP_SECONDS)
        if day.isoformat() in recorded_days(symbol):
            out.append({"symbol": symbol, "status": "already recorded"})
            continue
        plan = plan_day(symbol, day, cfg)
        if plan["status"] != "ok" or not plan["expiries"]:
            out.append({"symbol": symbol, "status": plan["status"] if plan["status"] != "ok" else "no listed expiry"})
            continue
        for exp in plan["expiries"]:
            bars = got = 0
            errors = []
            for c in exp["contracts"]:
                try:
                    rows = client.historical_data(int(c["instrument_token"]), datetime.combine(day, SESSION_START),
                                                  datetime.combine(day, SESSION_END), "5minute", oi=True)
                    n = save_candles(int(c["instrument_token"]), "5minute", completed(rows or [], "5minute", NSE, now))
                    _save_contract(c, symbol)
                    bars += n
                    got += 1 if n else 0
                except Exception as exc:   # one contract never stops the rest
                    errors.append(f"{c.get('tradingsymbol')}: {type(exc).__name__}")
                    from backend.brokers.kite import _is_auth_error
                    if _is_auth_error(exc):
                        raise
                sleep(REQUEST_GAP_SECONDS)
            status = "ok" if got else ("error" if errors else "no_data")
            with get_db() as conn:
                conn.execute("INSERT OR REPLACE INTO option_premium_days (day, symbol, expiry, status, contracts, "
                             "bars, strike_from, strike_to, detail) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                             (day.isoformat(), symbol, exp["expiry"], status, got, bars, plan["strikes"][0],
                              plan["strikes"][1], "; ".join(errors[:5]) or None))
            out.append({"symbol": symbol, "expiry": exp["expiry"], "status": status, "contracts": got,
                         "bars": bars, "errors": len(errors)})
    return {"day": day.isoformat(), "results": out, **({"futures": fut_out} if fut_out else {})}


def record_futures_day(client, symbol: str, day: date, now: datetime) -> dict:
    """Store the day's 5-minute bars (volume, OI) of the index's active future (21 Dec 2026).
    Expired futures' intraday history can't be downloaded later either, so this is the only
    way to get the session VWAP and same-slot volume for the option-buying backtest."""
    from backend.marketdata.candles import completed, save_candles
    from backend.marketdata.instruments import active_future
    from tradingagents.utils.market_calendar import NSE
    fut = active_future(symbol, segment="NFO-FUT", today=day)
    if not fut:
        status, n, detail = "no_data", 0, "no active future in the instrument master"
    else:
        try:
            rows = client.historical_data(int(fut["instrument_token"]), datetime.combine(day, SESSION_START),
                                          datetime.combine(day, SESSION_END), "5minute", oi=True)
            n = save_candles(int(fut["instrument_token"]), "5minute", completed(rows or [], "5minute", NSE, now))
            status, detail = ("ok" if n else "no_data"), None
        except Exception as exc:
            from backend.brokers.kite import _is_auth_error
            if _is_auth_error(exc):
                raise
            status, n, detail = "error", 0, type(exc).__name__
    with get_db() as conn:
        conn.execute("INSERT OR REPLACE INTO option_premium_futures (day, symbol, instrument_token, tradingsymbol, "
                     "expiry, status, bars, detail) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                     (day.isoformat(), symbol, int(fut["instrument_token"]) if fut else None,
                      fut.get("tradingsymbol") if fut else None, fut.get("expiry") if fut else None,
                      status, n, detail))
    return {"symbol": symbol, "futures": fut.get("tradingsymbol") if fut else None, "status": status, "bars": n}


def futures_bars(symbol: str, day: str) -> list[dict]:
    """The recorded index future's 5-minute bars of ``day`` ([] when not recorded)."""
    from backend.marketdata.candles import get_candles
    ensure_tables()
    with get_db() as conn:
        row = conn.execute("SELECT instrument_token FROM option_premium_futures WHERE day = ? AND symbol = ? "
                           "AND status = 'ok'", (day, symbol)).fetchone()
    if not row:
        return []
    return [b for b in get_candles(int(row[0]), "5minute", since=datetime.fromisoformat(f"{day}T00:00:00"),
                                   limit=None) if b["ts"][:10] == day]


def futures_day_tokens(symbol: str) -> dict[str, int]:
    """{day: futures token} of every recorded day."""
    ensure_tables()
    with get_db() as conn:
        return {r[0]: int(r[1]) for r in conn.execute(
            "SELECT day, instrument_token FROM option_premium_futures WHERE symbol = ? AND status = 'ok'",
            (symbol,))}


def run(now: datetime | None = None, client=None, force: bool = False) -> dict:
    """Record every due day. Data only: runs while paused; needs a Kite login; shares the
    market-data job lock (a busy lock → try again later)."""
    from backend.brokers.kite import KiteAuthExpired, KiteConfigError, get_authenticated_client
    from backend.marketdata import jobs
    cfg = settings()
    now = now or datetime.now()
    if not cfg["enabled"] and not force:
        return {"status": "skipped", "reason": "premium recording is switched off"}
    days = due_days(now, cfg)
    if not days:
        return {"status": "ok", "complete": True, "reason": "nothing to record"}
    if not jobs._job_lock.acquire(blocking=False):
        return {"status": "busy", "reason": "another market data job is running"}
    try:
        client = client or get_authenticated_client()
        results = [record_day(client, d, cfg, now=now) for d in days]
    except (KiteConfigError, KiteAuthExpired) as exc:
        return {"status": "error", "reason": str(exc)}
    finally:
        jobs._job_lock.release()
    left = due_days(now, cfg)
    return {"status": "ok", "complete": not any(d == now.date() for d in left), "days": results,
            "still_due": [d.isoformat() for d in left]}


# --- reading ----------------------------------------------------------------------------------------

def status() -> dict:
    ensure_tables()
    cfg = settings()
    with get_db() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT day, symbol, expiry, status, contracts, bars, strike_from, strike_to, detail, recorded_at "
            "FROM option_premium_days ORDER BY day DESC, symbol, expiry LIMIT 60")]
        total = conn.execute("SELECT COUNT(DISTINCT day), COUNT(*), COALESCE(SUM(bars), 0) FROM option_premium_days "
                             "WHERE status = 'ok'").fetchone()
        fut = conn.execute("SELECT COUNT(*), MIN(day), MAX(day) FROM option_premium_futures "
                           "WHERE status = 'ok'").fetchone()
    return {"enabled": cfg["enabled"], "symbols": cfg["symbols"], "strikes_each_side": cfg["strikes_each_side"],
            "expiries": cfg["expiries"], "after": cfg["after"], "days_recorded": total[0],
            "expiry_rows": total[1], "bars": total[2], "recent": rows,
            "futures_days": fut[0], "futures_from": fut[1], "futures_to": fut[2]}


def has_recordings() -> bool:
    ensure_tables()
    with get_db() as conn:
        return conn.execute("SELECT 1 FROM option_premium_contracts LIMIT 1").fetchone() is not None


def find_contract(symbol: str, option_type: str, strike: float, day: date,
                  expiry: str | None = None) -> dict | None:
    """The recorded contract of the nearest expiry on/after ``day`` (from the recorder's own table,
    so expired contracts are still found); ``expiry`` picks that expiry exactly."""
    ensure_tables()
    with get_db() as conn:
        if expiry:
            row = conn.execute("SELECT * FROM option_premium_contracts WHERE symbol = ? AND option_type = ? "
                               "AND strike = ? AND expiry = ?",
                               (symbol, option_type, float(strike), expiry)).fetchone()
        else:
            row = conn.execute("SELECT * FROM option_premium_contracts WHERE symbol = ? AND option_type = ? "
                               "AND strike = ? AND expiry >= ? ORDER BY expiry LIMIT 1",
                               (symbol, option_type, float(strike), day.isoformat())).fetchone()
    return dict(row) if row else None


def recorded_expiries(symbol: str, day: date) -> list[str]:
    """Expiries on/after ``day`` with recorded contracts (nearest first)."""
    ensure_tables()
    with get_db() as conn:
        return [r[0] for r in conn.execute("SELECT DISTINCT expiry FROM option_premium_contracts WHERE symbol = ? "
                                           "AND expiry >= ? ORDER BY expiry", (symbol, day.isoformat()))]


def premium_result(symbol: str, direction: str, entry: float, stop: float, fill_ts: str, exit_ts: str,
                   cfg: dict) -> dict | None:
    """Real premium result of one index trade on its ATM option, or None when not recorded.
    ``premium_r`` = premium change ÷ (assumed delta × index risk points)."""
    from backend.marketdata.candles import get_candles
    step = int(settings()["strike_steps"].get(symbol, cfg.get("strike_step", 50)))
    strike = round(entry / step) * step
    kind = "CE" if direction == "long" else "PE"
    day = date.fromisoformat(fill_ts[:10])
    c = find_contract(symbol, kind, strike, day)
    if not c:
        return None
    bars = [b for b in get_candles(c["instrument_token"], "5minute",
                                   since=datetime.combine(day, time(0, 0))) if b["ts"][:10] == day.isoformat()]
    if not bars:
        return None
    at = lambda ts: next((b["close"] for b in bars if b["ts"] >= ts[:19]), None)  # noqa: E731
    p_in, p_out = at(fill_ts), at(exit_ts)
    if exit_ts[:10] != fill_ts[:10]:
        p_out = None
    if not p_in or p_out is None:
        return None
    risk = abs(entry - stop) * float(cfg.get("assumed_delta", 0.5))
    if risk <= 0:
        return None
    lot = int(c.get("lot_size") or cfg.get("lot_size") or 0)
    return {"option": c.get("tradingsymbol"), "premium_entry": p_in, "premium_exit": p_out,
            "premium_move_pct": round(100 * (p_out / p_in - 1), 1),
            "premium_r": round((p_out - p_in) / risk, 3),
            "premium_inr_per_lot": round((p_out - p_in) * lot) if lot else None}
