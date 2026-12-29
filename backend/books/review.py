"""The weekly AI review of the book strategies: Saturday from 08:45 (Sunday catches up), one AI call. It reads the
paper journal, the latest backtest and the latest Auto-Tune result of each strategy; it never changes a rule."""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, time, timedelta
from typing import Callable

from backend import review_memory
from backend.books import config as bcfg
from backend.db import get_db
from backend.research.postmortem import week_bounds
from backend.research.stats import grouped, stats

log = logging.getLogger(__name__)
RUN_AT = time(8, 45)
SECTIONS = ("What to watch", "Proposed experiments")


def ensure_table() -> None:
    with get_db() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS book_reviews (
            week_start TEXT PRIMARY KEY, week_end TEXT NOT NULL, created_at TEXT DEFAULT (datetime('now', 'localtime')),
            summary TEXT, ai_status TEXT, ai_model TEXT, ai_review TEXT)""")


def due(now: datetime) -> date | None:
    """The week to review at ``now``, or None (not the weekend yet, switched off, or already done)."""
    if not bcfg.load()["review"]["enabled"] or now.weekday() < 5 or (now.weekday() == 5 and now.time() < RUN_AT):
        return None
    start, _ = week_bounds(now.date())
    ensure_table()
    full_from = datetime.combine(start + timedelta(days=5), RUN_AT).isoformat(sep=" ")
    with get_db() as conn:
        done = conn.execute("SELECT 1 FROM book_reviews WHERE week_start = ? AND created_at >= ?", (start.isoformat(), full_from)).fetchone()
    return None if done else start


def _tuned(key: str) -> dict | None:
    from backend.autotune import engine
    for r in engine.list_runs(group="books"):
        res = ((engine.get_run(r["id"]) or {}).get("results") or {}).get(key)
        if res and res.get("verdict"):
            v = res["verdict"]
            return {"run": r["id"], "current_rules_after_split": (res["baseline"] or {}).get("test"), "best_change": v.get("label"),
                    "passed": v["passed"], "failed_checks": [c["check"] for c in v.get("checks") or [] if not c["ok"]]}
    return None


def build_summary(start: date, end: date) -> dict:
    from backend.books.backtest import list_runs
    from backend.books.journal import trades
    c, runs = bcfg.load(), list_runs(100)
    need = c["review"]["min_trades"]
    lo, hi = start.isoformat(), end.isoformat()
    out: dict = {"week": [lo, hi], "journal_start": c["journal_start"], "min_trades": need, "closed_this_week": 0, "strategies": {}}
    for key in bcfg.keys():
        s, rows = bcfg.strategy(key), [t for t in trades(key) if t["signal_date"] <= hi]
        week = [t for t in rows if t["status"] == "closed" and lo <= t["exit_date"] <= hi]
        bt = next((r for r in runs if r["strategy"] == key and r["status"] == "done"), None)
        out["closed_this_week"] += len(week)
        out["strategies"][key] = {
            "label": s["label"], "copy_of": s.get("copy_of"), "enabled": s["enabled"], "kind": s["kind"],
            "settings": {k: v for k, v in s.items() if k not in ("key", "label", "kind", "account", "book", "enabled", "off_since")},
            "this_week": stats(week, need), "since_start": stats([t for t in rows if t["status"] == "closed" and t["exit_date"] <= hi], need),
            "since_start_by_exit": grouped([t for t in rows if t["status"] == "closed" and t["exit_date"] <= hi], lambda t: t["exit_reason"]),
            "closed": [{k: t[k] for k in ("symbol", "entry_date", "exit_date", "exit_reason", "pnl_r", "pnl_rupees", "regime")} for t in week][:20],
            "open": [{k: t[k] for k in ("symbol", "entry_date", "pnl_r")} for t in rows if t["status"] == "open"][:12],
            "latest_backtest": bt and {"id": bt["id"], "period": f"{bt['start_date']} to {bt['end_date']}", "split": bt["split_date"],
                                       **{k: bt["summary"].get(k) for k in ("account", "signals", "ordinary", "checks", "passed")}},
            "latest_auto_tune": _tuned(key)}
    return out


def _prompt(summary: dict, earlier: list[dict]) -> str:
    return (
        "You review one week of PAPER strategies for an Indian trader who does not program. The ideas come from trading "
        "books (Danes on options; Al Brooks on price action; Coulling on volume); the exact numbers are our own reading of "
        "them. Options: iron butterfly and calendar spread on NIFTY and SENSEX. Stocks: buy setups on NIFTY 200 daily "
        "bars. A strategy with copy_of is a test copy of that one with the changes in its note: compare the two, never add them up. Nothing here is traded or alerted. R = result after costs / the amount risked. 'ordinary' = buying the same "
        "stocks on ordinary days: a setup is only worth something if it beats that. 'signals' = every signal, 'account' = "
        "the ones that fitted the paper account.\n\n"
        "Write markdown with exactly these headings:\n## Earlier suggestions\n## This week\n## Paper record against the backtest\n"
        "## What to watch\n## Proposed experiments\n\nRules:\n"
        f"- Under {summary['min_trades']} closed trades: say 'too early to judge' and draw no conclusion from the paper record.\n"
        "- A strategy with enabled false is switched off: at most one line, no experiment.\n"
        "- A strategy whose backtest failed its checks, or that has no backtest yet: say so plainly.\n"
        "- At most 3 experiments, each naming one setting shown in that strategy's 'settings', its new value and why. Don't "
        "repeat a change Auto-Tune already rejected. Never suggest real money.\n"
        "- Earlier suggestions: say for each whether it was done, still open or no longer relevant ('none yet' if there are none).\n"
        "- Plain words, short sentences, under 450 words.\n\n"
        f"EARLIER REVIEWS (JSON):\n{json.dumps(earlier)}\n\nSUMMARY (JSON):\n{json.dumps(summary, default=str)[:40000]}\n")


def run(week_start: date | None = None, with_ai: bool = True, llm_call: Callable[[str], tuple[str, str]] | None = None) -> dict:
    from backend.journal.postmortem import _default_llm_call, review_result
    from backend.system_state import is_paused
    start, end = week_bounds(week_start or date.today())
    ensure_table()
    summary = build_summary(start, end)
    if not with_ai:
        ai = {"status": "skipped: not requested"}
    elif is_paused():
        ai = {"status": "skipped: system paused (run again after resuming)"}
    elif not any(s["since_start"]["n"] or s["open"] or s["latest_backtest"] for s in summary["strategies"].values()):
        ai = {"status": "skipped: no trades or backtests yet"}
    else:
        try:
            text, model = (llm_call or _default_llm_call)(_prompt(summary, review_memory.earlier_reviews("book_reviews", start, SECTIONS)))
            ai = review_result(text, model)
        except Exception as exc:
            log.warning("book review failed: %s", exc)
            ai = {"status": f"error: {type(exc).__name__}"}
    with get_db() as conn:
        conn.execute("INSERT OR REPLACE INTO book_reviews (week_start, week_end, created_at, summary, ai_status, ai_model, ai_review) "
                     "VALUES (?, ?, datetime('now', 'localtime'), ?, ?, ?, ?)",
                     (start.isoformat(), end.isoformat(), json.dumps(summary, default=str), ai["status"], ai.get("model"), ai.get("review")))
    return {"status": "ok", "week_start": start.isoformat(), "ai_status": ai["status"], "closed": summary["closed_this_week"]}


def reviews() -> list[dict]:
    ensure_table()
    with get_db() as conn:
        return [dict(r) for r in conn.execute("SELECT week_start, week_end, created_at, ai_status, ai_model, ai_review FROM book_reviews "
                                              "ORDER BY week_start DESC LIMIT 52")]
