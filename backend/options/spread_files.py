"""Past closing prices of stock and index options for the credit spread test (3 Jan 2027; backtest only).

The NSE file the app downloads every evening also holds every stock option, but only NIFTY / BANKNIFTY rows are kept.
This download reads the same files again and keeps, per underlying and day, the **monthly** expiries of the next
``MAX_DAYS`` days and strikes within ``BAND`` of the price, packed into one row. They go into a file of their own,
``option_history.db`` next to the app's database: no live scan reads it, and it is not part of the backups (it can be
downloaded again). Needs no Kite login.
"""

from __future__ import annotations

import csv
import io
import json
import sqlite3
import threading
import time as time_mod
import zlib
from contextlib import contextmanager
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Callable

from backend.options import bhavcopy

MAX_DAYS, BAND = 50, 0.35
LOCK = threading.Lock()


def path() -> Path:
    from backend.db import get_db_path
    return Path(get_db_path()).parent / "option_history.db"


@contextmanager
def connect():
    fresh = not path().exists()
    conn = sqlite3.connect(path(), timeout=30)
    try:
        if fresh:
            path().chmod(0o600)
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS files (day TEXT PRIMARY KEY, status TEXT NOT NULL, detail TEXT);
            CREATE TABLE IF NOT EXISTS chains (day TEXT, symbol TEXT, price REAL, lot REAL, turnover REAL, data BLOB,
                                               PRIMARY KEY (day, symbol));""")
        yield conn
        conn.commit()
    finally:
        conn.close()


_day = lru_cache(maxsize=4096)(bhavcopy.parse_date)


def parse(text: str) -> tuple[date | None, dict[str, dict]]:
    """(trade date, {symbol: {price, lot, turnover, rows: [[expiry, strike, type, close, settle, volume]]}})."""
    reader = csv.reader(io.StringIO(text))
    at = {name.strip().lower(): i for i, name in enumerate(next(reader, []))}
    need = ("traddt", "tckrsymb", "xprydt", "strkpric", "optntp", "clspric", "sttlmpric", "undrlygpric", "ttltradgvol",
            "ttltrfval", "newbrdlotqty")
    if missing := [n for n in need if n not in at]:
        raise bhavcopy.BhavcopyFormatError(f"missing column {missing[0]}")
    c, actual, num = {n: at[n] for n in need}, at.get("fininstrmactlxprydt"), bhavcopy._num
    traded, out = None, {}
    for r in reader:
        if len(r) < len(at) or (kind := r[c["optntp"]].strip().upper()) not in ("CE", "PE"):
            continue
        traded = traded or _day(r[c["traddt"]])
        expiry, price = (actual is not None and _day(r[actual])) or _day(r[c["xprydt"]]), num(r[c["undrlygpric"]])
        if not expiry or not price or not traded:
            continue
        s = out.setdefault(r[c["tckrsymb"]].strip().upper(), {"price": price, "lot": 0.0, "turnover": 0.0, "rows": []})
        s["turnover"] += num(r[c["ttltrfval"]]) or 0.0
        strike = num(r[c["strkpric"]]) or 0.0
        if 0 <= (expiry - traded).days <= MAX_DAYS and abs(strike / price - 1) <= BAND:
            s["rows"].append([expiry.isoformat(), strike, kind, num(r[c["clspric"]]), num(r[c["sttlmpric"]]),
                              num(r[c["ttltradgvol"]]) or 0.0, num(r[c["newbrdlotqty"]]) or 0.0])
    for s in out.values():           # NIFTY also has weekly expiries: keep the last one of each month
        last: dict[str, str] = {}
        for row in s["rows"]:
            last[row[0][:7]] = max(last.get(row[0][:7], ""), row[0])
        s["rows"] = [row for row in s["rows"] if row[0] == last[row[0][:7]]]
        s["lot"] = min((row[6] for row in s["rows"] if row[6]), default=0.0)
    return traded, out


def save(day: date, chains: dict[str, dict]) -> None:
    key = day.isoformat()
    rows = [(key, sym, s["price"], s["lot"], s["turnover"], zlib.compress(json.dumps(s["rows"], separators=(",", ":")).encode(), 6))
            for sym, s in chains.items() if s["rows"]]
    with connect() as conn:
        conn.execute("DELETE FROM chains WHERE day = ?", (key,))
        conn.executemany("INSERT INTO chains VALUES (?, ?, ?, ?, ?, ?)", rows)
        conn.execute("INSERT OR REPLACE INTO files VALUES (?, 'ok', NULL)", (key,))


def _failed(day: date, status: str, detail: str) -> None:
    with connect() as conn:
        conn.execute("INSERT OR REPLACE INTO files VALUES (?, ?, ?)", (day.isoformat(), status, detail[:200]))


def stored_days() -> list[str]:
    with connect() as conn:
        return [r[0] for r in conn.execute("SELECT day FROM files WHERE status = 'ok' ORDER BY day")]


def turnover() -> list[tuple[str, str, float]]:
    with connect() as conn:
        return conn.execute("SELECT day, symbol, turnover FROM chains ORDER BY day").fetchall()


def chain(day: str, symbol: str) -> dict | None:
    with connect() as conn:
        r = conn.execute("SELECT price, lot, data FROM chains WHERE day = ? AND symbol = ?", (day, symbol)).fetchone()
    return {"price": r[0], "lot": r[1], "rows": json.loads(zlib.decompress(r[2]))} if r else None


def download(fetch: Callable[[str], bytes | None] | None = None, pause: float | None = None) -> dict:
    """Every trading day of the test. Days already stored are skipped, so pressing the button again resumes."""
    from backend.backtest.credit_spreads import settings
    from backend.backtest.data import _set_progress
    from backend.options import jobs
    if not LOCK.acquire(blocking=False):
        return {"status": "busy"}
    now = lambda: jobs._now().isoformat(timespec="seconds")      # noqa: E731
    try:
        x, cfg, fetch = settings(), jobs.settings(), fetch or bhavcopy.download
        pause = cfg.request_pause_seconds if pause is None else pause
        have = set(stored_days())
        days = jobs.trading_days(date.fromisoformat(x["files_from"]), min(date.fromisoformat(x["end"]), datetime.now().date()))
        todo, errors, saved = [d for d in days if d.isoformat() not in have], [], 0
        _set_progress(status="running", started_at=now(), finished_at=None, done=0, total=len(todo), current=None,
                      candles_saved=0, errors=[], message=None)
        for i, d in enumerate(todo, 1):
            _set_progress(current=f"option file {d}")
            try:
                data = fetch(bhavcopy.file_url(cfg.nse_url, d))
                if data is None:
                    _failed(d, "missing", "no file published")
                    errors.append(f"{d}: no file")
                else:
                    traded, chains = parse(bhavcopy.to_text(data))
                    if traded != d or not any(s["rows"] for s in chains.values()):
                        raise bhavcopy.BhavcopyFormatError(f"no option prices for {d} in the file")
                    save(d, chains)
                    saved += sum(len(s["rows"]) for s in chains.values())
            except Exception as exc:      # one bad day must not stop the rest
                _failed(d, "error", f"{type(exc).__name__}: {exc}")
                errors.append(f"{d}: {type(exc).__name__}")
            _set_progress(done=i, candles_saved=saved, errors=errors[-20:])
            if pause:
                time_mod.sleep(pause)
        _set_progress(status="done", current=None, finished_at=now())
        return {"status": "ok", "days": len(todo), "failed": len(errors), "errors": errors[:20]}
    except Exception as exc:
        _set_progress(status="error", message=str(exc)[:200], finished_at=now())
        return {"status": "error", "reason": str(exc)[:200]}
    finally:
        LOCK.release()
