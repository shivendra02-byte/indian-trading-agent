"""Backtests of the book strategies: the same signals, orders and limits as the paper journal, after costs."""

from __future__ import annotations

import bisect
import json
import threading
import zlib
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Callable

from backend.books import config as bcfg, options as opt, stocks as stk, universe
from backend.db import get_db

_running: dict = {"id": None}
_lock = threading.Lock()
LIMITS = {
    "stocks": [
        "Stocks are today's NIFTY 200 members. Companies that fell out of the index are missing, which flatters a buy-only test; "
        "the ordinary-days line has the same flaw, so compare the two.",
        "Entries and exits use daily bars. When one bar touches both stop and target, the stop counts.",
        "The numbers behind each pattern are our reading of the book; the books give no exact values.",
    ],
    "options": [
        "Entries use the day's closing prices. The stop and profit target are checked every hour on estimated option prices "
        "(the index's move, with the option volatility of the evening before) and at the close on real ones. A jump in volatility "
        "during the day is not in the estimate, so real losses can be bigger. SENSEX follows NIFTY's hourly moves.",
        "NIFTY and SENSEX move together, so two trades in the same week are close to one bet.",
        "Costs and slippage are estimates. Option prices are stored from 2024 only.",
    ],
}


class _Stream:
    """Stocks read from the database one at a time on every pass: the wide list (about 500 stocks since 2015)
    would not fit in the server's memory at once."""

    def __init__(self, members: list[dict], load: Callable[[dict], dict | None]):
        self.members, self.load, self.count = members, load, None

    def __iter__(self):
        n = 0
        for m in self.members:
            s = self.load(m)
            if s:
                n += 1
                yield s
        self.count = n

    def __len__(self) -> int:
        return len(self.members) if self.count is None else self.count


class StockData:
    """Bars, indicators and NIFTY's regime, loaded once per run (``wide``: read again on every pass)."""

    def __init__(self, progress: Callable[[str], None] = lambda m: None, kind: str | None = None):
        from backend.backtest.turning_points import split_bars
        from backend.signals.regime import label_series
        self.kind, self.members = kind, universe.members(kind)
        tok = universe.nifty_token()
        nifty = universe.long_history(tok) if tok else []
        self.ndays, self.labels = [b["ts"][:10] for b in nifty], label_series(nifty) if nifty else []

        def load(m: dict) -> dict | None:
            bars = universe.long_history(m["token"])
            return {"symbol": m["symbol"], "bars": bars, "days": [b["ts"][:10] for b in bars],
                    "x": stk.indicators(bars), "splits": split_bars(bars)} if len(bars) >= 80 else None

        todo = self.members["stocks"]
        if kind == "wide":
            self.stocks = _Stream(todo, load)
            return
        self.stocks = []
        for n, s in enumerate(todo, 1):
            if s := load(s):
                self.stocks.append(s)
            if n % 20 == 0:
                progress(f"loading prices {n}/{len(todo)}")

    def regime(self, day: str) -> str | None:
        from backend.signals.regime import regime_at
        i = bisect.bisect_right(self.ndays, day) - 1
        return regime_at(self.labels, i) if i >= 0 else None

    def covered_from(self, day: str) -> int:
        """Stocks whose history lets the rules work from ``day`` on."""
        return sum(bisect.bisect_left(s["days"], day) >= 60 for s in self.stocks)


