"""A grade for every setup from its own evidence (asked 1 Jan 2027). Read-only and display only: no scan, alert, size,
limit or ranking reads it.

The old 0-100 score did not predict results (see ``backtest/sweep_score.py``), and most setups have far too few trades to
score one trade against another. So the setup is graded, buys and sells apart where both are traded:

  A  100+ trades, profit in both periods, clearly above luck, and 30+ new live trades that agree
  B  profit in both periods, not proven yet
  C  mixed, too few trades, no stored test, or a live record that disagrees
  D  lost in both periods

Everything is after costs. The backtest is one that is already stored (``config/setup_grades.yaml`` says which); nothing is
run here. ``expected_r`` is the average pulled towards zero when there are few trades, so setups can be compared.
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from datetime import date
from pathlib import Path

import yaml

CONFIG = Path(__file__).resolve().parents[1] / "config" / "setup_grades.yaml"
ORDER = "ABCD"


def config() -> dict:
    return yaml.safe_load(CONFIG.read_text())


# --- grading (pure) --------------------------------------------------------------------------------------

def margin(rows: list[tuple[str, float]], z: float = 1.0) -> float | None:
    """``z`` standard errors of the average of (day, R); a month of trades counts as one bet."""
    n = len(rows)
    avg = sum(r for _, r in rows) / n if n else 0.0
    bets: dict[str, float] = defaultdict(float)
    for day, r in rows:
        bets[day[:7]] += r - avg
    g = len(bets)
    return z * math.sqrt(g / (g - 1) * sum(b * b for b in bets.values())) / n if g > 1 else None


def evidence(rows: list[tuple[str, float]], split: str) -> dict:
    """(entry day, R after costs) → the two periods and the standard error of the whole."""
    def part(p):
        return {"trades": len(p), "avg_r": round(sum(r for _, r in p) / len(p), 3) if p else None}
    return {"split": split, "before": part([x for x in rows if x[0] < split]), "after": part([x for x in rows if x[0] >= split]),
            "se": margin(rows)}


def grade(test: dict | None, live: dict, lim: dict, live_before_costs: bool = False) -> dict:
    """``{grade, reason, trades, avg_r, expected_r}``. ``live``: ``{closed, avg_r}`` of the new trades."""
    agrees = live["closed"] >= lim["min_live"] and live["avg_r"] is not None
    against = agrees and live["avg_r"] <= 0
    said = f"{live['closed']} new trades averaged {live['avg_r']:+.2f}R" if live["avg_r"] is not None else ""
    if not test or "error" in test:
        why = (test or {}).get("error") or "no stored test"
        return {"grade": "C", "reason": f"Not proven: {why}." + (f" {said}." if agrees else ""), "trades": 0, "avg_r": None, "expected_r": None}
    a, b = test["before"], test["after"]
    n = a["trades"] + b["trades"]
    avg = (a["trades"] * (a["avg_r"] or 0) + b["trades"] * (b["avg_r"] or 0)) / n if n else None
    out = {"trades": n, "avg_r": round(avg, 3) if n else None, "expected_r": round(avg * n / (n + lim["pull"]), 3) if n else None}
    if n < lim["min_trades"] or min(a["trades"], b["trades"]) < lim["min_each"]:
        return {**out, "grade": "C", "reason": f"Too few trades to judge: {a['trades']} before and {b['trades']} after the split "
                                               f"(needs {lim['min_trades']} in all and {lim['min_each']} in each)."}
    if a["avg_r"] < 0 and b["avg_r"] < 0:
        return {**out, "grade": "D", "reason": "Lost in both periods."}
    if not (a["avg_r"] > 0 and b["avg_r"] > 0):
        return {**out, "grade": "C", "reason": "Mixed: it made money in only one of the two periods."}
    if against:
        return {**out, "grade": "C", "reason": f"Made money in both periods of the backtest, but {said}."}
    missing = []
    if n < lim["min_trades_a"]:
        missing.append(f"{n} backtest trades of {lim['min_trades_a']}")
    if test.get("se") is None:
        missing.append("luck not measured by this stored run")
    elif avg <= lim["luck_z"] * test["se"]:
        missing.append("the average could still be luck")
    if live_before_costs:
        missing.append("its live record is before costs")
    if not agrees:
        missing.append(f"{live['closed']} new live trades of {lim['min_live']}")
    if missing:
        return {**out, "grade": "B", "reason": f"Made money in both periods. Not proven: {'; '.join(missing)}."}
    return {**out, "grade": "A", "reason": f"Made money in both periods, above luck, and {said}."}


# --- the stored tests --------------------------------------------------------------------------------------

def _days(start, end) -> int:
    try:
        return (date.fromisoformat(str(end)[:10]) - date.fromisoformat(str(start)[:10])).days
    except ValueError:
        return 0


def _autotune(t: dict, side: str | None, since: str) -> dict:
    from backend.autotune.engine import ensure_tables
    from backend.db import get_db
    ensure_tables()
    with get_db() as conn:
        runs = conn.execute("SELECT id, created_at, results FROM autotune_runs WHERE status = 'done' AND results IS NOT NULL "
                            "AND substr(created_at, 1, 10) >= ? ORDER BY id DESC", (since,))
        for run in runs:
            res = (json.loads(run["results"]) or {}).get(t["autotune"]) or {}
            if not res.get("baseline"):
                continue
            part = res["baseline"]
            if t.get("version"):
                part = next((v.get("result") for v in res["versions"] if v["key"] == t["version"]), None)
            elif side:
                part = next((s for s in (res.get("groups") or {}).get("Side") or () if s["name"] == side), None)
            if not part:
                continue
            se = (part.get("first") or part).get("se_r")
            return {"split": res["split"], "before": {k: part["train"].get(k) for k in ("trades", "avg_r")},
                    "after": {k: part["test"].get(k) for k in ("trades", "avg_r")}, "se": se,
                    "source": f"Auto-Tune run {run['id']}", "day": run["created_at"][:10], "start": res["start"]}
    return {"error": f"no Auto-Tune result since its rules last changed on {since}" if since else "no Auto-Tune result for it yet"}


def _longest(runs: list[dict]) -> dict | None:
    return max(runs, key=lambda r: (_days(r["start"], r["end"]), r["id"]), default=None)


def _rule(t: dict, side: str | None, since: str) -> dict:
    from backend.backtest import engine
    from backend.backtest.costs import _net, bps_for
    from backend.db import get_db
    engine.ensure_tables()
    with get_db() as conn:
        rows = [dict(r) for r in conn.execute("SELECT id, created_at, start_date AS start, end_date AS end, options FROM rule_backtests WHERE segment = ? "
                                              "AND rule_set = 'current' AND status = 'done' AND substr(created_at, 1, 10) >= ?", (t["rule"], since))]
        for r in rows:
            o = json.loads(r["options"] or "{}")
            r["split"] = o.get("split_date")
            r["partial"] = bool(o.get("max_symbols") or o.get("daily_only"))
        run = _longest([r for r in rows if r["split"] and not r["partial"]])
        if run is None:
            return {"error": "no Rule Backtest run of it with a split date" + (f" since its rules last changed on {since}" if since else "")}
        trades = json.loads(conn.execute("SELECT trades FROM rule_backtests WHERE id = ?", (run["id"],)).fetchone()["trades"] or "[]")
    mine = [x for x in trades if x.get("status") == "closed" and x.get("pnl_r") is not None and x.get("shortlisted") and not x.get("stacked_all")
            and (not t.get("setup") or x["setup"] == t["setup"]) and (not side or x["direction"] == side)]
    net = _net(mine, bps_for(t["rule"]))       # runs that already took their costs off keep them
    if net is None:
        return {"error": "its stored run can't be counted after costs"}
    return {**evidence([(x["signal_ts"][:10], x["pnl_r"]) for x in net], run["split"]),
            "source": f"Rule Backtest run {run['id']}", "day": run["created_at"][:10], "start": run["start"]}


def _research(t: dict, side: str | None, since: str) -> dict:
    from backend.db import get_db
    from backend.research.backtests import ensure_table
    ensure_table()
    with get_db() as conn:
        rows = []
        for r in conn.execute("SELECT id, created_at, params FROM research_backtests WHERE strategy = ? AND status = 'done' "
                              "AND substr(created_at, 1, 10) >= ?", (t["research"], since)):
            p = json.loads(r["params"] or "{}")
            if p.get("split_date") and not p.get("overrides"):        # other settings are another strategy
                rows.append({"id": r["id"], "created_at": r["created_at"], "start": p.get("start_date"), "end": p.get("end_date"), "split": str(p["split_date"])[:10]})
        run = _longest(rows)
        if run is None:
            return {"error": "no backtest of it with a split date" + (f" since its rules last changed on {since}" if since else "")}
        trades = json.loads(conn.execute("SELECT trades FROM research_backtests WHERE id = ?", (run["id"],)).fetchone()["trades"] or "[]")
    return _plain(trades, side, run, "Research backtest")


def _book(t: dict, side: str | None, since: str) -> dict:
    from backend.books.backtest import busy, ensure_table
    from backend.db import get_db
    if not busy():
        ensure_table()
    with get_db() as conn:
        run = _longest([dict(r) for r in conn.execute("SELECT id, created_at, start_date AS start, end_date AS end, split_date AS split FROM book_backtests "
                                                      "WHERE strategy = ? AND status = 'done' AND split_date IS NOT NULL AND substr(created_at, 1, 10) >= ?",
                                                      (t["book"], since))])
        if run is None:
            return {"error": "no backtest of it with a split date"}
        trades = json.loads(conn.execute("SELECT trades FROM book_backtests WHERE id = ?", (run["id"],)).fetchone()["trades"] or "[]")
    return _plain(trades, side, run, "Strategy from Books backtest")


def _plain(trades: list[dict], side: str | None, run: dict, what: str) -> dict:
    rows = [(str(x.get("entry_date") or x.get("signal_date"))[:10], x["pnl_r"]) for x in trades
            if x.get("status") == "closed" and x.get("pnl_r") is not None and (not side or x.get("direction") == side)]
    return {**evidence(rows, run["split"]), "source": f"{what} {run['id']}", "day": run["created_at"][:10], "start": str(run["start"])[:10]}


_READ = {"autotune": _autotune, "rule": _rule, "research": _research, "book": _book}


def stored_test(s: dict) -> dict:
    t = s["test"]
    if "none" in t:
        return {"error": t["none"]}
    return next(fn for k, fn in _READ.items() if k in t)(t, s.get("side"), s.get("rules_from") or "")


def live_record(s: dict, trades: list[dict], since: str) -> dict:
    """New closed trades of one setup, alerted or not (valid signals only), R after costs unless the page says otherwise."""
    rs = [t["r"] for t in trades if t["status"] == "closed" and t["r"] is not None and (t["entry_date"] or "")[:10] >= since
          and (not s.get("side") or t["side"] == s["side"]) and (not s.get("segment") or t.get("segment") == s["segment"])]
    return {"closed": len(rs), "avg_r": round(sum(rs) / len(rs), 3) if rs else None}


def overview() -> dict:
    """{live, research, limits, proof_from}: every setup with its grade and the evidence, best first."""
    from backend import groups
    cfg = config()
    where = {k: (name, source, ref, page) for k, name, source, ref, page, _ in groups.STRATEGIES}
    out: dict = {"live": [], "research": [], "limits": cfg["limits"], "proof_from": cfg["proof_from"]}
    cache: dict[str, list[dict]] = {}
    for s in cfg["setups"]:
        _, source, ref, page = where[s["strategy"]]
        row = {"key": s["key"], "name": s["name"], "page": page, "before_costs": bool(s.get("live_before_costs"))}
        try:
            if s["strategy"] not in cache:
                cache[s["strategy"]] = groups.trades(s["strategy"])
            live = live_record(s, cache[s["strategy"]], cfg["proof_from"])
            test = stored_test(s)
            row.update(live=live, test=None if "error" in test else test, **grade(test, live, cfg["limits"], row["before_costs"]))
        except Exception as exc:       # one setup's data never hides the others
            row.update(grade=None, reason=f"Could not be graded: {type(exc).__name__}: {exc}"[:200], live=None, test=None, trades=0,
                       avg_r=None, expected_r=None)
        live_here = groups.is_live(source, ref)
        if live_here and source == "journal" and s.get("segment"):
            from backend.decision.config import get_config
            live_here = any(not get_config().global_.is_shadow(s["segment"], x.rpartition(":")[2]) for x in ref)
        out["live" if live_here else "research"].append(row)
    for k in ("live", "research"):
        out[k].sort(key=lambda r: (ORDER.find(r["grade"]) if r["grade"] else 9, -(r["expected_r"] if r["expected_r"] is not None else -9)))
    return out
