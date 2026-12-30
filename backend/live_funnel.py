"""Where do the trades of the 10 live strategies stop? (asked 30 Dec 2026)

    python -m backend.live_funnel --days 15

Per live strategy: what was checked, what stopped it and how many signals came through. Sweeps, breakouts and option
spreads are counted from what their scans stored. The trend and book strategies store no reasons, so their rules are
applied again, with today's settings, to the stored prices of the same days. Read-only: every connection is opened
with SQLite's ``mode=ro``. Nothing is stored, sent or changed.
"""

from __future__ import annotations

import argparse
import re
import sqlite3
import types
from collections import Counter
from contextlib import contextmanager
from datetime import date, timedelta
from urllib.parse import quote

from backend import db

TOP = 8
# (what kind of block, text found in the reason); the first match counts
KINDS = (("one lot is too big", ("lot risks", "lot over", "skipped: stop risk", "one lot")),
         ("news or US data", ("window", "policy", "budget", "event", "calendar", "news")),
         ("stop or target", ("stop too wide", "stop only", "no room", "target", "min r:r", "r:r")),
         ("volume", ("volume",)),
         ("market regime", ("regime", "not allowed in", "blocked in", "unstable")),
         ("bigger trend", ("trend",)),
         ("prices or contract", ("bars", "stale", "ban", "spread", "quote", "data", "contract", "expiry")))


@contextmanager
def read_only():
    """Every database connection of this process refuses writes."""
    def connect(path, **kw):
        return sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True, **kw)
    was = db.sqlite3
    db.sqlite3 = types.SimpleNamespace(**{**vars(sqlite3), "connect": connect})
    try:
        yield
    finally:
        db.sqlite3 = was


def kind(reason: str) -> str:
    low = reason.lower()
    return next((k for k, words in KINDS if any(w in low for w in words)), "no pattern")


def plain(reason: str) -> str:
    return re.sub(r"(?<![A-Za-z\d])\d+(?:[.,]\d+)*(?![\dH]|-bar|-day)", "#", reason.strip())[:110]      # keeps 4H, EMA20, 20-bar


def parts(reason: str | None) -> list[tuple[str | None, str]]:
    """A rejected instrument's stored text as (setup label, reason) pairs; a label-less text applies to every setup."""
    out = []
    for p in re.split(r"; (?=(?:long|short) [^:;]+: )", reason or ""):
        m = re.match(r"(?:long|short) ([^:;]+): (.+)", p, re.S)
        out.append((m[1], m[2]) if m else (None, p))
    return [(a, b) for a, b in out if b.strip()]


LABELS = {"sweep_range": lambda s: s.startswith("liquidity sweep") and "trend" not in s,
          "breakout": lambda s: s in ("breakout", "breakdown")}


def _tables(conn) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def _count_lines(reasons: Counter, top: int = TOP) -> list[str]:
    if not reasons:
        return []
    kinds: Counter = Counter()
    for r, n in reasons.items():
        kinds[kind(r)] += n
    total = sum(kinds.values())
    out = ["  stopped by: " + ", ".join(f"{k} {n} ({100 * n / total:.0f}%)" for k, n in kinds.most_common())]
    return out + [f"    x{n}: {r}" for r, n in reasons.most_common(top)]


def scan_setup(setup: str, book: str, since: str) -> list[str]:
    """Sweeps and breakouts, from the hourly scans' stored rows."""
    from backend.journal.funnel import book_of
    scan = "mcx_1h" if book == "mcx" else "fno_1h"
    with db.get_db() as conn:
        have = _tables(conn)
        if "scan_candidates" not in have:
            return ["  no scans stored"]
        runs = conn.execute("SELECT COUNT(*) n, COUNT(DISTINCT signal_date) d FROM scan_runs WHERE segment = ? AND signal_date >= ? "
                            "AND status = 'ok'", (scan, since)).fetchone()
        rows = [r for r in conn.execute("SELECT symbol, setup, valid, shortlisted, reject_reason FROM scan_candidates "
                                        "WHERE segment = ? AND signal_date >= ?", (scan, since)) if book_of(scan, r["symbol"]) == book]
        jr = conn.execute("SELECT decision, panel_decision, COUNT(*) n FROM trade_journal WHERE segment = ? AND setup = ? AND signal_date >= ? "
                          "AND decision != 'near_miss' GROUP BY 1, 2 ORDER BY 3 DESC", (book, setup, since)).fetchall() if "trade_journal" in have else []
    reasons, whole, lots, valid, short = Counter(), Counter(), [], 0, 0
    for r in rows:
        if r["setup"] == setup:
            valid += bool(r["valid"])
            short += bool(r["shortlisted"])
        if r["valid"] or (r["setup"] and r["setup"] != setup):
            continue
        for label, why in ([(None, r["reject_reason"] or "")] if r["setup"] else parts(r["reject_reason"])):
            if label is None and not r["setup"]:
                whole[plain(why)] += 1                       # the whole instrument was left out that hour
            elif r["setup"] or LABELS[setup](label):
                reasons[plain(why)] += 1
                if m := re.search(r"1 lot risks ₹([\d,]+)", why):
                    lots.append(int(m[1].replace(",", "")))
    out = [f"  {runs['n']} hourly scans on {runs['d']} days; passed every rule {valid}, shortlisted {short}", *_count_lines(reasons)]
    if lots:
        lots.sort()
        out.append(f"  too big for one lot: {len(lots)}; one lot risked ₹{lots[0]:,} to ₹{lots[-1]:,}, half of them under ₹{lots[len(lots) // 2]:,}")
    if whole:
        out += ["  contract left out for the whole hour:", *[f"    x{n}: {r}" for r, n in whole.most_common(5)]]
    if jr:
        out.append("  journal: " + ", ".join(f"{r['decision']}{' (' + r['panel_decision'] + ')' if r['panel_decision'] else ''} {r['n']}" for r in jr))
    return out