def run_stocks(key: str, cfg: dict, start: str, end: str, data: StockData, progress=lambda m: None, control: bool = True) -> dict:
    """{picked, all, control}: the account's trades; every signal (one open trade a stock); ordinary days with the
    pattern's own stop distances (28 Dec 2026: they had a fixed 2 ATR stop, wider than most patterns')."""
    by_day: dict[str, list] = defaultdict(list)
    every, ordinary, regimes, distances = [], [], {}, []

    def regime(day):
        if day not in regimes:
            regimes[day] = data.regime(day)
        return regimes[day]

    def trades(s, sigs, setup):
        busy = ""
        for sig in sigs:
            day, atr = s["days"][sig["t"]], s["x"]["atr"][sig["t"]]
            if not start <= day <= end or not atr or not stk.liquid(s["x"], sig["t"], cfg):
                continue
            if bcfg.skipped(cfg, symbol=s["symbol"], regime=regime(day)):
                continue
            p = stk.plan(sig, s["bars"], atr, cfg)
            if setup != key:
                p["stop_atr"] = distances[zlib.crc32(f"{s['symbol']}{day}".encode()) % len(distances)]
            t = {**stk.follow(p, s["bars"], s["splits"]), "symbol": s["symbol"], "direction": "long", "signal_date": day,
                 "regime": regime(day), "rank": sig["rank"], "why": sig["why"], "setup": setup}
            if setup == key:
                by_day[day].append(t)
                if t["status"] in ("open", "closed"):
                    distances.append((t["entry_price"] - t["stop"]) / atr)
            if t["status"] in ("open", "closed") and day >= busy:
                busy = t["exit_date"] or "9999"
                (every if setup == key else ordinary).append(t)

    for n, s in enumerate(data.stocks, 1):
        trades(s, stk.find(bcfg.rule_of(key, cfg), s["bars"], s["x"], cfg), key)
        if n % 20 == 0:
            progress(f"{n}/{len(data.stocks)} stocks")
    if control and distances:
        distances.sort()
        for n, s in enumerate(data.stocks, 1):
            trades(s, stk.ordinary(bcfg.rule_of(key, cfg), s["symbol"], s["bars"], s["x"]), "ordinary")
            if n % 20 == 0:
                progress(f"ordinary days {n}/{len(data.stocks)} stocks")
    picked, held = [], []
    for day in sorted(by_day):
        held = [h for h in held if h["until"] is None or h["until"] > day]
        for t in stk.pick(by_day[day], held, day, cfg["account"]):
            real = t["status"] in ("open", "closed")
            held.append({"symbol": t["symbol"], "until": t["exit_date"] if real else (date.fromisoformat(day) + timedelta(days=1)).isoformat()})
            if real:
                picked.append(t)
    return {"picked": picked, "all": every, "control": ordinary}


def run_options(key: str, cfg: dict, start: str, end: str, data: opt.Data, progress=lambda m: None) -> dict:
    picked, skips = [], defaultdict(int)
    for symbol in cfg["symbols"]:
        days, free = data.days(symbol, start, end), ""
        for n, day in enumerate(days):
            if n % 20 == 0:
                progress(f"{symbol} {day}")
            if day <= free:
                continue
            pos, why = opt.entry(bcfg.rule_of(key, cfg), symbol, day, cfg, data)
            if not pos:
                skips[f"{symbol}: {why}"] += 1
                continue
            t = {**opt.follow(pos, days[n + 1:], data, hourly=bool(cfg["account"].get("hourly_check"))), "symbol": symbol, "direction": "neutral", "signal_date": day, "legs": pos["legs"],
                 "regime": pos["regime"], "setup": key}
            if t["status"] == "void":
                skips[f"{symbol}: {t['exit_reason']}"] += 1
            else:
                picked.append(t)
            free = t["exit_date"] or "9999"
    return {"picked": sorted(picked, key=lambda t: t["entry_date"]), "skips": dict(sorted(skips.items(), key=lambda kv: -kv[1]))}


def _stats(rows: list[dict]) -> dict:
    from backend.research.stats import stats
    return stats(rows)


