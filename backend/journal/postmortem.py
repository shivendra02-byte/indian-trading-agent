"""Weekly post-mortem over the trade journal (agreed 22 Nov 2026).

Every Saturday from 08:00 IST (Sunday catches up a missed Saturday) the week's
closed journal records are reviewed:

* each trade gets cause tags computed from stored data (no AI, no cost);
* the week is summarised by setup, direction, regime and segment, next to the
  previous four weeks and the latest backtest of the same segment;
* the paper book (live trades you were alerted to) is compared with shadow records and with
  the trades you marked as taken;
* rule adherence: trade limits, open positions and the daily loss stop;
* one AI review (Claude) turns that into what went right/wrong and at most three
  proposed experiments. It never changes rules: proposals go through a backtest
  and your approval. The AI call is skipped while the system is paused.

Results are stored in ``weekly_postmortems`` (one row per week, re-runs replace it).
"""

from __future__ import annotations

import json
import logging
import re
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
from typing import Callable

from backend import review_memory
from backend.db import get_db
from backend.decision.config import get_config
from backend.journal import other_books, reasons
from backend.journal.learning import MIN_SAMPLE, stats
from backend.journal.panel import was_alerted
from backend.journal.store import list_records
from backend.journal.dedupe import dedupe_same_trade

log = logging.getLogger(__name__)

RUN_AT = time(8, 0)                      # Saturday, after Friday's MCX close
CASH_SEGMENTS = ("cash_swing", "cup_handle", "wolfe", "cash_reversal", "vcp", "high52", "winner_dip", "lowvol_mom", "sector_leaders", "triangle")
PAPER_DECISIONS = ("shortlisted", "approved")
STOP_EXITS = ("stop", "gap_stop")
AFTER_EXIT_BARS = 5

# 5 Dec 2026 (first week of shadow-only results): a group is evidence only with enough trades
# *and* enough separate days. Twelve ORB shorts on one morning are one bet on the market, not twelve.
MIN_DAYS = 15
ROLLING_WEEKS = 8                       # the stats behind the verdicts; the week itself is highlighted
RATIO_KEYS = ("sharpe_trade", "sortino_trade", "sharpe_annual", "sortino_annual", "calmar")
LIVE_VS_BACKTEST_MIN = 10               # fewer live trades: no inside/outside verdict
NSE_SEGMENTS = ("stock_futures", "index_futures", "nifty_options", "cash_swing", "cup_handle", "wolfe",
                "cash_reversal", "vcp", "high52", "winner_dip", "lowvol_mom", "sector_leaders", "triangle")

TAGS = {
    "bad_entry": "Stopped out without ever reaching +0.5R",
    "no_follow_through": "Small loss on a time or session exit, never reached +0.5R",
    "gave_back_profit": "Reached +1R or more, then closed at or below 0R",
    "gap_loss": "Exit on a gap through the stop",
    "stop_too_tight": f"Stopped out, then the original target was hit within {AFTER_EXIT_BARS} bars",
    "against_trend": "Higher timeframe or daily trend was against the trade at entry",
    "event_hit": "RBI / Budget / FOMC inside the holding window",
    "left_on_table": "Winner whose best move was 1.5R or more above what it banked",
    "clean_win": "Winner with none of the above",
    "clean_loss": "Loser with none of the above",
}

USER_DEVIATION_R = 0.25                 # your result vs the rules' result: smaller gaps are noise

# Journal segment (+ ORB setup) -> backtest segment used for the expectation.
BACKTEST_SEGMENT = {"cash_swing": "cash_swing", "cup_handle": "cup_handle", "wolfe": "wolfe",
                    "cash_reversal": "cash_reversal", "vcp": "vcp", "high52": "high52",
                    "winner_dip": "winner_dip", "lowvol_mom": "lowvol_mom", "sector_leaders": "sector_leaders",
                    "triangle": "triangles",
                    "stock_futures": "stock_futures_proxy", "index_futures": "index_futures_proxy"}
# 28 Dec 2026: setups that share a journal segment but have a backtest of their own. They were measured against the
# pullback / breakout backtest (all 7 live trades of 21-27 Dec were sweeps). MCX setups have no stored backtest.
SETUP_BACKTEST = {("stock_futures", "sweep_range"): "sweep_proxy", ("stock_futures", "sweep_trend"): "sweep_proxy",
                  ("stock_futures", "orb"): "orb_proxy", ("stock_futures", "nr7"): "nr7_proxy",
                  ("stock_futures", "rsi14_fade"): "rsi_fade_proxy", ("stock_futures", "rsi2_fade"): "rsi_fade_proxy",
                  ("stock_futures", "desc_triangle"): "triangles", ("triangle", "asc_triangle"): "triangles",
                  ("index_futures", "fhm"): "fhm_proxy"}


# --- weeks -------------------------------------------------------------------------------

def week_bounds(d: date) -> tuple[date, date]:
    """Monday and Sunday of the week containing ``d``."""
    start = d - timedelta(days=d.weekday())
    return start, start + timedelta(days=6)


def postmortem_due(now: datetime, last_done: date | None) -> date | None:
    """Week start to review at ``now`` (naive IST): Saturday from 08:00 or any time
    on Sunday, once per week. Pure, for the scheduler."""
    wd = now.weekday()
    if wd < 5 or (wd == 5 and now.time() < RUN_AT):
        return None
    start, _ = week_bounds(now.date())
    return None if last_done == start else start


# --- storage -----------------------------------------------------------------------------

