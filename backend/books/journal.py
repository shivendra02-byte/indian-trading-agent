"""The paper journal of the book strategies (table ``book_trades``) and its evening run.

A trade keeps the plan it started with (levels, exit rule, size), and a finished trade is never rewritten, so
neither a rule change nor a data repair changes the record. New signals are taken from sessions not processed
before (``book_state``), at most ``catch_up_days`` back.
"""

from __future__ import annotations

import json
import threading
from datetime import date, datetime

from backend.books import config as bcfg, options as opt, stocks as stk, universe
from backend.db import get_db

_lock = threading.Lock()
FIELDS = ("status", "entry_date", "entry_price", "stop", "target", "qty", "exit_date", "exit_price", "exit_reason", "pnl_r", "pnl_rupees")
FINAL = ("closed", "not_entered", "void")


def ensure_tables() -> None:
    with get_db() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS book_trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT, strategy TEXT NOT NULL, symbol TEXT NOT NULL, direction TEXT, signal_date TEXT NOT NULL,
            status TEXT NOT NULL, entry_date TEXT, entry_price REAL, stop REAL, target REAL, qty INTEGER, exit_date TEXT, exit_price REAL,
            exit_reason TEXT, pnl_r REAL, pnl_rupees REAL, plan TEXT NOT NULL, extra TEXT, regime TEXT,
            created_at TEXT DEFAULT (datetime('now', 'localtime')), updated_at TEXT, UNIQUE (strategy, symbol, signal_date));
        CREATE TABLE IF NOT EXISTS book_state (
            strategy TEXT PRIMARY KEY, last_day TEXT, last_run TEXT, result TEXT);
        """)


def _row(r) -> dict:
    d = dict(r)
    d["plan"], d["extra"] = json.loads(d["plan"]), json.loads(d["extra"]) if d["extra"] else {}
    return d


def trades(strategy: str | None = None, status: str | None = None, limit: int = 100_000) -> list[dict]:
    ensure_tables()
    where, args = ["1=1"], []
    if strategy:
        where.append("strategy = ?")
        args.append(strategy)
    if status:
        where.append("status = ?")
        args.append(status)
    with get_db() as conn:
        return [_row(r) for r in conn.execute(
            f"SELECT * FROM book_trades WHERE {' AND '.join(where)} ORDER BY COALESCE(exit_date, '9999') DESC, signal_date DESC, id DESC LIMIT ?",
            (*args, limit))]


def _save(tid: int, out: dict) -> None:
    vals = [out.get(k) for k in FIELDS]
    with get_db() as conn:
        conn.execute(f"UPDATE book_trades SET {', '.join(k + ' = ?' for k in FIELDS)}, extra = ?, updated_at = datetime('now', 'localtime') WHERE id = ?",
                     (*vals, json.dumps(out.get("extra") or {}), tid))


def _add(key: str, symbol: str, direction: str, day: str, regime: str | None, plan: dict, out: dict) -> int | None:
    with get_db() as conn:
        tid = conn.execute("INSERT OR IGNORE INTO book_trades (strategy, symbol, direction, signal_date, status, regime, plan) VALUES (?,?,?,?,?,?,?)",
                           (key, symbol, direction, day, out["status"], regime, json.dumps(plan))).lastrowid
        if not conn.execute("SELECT changes()").fetchone()[0]:
            return None
    _save(tid, out)
    return tid


def state(key: str) -> dict:
    ensure_tables()
    with get_db() as conn:
        r = conn.execute("SELECT * FROM book_state WHERE strategy = ?", (key,)).fetchone()
    return {**dict(r), "result": json.loads(r["result"] or "{}")} if r else {}


def _set_state(key: str, last_day: str | None, result: dict) -> None:
    with get_db() as conn:
        conn.execute("INSERT OR REPLACE INTO book_state (strategy, last_day, last_run, result) VALUES (?, ?, ?, ?)",
                     (key, last_day, datetime.now().isoformat(sep=" ", timespec="seconds"), json.dumps(result)))


def _todo(days: list[str], key: str) -> list[str]:
    """Sessions of ``days`` still to be processed for new signals."""
    c = bcfg.load()
    after = state(key).get("last_day")
    days = [d for d in days[-int(c["catch_up_days"]):] if d >= c["journal_start"]]
    return [d for d in days if d > after] if after else days[-1:]


def run(kind: str) -> dict:
    """The evening run of one kind of strategy ("stocks" / "options")."""
    from backend.system_state import is_paused
    if is_paused():
        return {"status": "skipped", "reason": "paused"}
    if not _lock.acquire(blocking=False):
        return {"status": "busy", "reason": "already running"}
    try:
        ensure_tables()
        return {"status": "ok", "strategies": (_run_stocks if kind == "stocks" else _run_options)()}
    finally:
        _lock.release()


def _each(kind: str, fn) -> dict:
    """A strategy that is switched off still has its open trades followed to their exit."""
    out = {}
    for key in bcfg.keys(kind):
        try:
            cfg = bcfg.strategy(key)
            last, res = fn(key, cfg)
        except Exception as exc:           # one strategy never stops the others
            last, res = state(key).get("last_day"), {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:200]}
        _set_state(key, last, res)
        out[key] = res
    return out


def _run_stocks() -> dict:
    from backend.backtest.turning_points import split_bars
    from backend.signals.regime import label_series, regime_at
    members = universe.members()["stocks"]
    tokens = {s["symbol"]: s["token"] for s in members}
    from backend.marketdata.instruments import spot_instrument
    loaded: dict[str, dict] = {}

    def load(symbol: str) -> dict | None:
        if symbol not in loaded:
            tok = tokens.get(symbol) or (spot_instrument(symbol) or {}).get("instrument_token")
            bars = universe.recent(tok) if tok else []
            loaded[symbol] = {"bars": bars, "days": [b["ts"][:10] for b in bars], "splits": split_bars(bars)} if bars else None
        return loaded[symbol]

    for s in members:
        load(s["symbol"])
    have = {sym: d for sym, d in loaded.items() if d and len(d["bars"]) >= 80}
    wide = dict(have)                  # a strategy with ``universe: wide`` looks at F&O + NIFTY 500 stocks
    if any(bcfg.strategy(k)["enabled"] and bcfg.strategy(k).get("universe") == "wide" for k in bcfg.keys("stocks")):
        for s in universe.members("wide")["stocks"]:
            tokens.setdefault(s["symbol"], s["token"])
            d = load(s["symbol"])
            if d and len(d["bars"]) >= 80:
                wide[s["symbol"]] = d
    counts: dict[str, int] = {}
    for d in have.values():
        for day in d["days"][-10:]:
            counts[day] = counts.get(day, 0) + 1
    need = bcfg.load()["min_coverage"] * max(1, len(have))
    ready = sorted(day for day, n in counts.items() if n >= need)
    tok = universe.nifty_token()
    nifty = universe.recent(tok) if tok else []
    ndays, labels = [b["ts"][:10] for b in nifty], label_series(nifty) if nifty else []

    def one(key: str, cfg: dict) -> tuple[str | None, dict]:
        for t in [*trades(key, "open"), *trades(key, "waiting")]:
            d = load(t["symbol"])
            if d:
                _save(t["id"], stk.follow(t["plan"], d["bars"], d["splits"]))
        last = state(key).get("last_day")
        if not cfg["enabled"]:
            return last, {"status": "off"}
        todo = _todo(ready, key)
        found: dict[str, list] = {d: [] for d in todo}
        if todo:
            for sym, d in (wide if cfg.get("universe") == "wide" else have).items():
                d.setdefault("x", None)
                if d["x"] is None:
                    d["x"] = stk.indicators(d["bars"])
                for sig in stk.find(bcfg.rule_of(key, cfg), d["bars"], d["x"], cfg):
                    day = d["days"][sig["t"]]
                    if day in found and stk.liquid(d["x"], sig["t"], cfg):
                        found[day].append({"symbol": sym, "rank": sig["rank"], "sig": sig})
        new = 0
        for day in todo:
            i = next((n for n in range(len(ndays) - 1, -1, -1) if ndays[n] <= day), None)
            regime = regime_at(labels, i) if i is not None else None
            held = [{"symbol": t["symbol"], "until": t["exit_date"]} for t in trades(key)
                    if t["status"] in ("open", "waiting") or (t["status"] == "closed" and t["exit_date"] > day)]
            ok = [c for c in found[day] if not bcfg.skipped(cfg, symbol=c["symbol"], regime=regime)]
            for c in stk.pick(ok, held, day, cfg["account"]):
                d = wide[c["symbol"]]
                p = stk.plan(c["sig"], d["bars"], d["x"]["atr"][c["sig"]["t"]], cfg)
                new += _add(key, c["symbol"], "long", day, regime, p, stk.follow(p, d["bars"], d["splits"])) is not None
        return (todo[-1] if todo else last), {"status": "ok", "stocks": len(have), "days": todo, "signals": sum(map(len, found.values())), "new": new}

    return _each("stocks", one)


def _leg_keys(pos: dict) -> list[str] | None:
    """Kite's name of each leg (a calendar holds one strike in two expiries)."""
    from backend.marketdata.instruments import option_contracts
    out = []
    for leg in pos["legs"]:
        c = next((c for c in option_contracts(pos["symbol"], leg["expiry"])
                  if float(c["strike"]) == float(leg["strike"]) and c["instrument_type"] == leg["type"]), None)
        if not c:
            return None
        out.append(f"{c['exchange']}:{c['tradingsymbol']}")
    return out