def summarize(key: str, cfg: dict, res: dict, split: str | None) -> dict:
    from backend.research.stats import grouped
    picked = res["picked"]

    def parts(rows):
        out = {"all": _stats(rows)}
        if split:
            out.update(before=_stats([t for t in rows if t["entry_date"] < split]), after=_stats([t for t in rows if t["entry_date"] >= split]))
        return out
    out = {"account": parts(picked), "open": sum(t["status"] == "open" for t in picked),
           "by_year": grouped(picked, lambda t: t["entry_date"][:4]), "by_regime": grouped(picked, lambda t: t.get("regime")),
           "by_exit": grouped(picked, lambda t: t.get("exit_reason")), "limitations": LIMITS[cfg["kind"]]}
    if cfg["kind"] == "stocks":
        out.update(signals=parts(res["all"]), ordinary=parts(res["control"]))
        strong = lambda rows: parts([t for t in rows if t.get("regime") == "STRONG_UP"])   # noqa: E731
        out["strong_up"] = {"signals": strong(res["all"]), "ordinary": strong(res["control"])}
    else:
        out.update(by_symbol=grouped(picked, lambda t: t["symbol"]), skips=res["skips"])
        ex = [t.get("extra") or {} for t in picked]
        out["hourly"] = {"days": sum(e.get("days_seen", 0) for e in ex), "checked": sum(e.get("days_hourly", 0) for e in ex),
                         "exits": sum(bool(e.get("at")) for e in ex)}
    out["checks"] = checks(out, cfg["kind"]) if split else []
    out["passed"] = all(c["ok"] for c in out["checks"]) if out["checks"] else None
    return out


def checks(s: dict, kind: str) -> list[dict]:
    """The pass bar in config/books.yaml, fixed before the first run."""
    bar = bcfg.load()["pass_bar"]
    need = bar["min_trades" if kind == "stocks" else "min_trades_options"]
    a = s["account"]
    r = lambda x: "no trades" if x.get("avg_r") is None else f"{x['avg_r']:+.3f}R"   # noqa: E731
    pf = a["all"].get("profit_factor")
    out = [
        {"check": f"At least {need} trades after the split", "ok": a["after"]["n"] >= need, "detail": str(a["after"]["n"])},
        {"check": "Makes money before the split, after costs", "ok": (a["before"].get("avg_r") or 0) > 0, "detail": r(a["before"])},
        {"check": "Makes money after the split, after costs", "ok": (a["after"].get("avg_r") or 0) > 0, "detail": r(a["after"])},
        {"check": f"Profit factor above {bar['min_profit_factor']:g}", "detail": "–" if pf is None else f"{pf:.2f}",
         "ok": pf is not None and pf > bar["min_profit_factor"]},
    ]
    if kind == "stocks":
        for part in ("before", "after"):
            x, y = s["signals"][part], s["ordinary"][part]
            out.append({"check": f"Better than ordinary days {part} the split", "detail": f"{r(x)} against {r(y)}",
                        "ok": x.get("avg_r") is not None and y.get("avg_r") is not None and x["avg_r"] > y["avg_r"]})
    return out


def run(key: str, start: str, end: str, split: str | None, progress=lambda m: None, cfg: dict | None = None, data=None) -> tuple[dict, list[dict]]:
    cfg = cfg or bcfg.strategy(key)
    if cfg["kind"] == "stocks":
        data = data or StockData(progress, cfg.get("universe"))
        if not len(data.stocks):
            raise RuntimeError("no daily stock prices stored yet")
        res = run_stocks(key, cfg, start, end, data, progress)
        s = summarize(key, cfg, res, split)
        s["coverage"] = {"stocks": len(data.stocks), "source": data.members["source"], "ready_at_start": data.covered_from(start),
                         "ready_at_split": data.covered_from(split) if split else None}
    else:
        data = data or opt.Data(end)
        res = run_options(key, cfg, start, end, data, progress)
        s = summarize(key, cfg, res, split)
        if not res["picked"] and not res["skips"]:
            raise RuntimeError("no option prices stored for these dates")
    return s, res["picked"]


# --- stored runs ------------------------------------------------------------------------------------