def ensure_table() -> None:
    with get_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS weekly_postmortems (
                week_start TEXT PRIMARY KEY,
                week_end TEXT NOT NULL,
                created_at TEXT DEFAULT (datetime('now', 'localtime')),
                summary TEXT,
                trades TEXT,
                ai_status TEXT,
                ai_model TEXT,
                ai_review TEXT
            )""")


def exists(week_start: date) -> bool:
    """A full-week report is stored: one built from Saturday 08:00 on. A "this week so far" run
    made earlier in the week (asked 24 Nov 2026) doesn't count, so Saturday's run still happens
    and replaces it."""
    ensure_table()
    full_from = datetime.combine(week_start + timedelta(days=5), RUN_AT).isoformat(sep=" ")
    with get_db() as conn:
        return conn.execute("SELECT 1 FROM weekly_postmortems WHERE week_start = ? AND created_at >= ?",
                            (week_start.isoformat(), full_from)).fetchone() is not None


def list_postmortems(limit: int = 52) -> list[dict]:
    ensure_table()
    with get_db() as conn:
        rows = conn.execute("SELECT week_start, week_end, created_at, summary, ai_status FROM weekly_postmortems "
                            "ORDER BY week_start DESC LIMIT ?", (limit,)).fetchall()
    out = []
    for r in rows:
        summary = json.loads(r["summary"] or "{}")
        out.append({"week_start": r["week_start"], "week_end": r["week_end"], "created_at": r["created_at"],
                    "ai_status": r["ai_status"], "headline": (summary.get("books") or {}).get("paper")})
    return out


def get_postmortem(week_start: str) -> dict | None:
    ensure_table()
    with get_db() as conn:
        r = conn.execute("SELECT * FROM weekly_postmortems WHERE week_start = ?", (week_start,)).fetchone()
    if not r:
        return None
    item = dict(r)
    for f in ("summary", "trades"):
        item[f] = json.loads(item[f]) if item.get(f) else None
    return item


def _save(start: date, end: date, summary: dict, trades: list[dict], ai: dict) -> None:
    ensure_table()
    with get_db() as conn:
        conn.execute("""INSERT OR REPLACE INTO weekly_postmortems
                        (week_start, week_end, created_at, summary, trades, ai_status, ai_model, ai_review)
                        VALUES (?, ?, datetime('now', 'localtime'), ?, ?, ?, ?, ?)""",
                     (start.isoformat(), end.isoformat(), json.dumps(summary), json.dumps(trades),
                      ai.get("status"), ai.get("model"), ai.get("review")))


# --- per-trade cause tags ----------------------------------------------------------------

def _sign(rec: dict) -> int:
    return 1 if rec["direction"] == "long" else -1


def _bars_after_exit(rec: dict, n: int = AFTER_EXIT_BARS) -> list[dict]:
    from backend.marketdata.candles import get_candles
    exit_ts = rec.get("exit_ts")
    if not exit_ts:
        return []
    interval = "day" if rec["segment"] in CASH_SEGMENTS else (rec.get("extra") or {}).get("bar_interval", "60minute")
    try:
        since = datetime.fromisoformat(exit_ts[:19])
    except ValueError:
        return []
    return [b for b in get_candles(rec["instrument_token"], interval, since=since) if b["ts"] > exit_ts][:n]


def _trend_against(rec: dict) -> bool:
    extra, s = rec.get("extra") or {}, _sign(rec)
    values = [extra.get("htf_trend"), *((extra.get("context") or {}).values())]
    return any(isinstance(v, (int, float)) and v * s < 0 for v in values)


def _event_in_hold(rec: dict) -> list[str]:
    from backend.signals import events
    try:
        first = date.fromisoformat((rec.get("fill_ts") or rec["entry_date"])[:10])
        last = date.fromisoformat((rec.get("exit_ts") or rec["time_stop_date"])[:10])
        found = events.market_events_between(first, last, kinds=("RBI", "BUDGET", "FOMC"))["events"]
    except Exception:
        return []
    return [f"{e['event']} {e['date']}" for e in found]


def tag_trade(rec: dict, bars_after: list[dict] | None = None, event_names: list[str] | None = None) -> list[str]:
    """Cause tags for one closed record. ``bars_after``/``event_names`` are looked up
    when not given (tests pass them in)."""
    pnl, mfe = rec.get("pnl_r") or 0.0, rec.get("mfe_r") or 0.0
    tags = []
    if pnl < 0 and mfe < 0.5:
        # 5 Dec 2026: a time/session exit at -0.1R is not a bad entry; only a stop-out is
        tags.append("bad_entry" if rec.get("exit_reason") in STOP_EXITS else "no_follow_through")
    if mfe >= 1.0 and pnl <= 0:
        tags.append("gave_back_profit")
    if rec.get("exit_reason") == "gap_stop":
        tags.append("gap_loss")
    if rec.get("exit_reason") in STOP_EXITS:
        bars = _bars_after_exit(rec) if bars_after is None else bars_after
        s, target = _sign(rec), rec["target"]
        if any((b["high"] >= target) if s > 0 else (b["low"] <= target) for b in bars):
            tags.append("stop_too_tight")
    if _trend_against(rec):
        tags.append("against_trend")
    if (event_names if event_names is not None else _event_in_hold(rec)):
        tags.append("event_hit")
    if pnl > 0 and mfe - pnl >= 1.5:
        tags.append("left_on_table")
    if not tags:
        tags.append("clean_win" if pnl > 0 else "clean_loss")
    return tags


# --- weekly summary ----------------------------------------------------------------------

def _closed_between(first: date, last: date, retired: bool = False) -> list[dict]:
    """Closed records of the period. 14 Dec 2026: records closed because their book was retired
    (``exit_reason = 'retired'``, closed at the tracker's last price) are not outcomes of the rules,
    so they are left out of every stat; ``retired=True`` returns only those."""
    rows = list_records("track_status = 'closed' AND substr(exit_ts, 1, 10) BETWEEN ? AND ?",
                        (first.isoformat(), last.isoformat()), limit=100_000)
    rows = [r for r in rows if (r.get("exit_reason") == RETIRED_EXIT) == retired]
    return dedupe_same_trade(rows)   # 3 Dec 2026: two setups on one bar with the same levels = one trade


RETIRED_EXIT = "retired"


def _rupees_per_r(rows: list[dict]) -> dict:
    """₹ per R on losing and on winning trades (14 Dec 2026). They differ when the books size
    differently: an MCX lot may risk up to 3.5% of capital, so its 1R is worth 2–3.5× a normal 1R,
    and a book slightly negative in R can be the largest loss in rupees."""
    out = {}
    for name, keep in (("loss", lambda r: r < 0), ("win", lambda r: r > 0)):
        rs = [r for r in rows if r.get("pnl_r") is not None and r.get("pnl_rupees") is not None and keep(r["pnl_r"])]
        total_r = sum(abs(r["pnl_r"]) for r in rs)
        out[f"rupees_per_r_{name}"] = round(sum(abs(r["pnl_rupees"]) for r in rs) / total_r) if total_r > 0.05 else None
    return out


def _is_shadow_strategy(rec: dict) -> bool:
    """Setups in ``global.shadow_strategies`` (ORB, NIFTY options, reversal, VCP …): tracked,
    never reviewed or alerted, so never part of the paper book (30 Nov 2026)."""
    return get_config().global_.is_shadow(rec["segment"], rec.get("setup"), on=rec.get("signal_date"))


def _book(rec: dict) -> str:
    if _is_shadow_strategy(rec):
        return "shadow_strategy"
    if rec.get("decision") == "near_miss":   # 7 Dec 2026: relaxed context checks, its own book
        return "near_miss"
    if rec["decision"] not in PAPER_DECISIONS:
        return "shadow"
    # 2 Jan 2027: shortlisted but never sent (3-a-day limit, AI budget, portfolio limit) had counted as live
    return "paper" if was_alerted(rec) else "not_alerted"


def _stats(rows: list[dict]) -> dict:
    """``learning.stats`` plus independence: ``days`` = separate signal days, ``evidence`` = at least
    MIN_SAMPLE trades on at least MIN_DAYS days. Sharpe/Sortino/Calmar are left out (None,
    ``ratios_hidden``) until a group is evidence: from a week or a few clustered days they are noise
    (a Sortino of 38,493 on 5 Dec 2026)."""
    rows = [r for r in rows if r.get("pnl_r") is not None]
    out = stats(rows)
    out.update(_rupees_per_r(rows))
    days = len({(r.get("signal_date") or r.get("signal_ts") or "")[:10] for r in rows})
    out["days"] = days
    out["evidence"] = bool(out["n"] >= MIN_SAMPLE and days >= MIN_DAYS)
    if out["n"] and not out["evidence"]:
        for k in RATIO_KEYS:
            if k in out:
                out[k] = None
        out["ratios_hidden"] = True
    return out


def _grouped(rows: list[dict], key: Callable[[dict], str]) -> dict:
    groups = defaultdict(list)
    for r in rows:
        groups[key(r)].append(r)
    return {k: _stats(v) for k, v in sorted(groups.items())}


def _regime(rec: dict) -> str:
    """The record's regime; NSE records without one (ORB and NIFTY options before 5 Dec 2026)
    get NIFTY's daily regime of their signal day, known at the open."""
    if rec.get("regime"):
        return rec["regime"]
    if rec.get("segment") in NSE_SEGMENTS and rec.get("signal_date"):
        from backend.signals.market_context import nifty_regime_on
        label = nifty_regime_on(rec["signal_date"])
        if label:
            return label
    return "n/a"


# Where a live (non-shadow-strategy) candidate ended up. Comparing these answers "does the AI
# panel add value?": AI-approved vs AI-rejected vs never sent (limit, budget, lower score).
STAGES = {
    "ai_approved": "AI approved",
    "rules_approved": "Approved by rules, no AI review (sweeps since 23 Dec 2026)",
    "rules_not_sent": "Rules-only setup, over a limit: no alert, no AI review",
    "ai_rejected": "AI rejected",
    "not_sent": "Shortlisted, not sent to the AI (limit, budget or a higher score in the same scan)",
    "ai_error": "Shortlisted, AI review failed",
    "shortlisted": "Shortlisted, no AI decision",
    "not_selected": "Passed the rules, not shortlisted (open trade, duplicate, shortlist size)",
    "below_score": "Passed the rules, score below the minimum",
    "soft_rejected": "Failed only a soft check",
    "near_miss": "Near miss: failed only the higher-timeframe / confirmation / regime-permission checks",
}


def _rules_only(rec: dict) -> bool:
    """Decided by a rules-only setup (``panel._approve_by_rules``): no AI ever saw it."""
    return rec.get("panel_decision") == "rules" or any(
        s.get("stage") == "ai_panel" and s.get("decision") == "not_applicable" for s in rec.get("stages") or [])


def _stage(rec: dict) -> str:
    d = rec.get("decision")
    if d in PAPER_DECISIONS and _rules_only(rec):
        return "rules_approved" if d == "approved" else "rules_not_sent"
    if d == "approved":
        return "ai_approved"
    if d == "rejected_panel":
        return "ai_rejected"
    if d == "shortlisted":
        pd = (rec.get("panel_decision") or "").lower()
        return "not_sent" if pd == "not_sent" else "ai_error" if pd == "error" else "shortlisted"
    return d if d in STAGES else "soft_rejected"


def _setup_key(r: dict) -> str:
    return f"{r['setup']} {r['direction']}"


def _commodity(r: dict) -> str:
    """The MCX underlying of a record (GOLDM, SILVERM …), also when the symbol is a contract name."""
    m = re.match(r"[A-Z]+", str(r.get("symbol") or "").upper())
    return m.group(0) if m else "?"


def mcx_by_commodity_setup(rows: list[dict]) -> dict:
    """MCX closed records by commodity × setup × direction (asked 14 Dec 2026: MCX lost ₹1.32L over 8 weeks
    and the review could not say which commodity and setup did it). ``paper`` = the live, alerted
    book, ``all`` = every tracked MCX record (shadow and near misses included)."""
    mcx = [r for r in rows if r.get("segment") == "mcx"]
    key = lambda r: f"{_commodity(r)} · {r['setup']} {r['direction']}"
    return {"paper": _grouped([r for r in mcx if _book(r) == "paper"], key), "all": _grouped(mcx, key)}


def _own_backtest(rec: dict) -> tuple[str, str] | None:
    return (rec["segment"], rec["setup"]) if (rec["segment"], rec.get("setup")) in SETUP_BACKTEST else None


def _comparison(rec: dict) -> str:
    """The live-vs-backtest line a record belongs to: its segment, or segment and setup when the setup has its own backtest."""
    own = _own_backtest(rec)
    return " · ".join(own) if own else rec["segment"]


def _backtest_expectation(rows: list[dict]) -> dict:
    """Latest finished backtest behind each comparison line of these records (same rule version first, then the live
    rule set), after costs (28 Dec 2026; ``basis`` says so, and says before_costs when the segment has no cost model).
    Setups with their own backtest get a line only when they are in the live paper book."""
    from backend.backtest import costs
    from backend.backtest.engine import block
    from backend.research.config import cost_bps
    wanted = {r["segment"]: (BACKTEST_SEGMENT.get(r["segment"]), None, None) for r in rows if not _own_backtest(r)}
    for r in rows:
        own = _own_backtest(r)
        if own and _book(r) == "paper":
            wanted[_comparison(r)] = (SETUP_BACKTEST[own], *own)
    live_version = get_config().rule_version
    out = {}
    try:
        with get_db() as conn:
            for seg, (bt, segment, setup) in sorted(wanted.items()):
                if not bt:
                    continue
                rows = conn.execute("SELECT id, rule_set, rule_version, start_date, end_date, summary, trades "
                                    "FROM rule_backtests WHERE segment = ? AND status = 'done' "
                                    "ORDER BY (rule_version = ?) DESC, (rule_set = 'current') DESC, id DESC LIMIT 1", (bt, live_version)).fetchall()
                if not rows:
                    continue
                r = rows[0]
                trades, summary = json.loads(r["trades"] or "[]"), json.loads(r["summary"] or "{}")
                if setup:      # a run can hold more than one setup (both RSI fades, both triangle sides)
                    trades = [t for t in trades if t.get("setup") == setup and not t.get("stacked_all")]
                    closed = [t for t in trades if t.get("status") == "closed" and not t.get("shadow_setup")]
                    summary = {"groups": {"shortlisted": block([t for t in closed if t.get("shortlisted")]),
                                          "all_trackable": block(closed)}}
                got = costs.result(bt, trades, summary)
                if got["basis"] == costs.AFTER and segment in ("stock_futures", "index_futures"):
                    got["bps_per_side"] = cost_bps(segment)            # what the live futures trades cost
                out[seg] = {"run_id": r["id"], "backtest_segment": bt, "rule_set": r["rule_set"], "rule_version": r["rule_version"],
                            "same_rules_as_live": r["rule_version"] == live_version,
                            "period": f"{r['start_date']} to {r['end_date']}",
                            **got}
    except Exception as exc:   # no backtest table yet
        log.debug("backtest expectation unavailable: %s", exc)
    return out


def live_vs_backtest(rows: list[dict], expectation: dict) -> dict:
    """Per comparison line (``_comparison``): is the live paper book (alerted trades of live setups) inside the range the
    latest backtest of the same segment predicts for a sample this size? With few live trades this
    is the question that can be answered ("is this rule good?" needs hundreds). Range = backtest
    value ± 2 standard errors for ``n`` live trades: win rate from the binomial spread, average R
    from the backtest's spread of R (``sd_r``; older backtests without it get no R range).
    When the backtest is after costs, the same cost is taken off the live trades (28 Dec 2026)."""
    from backend.backtest.costs import AFTER, net_r
    out = {}
    for seg, bt in sorted(expectation.items()):
        exp = bt.get("shortlisted") or {}
        mine = [r for r in rows if _comparison(r) == seg and _book(r) == "paper"]
        if bt.get("basis") == AFTER:
            bps = bt.get("bps_per_side")
            mine = [{**r, "pnl_r": net_r(r["pnl_r"], r.get("fill_price") or r.get("entry"), r.get("stop"), bps)}
                    for r in mine if r.get("pnl_r") is not None]
        live = _stats(mine)
        item = {"backtest_run": bt.get("run_id"), "same_rules_as_live": bt.get("same_rules_as_live"),
                "basis": bt.get("basis"), "backtest_before_costs": bt.get("before_costs"),
                "backtest": {k: exp.get(k) for k in ("n", "win_rate", "avg_r", "sd_r")},
                "live": {k: live.get(k) for k in ("n", "days", "win_rate", "avg_r")}}
        n = live["n"]
        if not exp.get("n"):
            item["verdict"] = "no_backtest"
        elif n < LIVE_VS_BACKTEST_MIN:
            item["verdict"] = "too_few"
        else:
            p = exp["win_rate"] / 100
            half = 200 * (p * (1 - p) / n) ** 0.5
            item["win_rate_range"] = [round(max(0.0, exp["win_rate"] - half), 1), round(min(100.0, exp["win_rate"] + half), 1)]
            checks = [(live["win_rate"], item["win_rate_range"])]
            if exp.get("sd_r"):
                half_r = 2 * exp["sd_r"] / n ** 0.5
                item["avg_r_range"] = [round(exp["avg_r"] - half_r, 3), round(exp["avg_r"] + half_r, 3)]
                checks.append((live["avg_r"], item["avg_r_range"]))
            if any(v < lo for v, (lo, _) in checks):
                item["verdict"] = "below"
            elif any(v > hi for v, (_, hi) in checks):
                item["verdict"] = "above"
            else:
                item["verdict"] = "inside"
        out[seg] = item
    return out


def _adherence(start: date, end: date) -> dict:
    """Trade limits, open positions and the daily loss stop, counted like ``panel.limit_block``:
    only AI-approved trades of live (non-shadow) setups. Shortlisted trades that were never
    approved and shadow strategies can't break a limit, so they aren't counted (30 Nov 2026)."""
    g = get_config().global_
    rows = list_records("decision = 'approved' AND signal_date BETWEEN ? AND ?",
                        (start.isoformat(), end.isoformat()), limit=100_000)
    approved = [r for r in rows if not g.is_shadow(r["segment"], r.get("setup"), on=r.get("signal_date"))]
    per_day = Counter(r["signal_date"] for r in approved)
    issues = []
    for day, n in sorted(per_day.items()):
        if n > g.limits.max_new_trades_day:
            issues.append(f"{day}: {n} approved trades (limit {g.limits.max_new_trades_day} a day)")
    if len(approved) > g.limits.max_new_trades_week:
        issues.append(f"{len(approved)} approved trades this week (limit {g.limits.max_new_trades_week})")
    # Most positions open at once (filled approved trades, by fill/exit time).
    points = []
    for r in approved:
        if r.get("fill_ts"):
            points.append((r["fill_ts"], 1))
            points.append((r.get("exit_ts") or "9999", -1))
    peak = cur = 0
    for _, step in sorted(points, key=lambda p: (p[0], p[1])):
        cur += step
        peak = max(peak, cur)
    if peak > g.risk.max_open_positions:
        issues.append(f"{peak} approved positions open at once (limit {g.risk.max_open_positions})")
    daily_loss_limit = g.capital * g.drawdown.daily_loss_pct / 100
    loss_by_day = defaultdict(float)
    for r in approved:
        if r.get("track_status") == "closed" and r.get("pnl_rupees") is not None:
            loss_by_day[(r.get("exit_ts") or "")[:10]] += r["pnl_rupees"]
    for day, pnl in sorted(loss_by_day.items()):
        if pnl <= -daily_loss_limit:
            issues.append(f"{day}: realised ₹{pnl:,.0f} (daily stop ₹{-daily_loss_limit:,.0f})")
    return {"approved_per_day": dict(sorted(per_day.items())), "approved_week": len(approved),
            "max_open_at_once": peak, "issues": issues}


def user_result(rec: dict) -> dict:
    """Your execution vs the plan, in R of the planned risk (entry to stop).
    ``entry_diff_r``: your fill vs the planned entry (+ = worse for you).
    ``user_r``: your fill to your exit. ``deviation_r``: your R minus the rules' R."""
    if rec.get("user_action") != "taken" or not rec.get("user_fill_price"):
        return {}
    risk = abs(rec["entry"] - rec["stop"])
    if not risk:
        return {}
    s = _sign(rec)
    out = {"entry_diff_r": round(s * (rec["user_fill_price"] - rec["entry"]) / risk, 2)}
    if rec.get("user_exit_price"):
        out["user_r"] = round(s * (rec["user_exit_price"] - rec["user_fill_price"]) / risk, 2)
        if rec.get("pnl_r") is not None:
            dev = round(out["user_r"] - rec["pnl_r"], 2)
            out["deviation_r"] = dev
            out["user_tag"] = ("your_exit_better" if dev >= USER_DEVIATION_R
                               else "your_exit_worse" if dev <= -USER_DEVIATION_R else "same_as_rules")
    return out


def _execution_summary(closed: list[dict]) -> dict:
    """How your real trades compared with the rules' version of the same trades."""
    rows = [(r, user_result(r)) for r in closed]
    filled = [u for _, u in rows if "entry_diff_r" in u]
    exited = [(r, u) for r, u in rows if "user_r" in u and "deviation_r" in u]
    avg = lambda xs: round(sum(xs) / len(xs), 3) if xs else None   # noqa: E731
    return {
        "taken_with_fill": len(filled),
        "taken_with_exit": len(exited),
        "avg_entry_diff_r": avg([u["entry_diff_r"] for u in filled]),
        "your_avg_r": avg([u["user_r"] for _, u in exited]),
        "rules_avg_r_same_trades": avg([r["pnl_r"] for r, _ in exited]),
        "total_deviation_r": round(sum(u["deviation_r"] for _, u in exited), 2) if exited else None,
        "exit_better": sum(1 for _, u in exited if u["user_tag"] == "your_exit_better"),
        "exit_worse": sum(1 for _, u in exited if u["user_tag"] == "your_exit_worse"),
        "same_as_rules": sum(1 for _, u in exited if u["user_tag"] == "same_as_rules"),
        "skip_notes": [{"symbol": r["symbol"], "note": r.get("user_note")} for r in closed
                       if r.get("user_action") == "skipped" and r.get("user_note")][:20],
    }


def _trade_row(r: dict, tags: list[str]) -> dict:
    keep = ("id", "segment", "symbol", "setup", "direction", "regime", "score", "decision", "signal_ts",
            "fill_ts", "exit_ts", "exit_reason", "entry", "stop", "target", "pnl_r", "mfe_r", "mae_r",
            "pnl_rupees", "user_action", "user_fill_price", "user_exit_price", "user_note")
    return {**{k: r.get(k) for k in keep}, "regime": _regime(r), "stage": _stage(r), "book": _book(r), "tags": tags,
            "reject_reason": r.get("reject_reason"), **user_result(r)}


def _rolling(start: date, end: date) -> tuple[dict, list[dict]]:
    """The last ROLLING_WEEKS weeks up to ``end``: what the verdicts rest on (5 Dec 2026)."""
    first = end - timedelta(days=7 * ROLLING_WEEKS - 1)
    rows = _closed_between(first, end)
    live = [r for r in rows if not _is_shadow_strategy(r)]
    shadow_strats = [r for r in rows if _book(r) == "shadow_strategy"]
    by_stage = _grouped(live, _stage)
    approved, others = by_stage.get("ai_approved") or {"n": 0}, \
        _stats([r for r in live if _stage(r) in ("ai_rejected", "not_sent")])
    return {
        "weeks": ROLLING_WEEKS, "from": first.isoformat(), "to": end.isoformat(), "closed": len(rows),
        "books": {"paper": _stats([r for r in rows if _book(r) == "paper"]),
                  "not_alerted": _stats([r for r in rows if _book(r) == "not_alerted"]),
                  "shadow": _stats([r for r in rows if _book(r) == "shadow"]),
                  "shadow_strategies": _stats(shadow_strats),
                  "near_miss": _stats([r for r in rows if _book(r) == "near_miss"]),
                  "taken": _stats([r for r in rows if r.get("user_action") == "taken"]), "all": _stats(rows)},
        "near_miss_by_reason": _grouped([r for r in rows if _book(r) == "near_miss"], _near_reason),
        "by_setup_all": _grouped(rows, _setup_key),
        "by_segment": _grouped(rows, lambda r: r["segment"]),
        "by_regime": _grouped(rows, _regime),
        "mcx_by_commodity_setup": mcx_by_commodity_setup(rows),
        "by_stage": by_stage,
        "ai_value": {"approved": approved, "rejected_or_not_sent": others,
                     "evidence": bool(approved.get("evidence") and others.get("evidence"))},
    }, rows


def build_summary(start: date, end: date, tagger: Callable[[dict], list[str]] = tag_trade) -> tuple[dict, list[dict]]:
    closed = _closed_between(start, end)
    trades = [_trade_row(r, tagger(r)) for r in closed]
    rolling, rolling_rows = _rolling(start, end)
    paper = [r for r in closed if _book(r) == "paper"]
    shadow = [r for r in closed if _book(r) == "shadow"]
    shadow_strats = [r for r in closed if _book(r) == "shadow_strategy"]
    near = [r for r in closed if _book(r) == "near_miss"]
    taken = [r for r in closed if r.get("user_action") == "taken"]
    prev = _closed_between(start - timedelta(days=28), start - timedelta(days=1))
    retired_closes = _closed_between(start, end, retired=True)
    prev_paper = [r for r in prev if _book(r) == "paper"]
    open_now = [r for r in list_records("track_status = 'open' AND decision IN ('shortlisted', 'approved')", (), limit=1000)
                if _book(r) == "paper"]
    tag_counts = Counter(t for row in trades for t in row["tags"])
    paper_tags = Counter(t for row in trades if row["book"] == "paper" for t in row["tags"])
    expectation = _backtest_expectation(rolling_rows)

    summary = {
        "week_start": start.isoformat(), "week_end": end.isoformat(),
        "rule_version": get_config().rule_version, "min_sample": MIN_SAMPLE,
        "closed": len(closed),
        "min_days": MIN_DAYS,
        # 14 Dec 2026: closed because the book was retired, at its last price; not in any stat
        "retired_closes": {"n": len(retired_closes),
                           "pnl_r": round(sum(r.get("pnl_r") or 0 for r in retired_closes), 2),
                           "pnl_rupees": round(sum(r.get("pnl_rupees") or 0 for r in retired_closes)),
                           "by_setup": dict(Counter(_setup_key(r) for r in retired_closes))},
        "books": {"paper": _stats(paper), "not_alerted": _stats([r for r in closed if _book(r) == "not_alerted"]), "shadow": _stats(shadow), "shadow_strategies": _stats(shadow_strats),
                  "taken": _stats(taken), "near_miss": _stats(near), "all": _stats(closed)},
        # 15 Dec 2026: option spreads and the momentum book live in their own tables
        "other_books": other_books.summary(
            (start, end), (end - timedelta(days=7 * ROLLING_WEEKS - 1), end), paper,
            [r for r in rolling_rows if _book(r) == "paper"], _stats),
        "near_miss_by_reason": _grouped(near, _near_reason),
        "near_miss_by_setup": _grouped(near, _setup_key),
        "shadow_strategies_by_setup": _grouped(shadow_strats, _setup_key),
        "previous_4_weeks": {"paper": _stats(prev_paper), "all": _stats(prev),
                             "paper_by_setup": _grouped(prev_paper, _setup_key)},
        "by_setup": _grouped(paper or closed, _setup_key),
        "by_setup_basis": "paper" if paper else "all",     # 5 Dec 2026: the page labelled shadow trades "shortlisted"
        "by_setup_all": _grouped(closed, _setup_key),
        "by_regime": _grouped(closed, _regime),
        "by_stage": _grouped([r for r in closed if not _is_shadow_strategy(r)], _stage),
        "stage_labels": STAGES,
        "by_segment": _grouped(closed, lambda r: r["segment"]),
        "by_exit": _grouped(closed, lambda r: r.get("exit_reason") or "?"),
        "mcx_by_commodity_setup": mcx_by_commodity_setup(closed),
        "tags": {k: tag_counts.get(k, 0) for k in TAGS},
        "paper_tags": {k: paper_tags.get(k, 0) for k in TAGS},
        "tag_labels": TAGS,
        "user_marked": {"taken": len(taken), "skipped": sum(1 for r in closed if r.get("user_action") == "skipped"),
                        "unmarked_paper": sum(1 for r in paper if not r.get("user_action"))},
        "your_execution": _execution_summary(closed),
        "open_at_week_end": [{"symbol": r["symbol"], "segment": r["segment"], "setup": r["setup"],
                              "direction": r["direction"], "mfe_r": r.get("mfe_r"), "mae_r": r.get("mae_r")}
                             for r in open_now],
        "backtest_expectation": expectation,
        "live_vs_backtest": live_vs_backtest(rolling_rows, expectation),
        "rolling": rolling,
        "adherence": _adherence(start, end),
        "ideas": _ideas_summary(start, end),
        "your_trades_vs_system": _your_trades(start, end),
        # 29 Dec 2026: why trades won and lost, earlier weeks added until a setup has 30 trades
        "reasons": reasons.safe(lambda: reasons.live(start, end, tagger, _regime)),
    }
    return summary, trades


def _near_reason(r: dict) -> str:
    """The live check a near miss failed, numbers stripped so the same check groups together."""
    import re
    why = (r.get("extra") or {}).get("near_miss") or r.get("reject_reason") or "?"
    return re.sub(r"\d+(\.\d+)?", "#", str(why).replace("near miss: ", ""))[:80]


def _your_trades(start: date, end: date) -> dict:
    """Your own futures trades this week and what the scans saw before each (journal/missed.py)."""
    try:
        from backend.journal.missed import your_trades_vs_system
        return your_trades_vs_system(start, end)
    except Exception as exc:   # the post-mortem never fails because of this comparison
        return {"error": f"{type(exc).__name__}: {exc}"[:200]}


def _ideas_summary(start: date, end: date) -> dict:
    """Ideas you logged from other sources: closed this week and the record by source."""
    try:
        from backend.ideas import week_summary
        return week_summary(start, end)
    except Exception as exc:   # the post-mortem never fails because of the ideas tracker
        return {"error": f"{type(exc).__name__}: {exc}"[:200]}


# --- AI review ---------------------------------------------------------------------------

EXIT_KEYS = ("enabled", "time_stop", "hold_trading_days", "max_hold_trading_days")
SPREAD_EXIT_KEYS = ("take_profit_pct", "stop_multiple", "hold_entry_day")


def exit_by_book() -> dict:
    """The exit each book really uses (21 Dec 2026): ``global.exit_management`` is only the fallback
    (``fixed``), and every live book overrides it, so the reviews read it as "every trade has a fixed
    exit" when they saw the global block alone."""
    from backend.decision.config import exit_rule_for
    cfg = get_config()
    out = {}
    for name, inst in sorted(cfg.instruments.items()):
        try:
            rule = exit_rule_for(name)
        except Exception:               # an odd block never stops the review
            continue
        extra = {**(getattr(inst, "model_extra", None) or {})}
        exit_ = {k: v for k, v in rule.items() if v not in (None, 0, 0.0) or k == "mode"}
        if exit_.get("mode") == "fixed":           # breakeven / trail settings are unused there
            exit_ = {"mode": "fixed"}
        row = {"exit": exit_, "own_exit": bool(getattr(inst, "exit_management", None))}
        if name == "option_spreads":                # spreads exit on their own credit rules
            row["exit"] = {"mode": "spread rules", **{k: extra[k] for k in SPREAD_EXIT_KEYS if k in extra}}
        for key in EXIT_KEYS:
            val = getattr(inst, key, extra.get(key))
            if val is not None:
                row[key] = val
        sweep = extra.get("liquidity_sweep") or {}
        if sweep.get("enabled"):                    # 28 Dec 2026: sweeps differ from the rest of the book
            row["liquidity_sweep"] = {k: sweep[k] for k in ("early_exit", "min_stop_pct") if k in sweep}
        out[name] = row
    return out


def _config_excerpt() -> dict:
    data = get_config().model_dump(by_alias=True)
    g = data.get("global") or data.get("global_") or {}
    return {"exit_by_book": exit_by_book(),     # first, so the size cap never cuts it
            "exit_note": "global.exit_management is only the fallback for a book without its own exit; "
                         "judge each book by exit_by_book",
            "global": {k: g.get(k) for k in ("scoring", "selection", "exit_management", "permissions", "limits")},
            "strategies": data.get("strategies")}


def _memory_for(summary: dict, kind: str) -> dict:
    """What earlier reviews said and what has changed since (``backend/review_memory``); empty on error."""
    try:
        week = summary.get("week_start") or (summary.get("week") or [None])[0]
        return review_memory.memory(kind, date.fromisoformat(week) if week else date.today())
    except Exception as exc:
        log.warning("review memory unavailable: %s", exc)
        return {"error": f"{type(exc).__name__}"}


def _prompt(summary: dict, trades: list[dict]) -> str:
    closed = sorted((t for t in trades if t.get("pnl_r") is not None), key=lambda t: t["pnl_r"])
    paper = [t for t in closed if t["book"] == "paper"] or closed
    sample = {"worst": paper[:5], "best": paper[-5:][::-1]}
    why = summary.get("reasons")
    summary = {k: v for k, v in summary.items() if k != "reasons"}       # has its own block in the prompt
    summary = {**summary, "other_books": {k: v for k, v in (summary.get("other_books") or {}).items()
                                          if k not in ("trades", "labels")}}
    # the parts that matter most come first; what doesn't fit is named in "left_out" (2 Jan 2027)
    first = ("week_start", "week_end", "closed", "books", "your_trades_vs_system", "your_execution", "by_stage", "live_vs_backtest", "adherence",
             "by_setup", "other_books", "rolling")
    drop = ("tag_labels", "stage_labels")
    ordered = {**{k: summary[k] for k in first if k in summary},
               **{k: v for k, v in summary.items() if k not in first and k not in drop}}
    return (
        "You are reviewing one week of an Indian F&O/cash swing paper-trading journal for its owner, who executes "
        "trades manually. Results are in R (1R = the planned risk). 'paper' = live trades: the owner was alerted to them; "
        "'not_alerted' = shortlisted but never sent (daily limit, AI budget, portfolio limit), so NOT live; "
        "'shadow' = candidates it tracked but did not pick; 'shadow_strategies' = setups still on trial "
        "(never AI-reviewed or alerted, outside every limit; judge them only as candidates to promote); "
        "'adherence' counts approved trades only (by the AI or by rules), the same as the live limits; 'taken' = trades the owner marked as actually taken. "
        "'your_execution' compares the owner's own fills and exits with the rules' version of the same trades "
        "(deviation_r > 0 = the owner did better than the rules); skip_notes are the owner's reasons for skipping. "
        f"'rolling' = the last {ROLLING_WEEKS} weeks: base every verdict on it, and use the week only to say what "
        "happened. 'days' = separate signal days; trades on one day move together, so a group is evidence only "
        f"when 'evidence' is true (at least {MIN_SAMPLE} trades on at least {MIN_DAYS} days); otherwise say 'too few "
        "trades or days'. Sharpe/Sortino/Calmar are null until a group is evidence: don't mention them then. "
        "'other_books' = the live books kept outside the journal, so not in 'books': option_spreads, momentum and "
        "the live trend books and strategies from trading books (the owner was told), *_tracked and *_trial "
        "(never alerted), and live_total = paper + all the live ones ('week' and 'rolling'). Always say how option spreads and the other live strategies with trades did, and give live_total "
        "in rupees, not R (1R is a different amount in each book; spreads and momentum are before costs). trend_ewma "
        "holds trades for weeks and wins under half of them, so a losing week is normal. The evidence rule applies. "
        "'all' = every closed record of every journal book (paper + shadow + trials) mixed: never judge the rules on it. "
        "Records closed because their book was retired are left out of every number ('retired_closes' only counts "
        "them). 'rupees_per_r_loss' / 'rupees_per_r_win' = ₹ per R on losing / winning trades: when losses cost "
        "more per R than wins earn (MCX lots may risk up to 3.5% of capital), say so, since R then hides the ₹ result. "
        "'by_stage' / 'rolling.ai_value' compare AI-approved trades with ones the AI rejected or never saw "
        "(not_sent = limit, budget or lower score): that is how to judge whether the AI panel adds value. "
        "'rules_approved' / 'rules_not_sent' trades never went to the AI: never call them AI-approved or judge the AI on them. "
        "'live_vs_backtest' says per segment, and per setup where a setup has its own backtest (e.g. 'stock_futures · sweep_range'), whether the live paper book is inside the range the latest backtest "
        "predicts for that many trades (inside / below / above / too_few). "
        f"{review_memory.COSTS_NOTE}"
        "In 'live_vs_backtest' both sides are after the same costs when 'basis' is after_costs; the R of every other "
        "live group ('books', 'rolling', 'by_setup' …) is before charges while its rupees are after them. "
        "'ideas' are trade ideas the owner logged from other sources (posts, chats) with their record by source "
        "and pattern; say which sources or patterns are working only for groups with enough trades. "
        "'near_miss' (book, by_reason, by_setup) = setups that failed only the higher-timeframe, confirmation-"
        "timeframe or regime-permission check and passed a relaxed re-check; the best were sent to the owner "
        "as watch ideas. Compare near_miss with the paper book: if near misses failing one check do as well "
        "as paper trades over enough trades and days, that check is costing trades — propose relaxing that "
        "check (name the YAML key). "
        "'mcx_by_commodity_setup' (this week and in 'rolling') splits MCX results by commodity × setup × "
        "direction ('paper' = live, alerted; 'all' = every tracked record): when MCX loses, name the "
        "commodity and setup responsible, using the rolling table and the evidence rule. "
        "'your_trades_vs_system' lists the owner's own futures trades and, for each, whether the system "
        "signalled it (journal decision), rejected it (reasons from the scans in the 4 hours before) or never "
        "scanned it. The owner finds trades the system misses: say which rejection reasons keep blocking "
        "trades the owner took profitably, and whether a rule change would have caught them without "
        "letting in the near misses that lost.\n\n"
        "Write a short review in markdown with exactly these headings:\n"
        "## Earlier suggestions\n## The week in numbers\n## Why trades won\n## Why trades lost\n## Possible bugs\n## Patterns\n"
        "## Missed trades\n## Proposed experiments\n\n"
        "Rules:\n"
        f"- Any group of the WEEK SUMMARY with fewer than {MIN_SAMPLE} trades or {MIN_DAYS} days: say so and do not draw a conclusion "
        "from it. A group in REASONS with 'enough' true has its trades combined from several weeks: do review it.\n"
        f"{reasons.RULES}"
        "- One week is never enough to change a rule. Prefer patterns that also show in the previous 4 weeks or "
        "the backtest.\n"
        "- At most 3 proposed experiments, the fix to test included. Each names the exact YAML key (a group's 'settings' in REASONS gives "
        "its path and values, else the config excerpt), the new value, "
        "and the backtest to run (segment + compare against the current rule set).\n"
        "- Never recommend skipping the stop, averaging down, or live order execution.\n"
        "- Plain words, numbers with units, under 900 words. Put the reasons before the numbers when space is short.\n\n"
        f"{review_memory.notes_block('live')}"
        f"{review_memory.INSTRUCTIONS}\n"
        f"{review_memory.block(_memory_for(summary, 'live'))}\n"
        f"{reasons.prompt_block(why)}"
        f"WEEK SUMMARY (JSON):\n{review_memory.fit(ordered, 90000)}\n\n"
        f"BEST AND WORST TRADES (JSON):\n{review_memory.fit(sample, 16000)}\n\n"
        "Exits: CONFIG EXCERPT.exit_by_book is the exit each book really uses (breakeven, trailing stop, "
        "time stop, spread take profit / stop). global.exit_management is only the fallback for a book "
        "without its own exit; never say a book has a fixed exit unless exit_by_book says so.\n"
        f"CONFIG EXCERPT (JSON):\n{review_memory.fit(_config_excerpt(), 30000)}\n"
    )


REVIEW_MAX_TOKENS = 8000           # 21 Dec 2026: the weekly reviews ended mid-sentence at the default limit
CUT_OFF_NOTE = "*(This review was cut off at the AI's output limit.)*"


def was_cut_off(reply) -> bool:
    """True when the model stopped at its output limit (Anthropic ``stop_reason: max_tokens``,
    OpenAI ``finish_reason: length``, Google ``MAX_TOKENS``)."""
    meta = getattr(reply, "response_metadata", None) or {}
    reason = str(meta.get("stop_reason") or meta.get("finish_reason") or "").lower()
    return reason in ("max_tokens", "length")


def _text_of(reply) -> str:
    content = reply.content if hasattr(reply, "content") else str(reply)
    if isinstance(content, list):   # some providers return content blocks
        content = "".join(part.get("text", "") if isinstance(part, dict) else str(part) for part in content)
    return content.strip()


def _default_llm_call(prompt: str, max_tokens: int = REVIEW_MAX_TOKENS) -> tuple[str, str]:
    """One review call. Cut off at the output limit → asked once more with twice the limit; still
    cut off → the text ends with ``CUT_OFF_NOTE`` so the page and the file say so."""
    from backend.settings_manager import get_llm_config
    from tradingagents.llm_clients import create_llm_client

    cfg = get_llm_config()
    model = cfg["deep_think_llm"]
    reply = None
    for limit in (max_tokens, max_tokens * 2):
        llm = create_llm_client(provider=cfg["llm_provider"], model=model, max_tokens=limit).get_llm()
        reply = llm.invoke(prompt)
        if not was_cut_off(reply):
            return _text_of(reply), model
        log.warning("weekly review cut off at %s output tokens", limit)
    return f"{_text_of(reply)}\n\n{CUT_OFF_NOTE}", model


def review_result(text: str, model: str) -> dict:
    """The stored AI result; ``cut_off`` when the text ends with ``CUT_OFF_NOTE``."""
    out = {"status": "ok", "model": model, "review": text}
    if text.rstrip().endswith(CUT_OFF_NOTE):
        out["cut_off"] = True
    return out


def ai_review(summary: dict, trades: list[dict], llm_call: Callable[[str], tuple[str, str]] | None = None) -> dict:
    from backend.system_state import is_paused
    if is_paused():
        return {"status": "skipped: system paused (run again after resuming)"}
    other = ((summary.get("other_books") or {}).get("week") or {}).values()
    if not trades and not any(s.get("n") for s in other) and not reasons.any_enough(summary.get("reasons")):
        return {"status": "skipped: no closed trades this week"}
    try:
        text, model = (llm_call or _default_llm_call)(_prompt(summary, trades))
    except Exception as exc:
        log.warning("post-mortem AI review failed: %s", exc)
        return {"status": f"error: {type(exc).__name__}"}
    return review_result(text, model)


# --- entry point -------------------------------------------------------------------------

def run_weekly_postmortem(week_start: date | None = None, with_ai: bool = True,
                          llm_call: Callable[[str], tuple[str, str]] | None = None,
                          tagger: Callable[[dict], list[str]] = tag_trade) -> dict:
    """Review the week starting ``week_start`` (default: the current week) and store it.
    Read-only on the journal: nothing here changes rules or records."""
    start, end = week_bounds(week_start or date.today())
    summary, trades = build_summary(start, end, tagger)
    ai = ai_review(summary, trades, llm_call) if with_ai else {"status": "skipped: not requested"}
    _save(start, end, summary, trades, ai)
    return {"status": "ok", "week_start": start.isoformat(), "week_end": end.isoformat(),
            "closed": summary["closed"], "ai_status": ai["status"]}