def check_options(now: datetime | None = None, client=None) -> dict:
    """After each NSE 1H bar: open option trades on live quotes. Take profit or stop closes the trade, and so does the
    15:15 check on the day before the expiry. The evening run still checks the closing prices, so a missed hour
    (no Kite login, paused) is caught there."""
    from backend.options.spreads import EXIT_DAY_TIME, _mid
    from backend.system_state import is_paused
    now = now or datetime.now()
    day, at = now.date().isoformat(), now.strftime("%H:%M")
    if not bcfg.load()["options"].get("hourly_check"):
        return {"status": "skipped", "reason": "hourly check off"}
    if is_paused():
        return {"status": "skipped", "reason": "paused"}
    if not "09:15" <= at < "15:30":            # quotes after the close are stale; the evening run has the closing prices
        return {"status": "skipped", "reason": "market closed"}
    if not _lock.acquire(blocking=False):
        return {"status": "busy", "reason": "already running"}
    try:
        rows = [t for key in bcfg.keys("options") for t in trades(key, "open") if t["entry_date"] < day]
        if not rows:
            return {"status": "ok", "checked": 0, "closed": []}
        keys = {t["id"]: _leg_keys(t["plan"]) for t in rows}
        try:
            if client is None:
                from backend.brokers.kite import get_authenticated_client
                client = get_authenticated_client()
            quotes = client.quote(sorted({k for ks in keys.values() for k in ks or ()})) or {}
        except Exception as exc:
            return {"status": "error", "reason": f"Kite: {type(exc).__name__}"}
        data, checked, closed, missing = opt.Data(day), 0, [], []
        for t in rows:
            pos = t["plan"]
            prices = [_mid(quotes.get(k) or {})[0] for k in keys[t["id"]] or ()]
            # A missing leg, or a loss past the most the position can lose: the quotes can't be right.
            if not prices or None in prices or opt.gross_points(pos, prices) < -1.1 * pos["worst"]:
                missing.append(t["symbol"])
                continue
            why = opt.hit(pos, prices) or ("day_before_expiry" if day >= pos["last_day"] and at >= EXIT_DAY_TIME else None)
            _save(t["id"], opt.result(pos, prices, day, why, data, at))
            checked += 1
            if why:
                closed.append({"strategy": t["strategy"], "symbol": t["symbol"], "reason": why})
        return {"status": "ok", "checked": checked, "closed": closed, **({"no_quotes": missing} if missing else {})}
    finally:
        _lock.release()