def spreads(since: str) -> list[str]:
    with db.get_db() as conn:
        have = _tables(conn)
        rows = conn.execute("SELECT symbol, result, signal, regime FROM spread_scans WHERE substr(at, 1, 10) >= ? AND manual = 0",
                            (since,)).fetchall() if "spread_scans" in have else []
        made = conn.execute("SELECT decision, COUNT(*) n FROM option_spreads WHERE signal_date >= ? GROUP BY 1", (since,)).fetchall() \
            if "option_spreads" in have else []
    out = []
    for sym in sorted({r["symbol"] for r in rows}):
        mine = [r for r in rows if r["symbol"] == sym]
        why = Counter(plain(r["result"] or "") for r in mine if "shortlisted" not in (r["result"] or ""))
        regimes = Counter(r["regime"] for r in mine if r["regime"])
        out.append(f"  {sym}: {len(mine)} scans, chart signal in {sum(bool(r['signal']) for r in mine)}"
                   + ("; regime " + ", ".join(f"{k} {n}" for k, n in regimes.most_common(4)) if regimes else ""))
        out += [f"    x{n}: {r}" for r, n in why.most_common(6)]
    out.append("  spreads recorded: " + (", ".join(f"{r['decision']} {r['n']}" for r in made) or "none"))
    return out if rows else ["  no scans stored", *out]


def _held(trades: list[dict], day: str) -> bool:
    return any(t["entry_date"] <= day and (t["status"] == "open" or (t.get("exit_date") or "9999") > day) for t in trades)


def trend_book(key: str, since: str) -> list[str]:
    """The daily trend books, day by day, on completed bars."""
    from backend.research import config as rcfg, trend
    p = rcfg.strategy(key)
    model = trend.model_of(key, p)
    state = trend.SIMULATORS[model][1]
    out, entered = [], 0
    for sym in p["instruments"]:
        bars = trend.daily_bars(sym)
        trades = trend.run_trades(key, p, symbols=[sym])[0]
        dates, seen, last = [b["ts"][:10] for b in bars], Counter(), {}
        for i, day in enumerate(dates):
            if day < since:
                continue
            if model == "tsmom" and not trend.is_rebalance(dates, i, int(p["rebalance_weekday"])):
                continue
            last = trend._state_of(state, bars[:i + 1], p)
            sig = last.get("signal")
            if _held(trades, day):
                seen["already in a trade"] += 1
            elif sig is None:
                seen["not enough price history"] += 1
            elif sig == "flat":
                seen[last.get("note") or {"trend_ewma": "averages not 1 ATR apart", "tsmom": "momentum too weak",
                                          "donchian_squeeze": "no close beyond the 20-day range"}.get(model, "no signal")] += 1
            elif not p.get(f"{sig}_enabled", True):
                seen[f"{sig} signal, side switched off"] += 1
            else:
                seen[f"{sig} signal"] += 1
        new = [t for t in trades if t["entry_date"] >= since]
        entered += len(new)
        extra = "".join(f", {n} {last[k]}" for k, n in (("gap_atr", "gap in ATR"), ("value", "momentum"), ("atr_rank", "ATR rank")) if last.get(k) is not None)
        out.append(f"  {sym}: " + (", ".join(f"{k} {n}" for k, n in seen.most_common()) or "no completed day") + f"; new trades {len(new)}{extra}")
    unit = "weekly decisions" if model == "tsmom" else "days"
    return [f"  counted in {unit}; new trades {entered}", *out]


def donchian_1h(since: str) -> list[str]:
    from backend.research import classic_1h, config as rcfg
    key = "donchian_1h"
    p, out, entered = rcfg.strategy(key), [], 0
    for sym in p["instruments"]:
        bars = classic_1h.bars_for(sym, "1h")
        trades = classic_1h.run(key, p, "1h", symbols=[sym], cache={(sym, "1h"): bars})
        seen, last = Counter(), {}
        ends = {b["ts"][:10]: i for i, b in enumerate(bars) if b["ts"][:10] >= since}
        for day, i in ends.items():
            last = classic_1h.state(key, bars[:i + 1], p, "1h")
            sig = last.get("signal")
            seen["already in a trade" if _held(trades, day) else "not enough price history" if sig is None else "inside the 20-day range" if sig == "flat"
                 else f"{sig} signal, side switched off" if not p.get(f"{sig}_enabled", True) else f"{sig} signal"] += 1
        new = [t for t in trades if t["entry_date"] >= since]
        entered += len(new)
        gap = f"; needs {100 * (last['entry_high'] / last['close'] - 1):+.1f}% to reach the 20-day high" if last.get("entry_high") else ""
        out.append(f"  {sym}: " + (", ".join(f"{k} {n}" for k, n in seen.most_common()) or "no prices") + f"; new trades {len(new)}{gap}")
    return [f"  counted in days, on each day's last 1H close; new trades {entered}", *out]