def ensure_table() -> None:
    with get_db() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS book_backtests (
            id INTEGER PRIMARY KEY AUTOINCREMENT, strategy TEXT NOT NULL, status TEXT NOT NULL, progress TEXT,
            start_date TEXT, end_date TEXT, split_date TEXT, summary TEXT, trades TEXT,
            created_at TEXT DEFAULT (datetime('now', 'localtime')), finished_at TEXT)""")
        conn.execute("UPDATE book_backtests SET status = 'interrupted' WHERE status = 'running' AND id != ?", (_running["id"] or -1,))


def _update(run_id: int, **f) -> None:
    with get_db() as conn:
        conn.execute(f"UPDATE book_backtests SET {', '.join(k + ' = ?' for k in f)} WHERE id = ?", (*f.values(), run_id))


def busy() -> bool:
    return _running["id"] is not None


def start(strategies: list[str], start_date: str | None, end_date: str, split_date: str | None) -> list[int]:
    """Queue one run per strategy; they run one after another in the background."""
    from backend.autotune import engine
    known = bcfg.keys(enabled_only=True)
    if not strategies or any(k not in known for k in strategies):
        raise ValueError("choose at least one strategy")
    if busy():
        raise RuntimeError("a backtest of these strategies is already running")
    if why := engine.busy():
        raise RuntimeError(why)
    ensure_table()
    with _lock:
        if busy():
            raise RuntimeError("a backtest of these strategies is already running")
        defaults, ids = bcfg.load()["backtest"], []
        with get_db() as conn:
            for k in strategies:
                d = defaults[bcfg.strategy(k)["kind"]]
                lo, cut = start_date or d["start"], split_date or (None if start_date else d["split"])
                if not lo < end_date or (cut and not lo < cut < end_date):
                    raise ValueError("the dates must run start, split, end")
                ids.append((conn.execute("INSERT INTO book_backtests (strategy, status, progress, start_date, end_date, split_date) "
                                         "VALUES (?, 'running', 'waiting', ?, ?, ?)", (k, lo, end_date, cut)).lastrowid, k, lo, cut))
        _running["id"] = ids[0][0]
    threading.Thread(target=_work, args=(ids, end_date), daemon=True, name="book-backtest").start()
    return [i[0] for i in ids]


def _work(ids: list[tuple], end: str) -> None:
    from backend.autotune import engine
    shared = None
    try:
        with engine._lock:                 # one heavy job at a time
            for run_id, key, lo, cut in ids:
                step = lambda m, i=run_id: _update(i, progress=m[:200])   # noqa: E731
                try:
                    if bcfg.strategy(key)["kind"] == "stocks" and shared is None:
                        shared = StockData(step)
                    s, trades = run(key, lo, end, cut, step, data=shared if bcfg.strategy(key)["kind"] == "stocks" else None)
                    _update(run_id, status="done", progress=None, summary=json.dumps(s, default=str), trades=json.dumps(trades, default=str))
                except Exception as exc:
                    _update(run_id, status="error", progress=f"{type(exc).__name__}: {exc}"[:300])
                _update(run_id, finished_at=datetime.now().isoformat(sep=" ", timespec="seconds"))
    finally:
        _running["id"] = None


def list_runs(limit: int = 40) -> list[dict]:
    ensure_table() if not busy() else None
    with get_db() as conn:
        rows = conn.execute("SELECT id, strategy, status, progress, start_date, end_date, split_date, summary, created_at, finished_at "
                            "FROM book_backtests ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [{**dict(r), "summary": json.loads(r["summary"]) if r["summary"] else None} for r in rows]


def get_trades(run_id: int) -> list[dict] | None:
    ensure_table() if not busy() else None
    with get_db() as conn:
        r = conn.execute("SELECT trades FROM book_backtests WHERE id = ?", (run_id,)).fetchone()
    return None if r is None else json.loads(r["trades"] or "[]")


def delete_run(run_id: int) -> bool:
    with get_db() as conn:
        return conn.execute("DELETE FROM book_backtests WHERE id = ? AND status != 'running'", (run_id,)).rowcount > 0