def _run_options() -> dict:
    today = date.today().isoformat()
    data = opt.Data(today)

    def one(key: str, cfg: dict) -> tuple[str | None, dict]:
        for t in trades(key, "open"):
            _save(t["id"], opt.follow(t["plan"], data.days(t["symbol"], t["entry_date"], today), data))
        last = state(key).get("last_day")
        if not cfg["enabled"]:
            return last, {"status": "off"}
        stored = {s: data.days(s, bcfg.load()["journal_start"], today) for s in cfg["symbols"]}
        common = sorted(set.intersection(*(set(d) for d in stored.values()))) if stored else []
        todo, new, why = _todo(common, key), 0, {}
        for day in todo:
            for s in cfg["symbols"]:
                if any(t["status"] == "open" or (t["exit_date"] or "") >= day for t in trades(key) if t["symbol"] == s and t["status"] != "void"):
                    why[s] = "a trade is already open"
                    continue
                pos, reason = opt.entry(bcfg.rule_of(key, cfg), s, day, cfg, data)
                why[s] = reason or "opened"
                if pos:
                    new += _add(key, s, "neutral", day, pos["regime"], pos, opt.follow(pos, stored[s], data)) is not None
        return (todo[-1] if todo else last), {"status": "ok", "days": todo, "new": new, "why": why}

    return _each("options", one)


def today_view(today: str | None = None) -> dict:
    """The Today page's card: what is open or waiting, what opened and closed on the last session, the record."""
    from backend.research.stats import stats
    rows = trades()
    today = today or date.today().isoformat()
    done = [t for t in rows if t["status"] == "closed"]
    known = bcfg.load()["strategies"]
    labels, copies = {k: s["label"] for k, s in known.items()}, {k for k, s in known.items() if s.get("copy_of")}
    session = max([today if any(t["exit_date"] == today or t["entry_date"] == today for t in rows) else "",
                   *(t["exit_date"] for t in done), *(t["entry_date"] or "" for t in rows)], default="") or None
    brief = lambda t: {**{k: t[k] for k in ("id", "strategy", "symbol", "status", "entry_date", "entry_price", "stop", "target", "exit_reason",   # noqa: E731
                                            "pnl_r", "pnl_rupees")}, "label": labels.get(t["strategy"], t["strategy"]), "copy": t["strategy"] in copies}
    live = [t for t in rows if t["status"] == "open"]
    own = [t for t in live if t["strategy"] not in copies]       # a test copy mostly holds the same trades: not in the totals
    total = stats([t for t in done if t["strategy"] not in copies])
    return {"session": session, "open": [brief(t) for t in live], "waiting": [brief(t) for t in rows if t["status"] == "waiting"],
            "closed": [brief(t) for t in done if t["exit_date"] == session], "opened": [brief(t) for t in rows if session and t["entry_date"] == session],
            "open_r": round(sum(t["pnl_r"] or 0 for t in own), 2), "open_rupees": sum(t["pnl_rupees"] or 0 for t in own), "open_n": len(own),
            "record": {k: total.get(k) for k in ("n", "win_rate", "avg_r", "total_r", "pnl_rupees")}}