# Each step adds one rule back; the last step is the live rule
STEPS = {"panic_quiet": (("panic day, then a retest on any volume", {"max_retest_volume": 1e9}), ("retest on quiet volume (live rule)", {})),
         "breakout_tight": (("breakout, then a dip and a new push up", {"max_range_atr": 1e9, "min_body": 0}),
                            ("from a tight range", {"min_body": 0}), ("strong breakout candle (live rule)", {}))}


def book_stocks(key: str, since: str) -> list[str]:
    from backend.books import config as bcfg, stocks, universe
    cfg = bcfg.strategy(key)
    rule, members = bcfg.rule_of(key, cfg), universe.members("wide" if cfg.get("universe") == "wide" else None)["stocks"]
    heavy = cfg.get("panic_volume") or cfg.get("breakout_volume")
    volume_days, n, counts = 0, 0, Counter()
    for s in members:
        bars = universe.recent(s["token"])
        if len(bars) < 80:
            continue
        n += 1
        x = stocks.indicators(bars)
        volume_days += sum(b["ts"][:10] >= since and (v or 0) >= heavy for b, v in zip(bars, x["vol"]))
        for name, change in STEPS[key]:
            counts[name] += sum(bars[g["t"]]["ts"][:10] >= since for g in stocks.find(rule, bars, x, {**cfg, **change}))
    return [f"  {n} stocks; days with {heavy:g}x volume or more: {volume_days}", *[f"  {name}: {counts[name]}" for name, _ in STEPS[key]]]


def butterfly(since: str) -> list[str]:
    from backend.books import config as bcfg, journal, options
    key = "iron_butterfly"
    cfg, today, out = bcfg.strategy(key), date.today().isoformat(), []
    data, mine = options.Data(today), journal.trades(key)
    for sym in cfg["symbols"]:
        seen: Counter = Counter()
        for day in data.days(sym, since, today):
            if any(t["symbol"] == sym and t["entry_date"] and t["entry_date"] < day and (t["exit_date"] or "9999") >= day for t in mine):
                seen["a trade is already open"] += 1
            else:
                seen[options.entry(bcfg.rule_of(key, cfg), sym, day, cfg, data)[1] or "signal"] += 1
        out.append(f"  {sym}: " + (", ".join(f"{k} {n}" for k, n in seen.most_common()) or "no option prices stored"))
    return ["  counted in days", *out]


SECTIONS = (
    ("Liquidity sweep, stock futures", lambda s: scan_setup("sweep_range", "stock_futures", s)),
    ("Liquidity sweep, MCX", lambda s: scan_setup("sweep_range", "mcx", s)),
    ("20-bar breakout, MCX", lambda s: scan_setup("breakout", "mcx", s)),
    ("20-bar breakout, index futures", lambda s: scan_setup("breakout", "index_futures", s)),
    ("Option spreads", spreads),
    ("Iron butterfly", butterfly),
    ("EWMA trend, buys only", lambda s: trend_book("trend_ewma", s)),
    ("Gold and silver momentum", lambda s: trend_book("tsmom_metals", s)),
    ("Donchian squeeze breakout", lambda s: trend_book("donchian_squeeze", s)),
    ("Donchian 20/10-day, buys", donchian_1h),
    ("Panic low, very quiet retest", lambda s: book_stocks("panic_quiet", s)),
    ("Tight breakout, then a dip", lambda s: book_stocks("breakout_tight", s)),
)


def report(days: int = 15, today: date | None = None) -> str:
    today = today or date.today()
    since = (today - timedelta(days=days - 1)).isoformat()
    out = [f"Live strategies: where trades stop, {since} to {today.isoformat()} (read-only)",
           "Sweeps, breakouts and spreads: the rules in force on each day. The others: today's rules on the same days.",
           "A stock or contract that a scan followed for one setup keeps no reasons for its other setups that hour."]
    with read_only():
        for name, fn in SECTIONS:
            out += ["", f"== {name} =="]
            try:
                out += fn(since)
            except Exception as exc:           # one strategy never hides the others
                out.append(f"  could not be read: {type(exc).__name__}: {exc}"[:200])
    return "\n".join(out)


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description="Read-only: where the live strategies' trades stop")
    p.add_argument("--days", type=int, default=15, help="calendar days, today included")
    print(report(max(1, p.parse_args(argv).days)))


if __name__ == "__main__":
    main()
