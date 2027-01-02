"""Memory for the weekly AI reviews (asked 14 Dec 2026).

Each weekly review used to start from nothing: it re-proposed experiments that had already been run,
suggested changes to books that were retired, guessed setting names, and couldn't say whether a
problem was new or had shown up before. This module gathers, read-only:

* what the last few stored reviews flagged and proposed (their markdown sections, by heading);
* the backtests run since the oldest of those reviews (rule backtests and research backtests), so
  the AI can say whether a proposed experiment was run and what it showed;
* the newest Auto-Tune result of every strategy, so a change it already tested isn't proposed again;
* what is live, shadow-only or retired now, and which experiment rule sets are still being tested.

The prompts ask the AI to report on every earlier suggestion first (done / changed live / not done /
no longer relevant) and to mark each finding as new or recurring. Nothing here changes a rule.
"""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

from backend.db import get_db

EARLIER_WEEKS = 3
SECTION_CHARS = 3500
LIVE_SECTIONS = ("What went wrong", "Why trades lost", "Possible bugs", "Patterns",   # the first one until 28 Dec 2026
                 "Missed trades", "Proposed experiments")
RESEARCH_SECTIONS = ("Why trades lost", "Possible bugs", "What to watch", "Proposed experiments")

NOTES = Path(__file__).parents[1] / "config" / "review_notes.yaml"


def notes() -> dict:
    """``config/review_notes.yaml``: facts about the rules the numbers don't show. Empty on error."""
    import yaml
    try:
        return yaml.safe_load(NOTES.read_text()) or {}
    except Exception:
        return {}


def notes_block(kind: str) -> str:
    lines = notes().get(kind) or []
    return "FACTS ABOUT THE RULES (true; never call one of these a bug):\n" + "".join(f"- {x}\n" for x in lines) + "\n" if lines else ""


def _clean(x):
    """Without empty values and long decimals: they only take room."""
    if isinstance(x, dict):
        got = {str(k): _clean(v) for k, v in x.items()}
        return {k: v for k, v in got.items() if v is not None and v != {} and v != []}
    if isinstance(x, (list, tuple)):
        return [_clean(v) for v in x]
    return round(x, 3) if isinstance(x, float) else x


def _size(x) -> int:
    return len(_dump(x))


def _dump(x) -> str:
    return json.dumps(x, default=str, ensure_ascii=False, separators=(",", ":"))


def fit(data: dict, cap: int) -> str:
    """JSON of ``data`` in its own order, at most about ``cap`` characters. 2 Jan 2027: the text used to be cut in the
    middle, which silently took the end away (the AI said there was no data on the owner's trades). Now whole parts are
    left out, the most important come first, and ``left_out`` names every missing one."""
    left: list[str] = []

    def take(part: dict, room: int, path: str) -> dict:
        out = {}
        for k, v in part.items():
            size = _size(v) + len(k) + 4
            if size <= room:
                out[k] = v
                room -= size
            elif isinstance(v, dict) and room > 400:
                inner = take(v, room - len(k) - 6, f"{path}{k}.")
                if inner:
                    out[k] = inner
                    room -= _size(inner) + len(k) + 4
            else:
                left.append(path + k)
        return out
    data = _clean(data)
    if _size(data) > cap:
        data = take(data, cap, "")
        data["left_out"] = left[:60]
    return _dump(data)


_HEADING = re.compile(r"^##\s+(.+?)\s*$")


def sections(text: str | None, wanted: tuple[str, ...]) -> dict[str, str]:
    """The text under each ``## heading`` in ``wanted`` (an earlier "## Earlier suggestions" is kept
    out so a review never quotes a quote)."""
    out: dict[str, list[str]] = {}
    current = None
    for line in (text or "").splitlines():
        m = _HEADING.match(line)
        if m:
            name = m.group(1).strip()
            current = name if name in wanted else None
            if current:
                out[current] = []
            continue
        if current:
            out[current].append(line)
    return {k: "\n".join(v).strip()[:SECTION_CHARS] for k, v in out.items() if "\n".join(v).strip()}


def earlier_reviews(table: str, before: date, wanted: tuple[str, ...], n: int = EARLIER_WEEKS) -> list[dict]:
    """The last ``n`` stored reviews with an AI text, older weeks first."""
    try:
        with get_db() as conn:
            rows = conn.execute(f"SELECT week_start, created_at, ai_review FROM {table} "   # table is a constant
                                "WHERE week_start < ? AND ai_status = 'ok' AND ai_review IS NOT NULL "
                                "ORDER BY week_start DESC LIMIT ?", (before.isoformat(), n)).fetchall()
    except Exception:          # first run: the table doesn't exist yet
        return []
    out = []
    for r in reversed(rows):
        parts = sections(r["ai_review"], wanted)
        if parts:
            out.append({"week_start": r["week_start"], "built": (r["created_at"] or "")[:10], "sections": parts})
    return out


# 28 Dec 2026: the 21-27 Dec review called two losing sweep runs "mildly positive" from before-cost figures
COSTS_NOTE = (
    "Every backtest carries a 'basis': after_costs (brokerage, taxes and slippage taken off) or before_costs. Judge a "
    "backtest only on its after_costs result: call it positive or negative by that number, never by "
    "'before_costs', and say 'before costs, so not proof' when before_costs is all there is. Backtest results quoted in "
    "reviews built before 2026-12-28 were before costs: use the figures given here instead, and correct an earlier claim "
    "they contradict. "
)


def _headline(run: dict) -> dict | None:
    """A finished run's shortlisted result after costs, with the before-cost average next to it."""
    h, extra = run.get("headline"), {"basis": "before_costs"}
    if run.get("status") == "done":
        try:
            from backend.backtest.costs import stored
            got = stored(run["id"])
            if got:
                h = got["shortlisted"]
                extra = {"basis": got["basis"]}
                if got.get("before_costs"):
                    extra["avg_r_before_costs"] = got["before_costs"]["avg_r"]
        except Exception:      # the review never fails because of its memory
            pass
    if not h:
        return None
    return {**{k: h.get(k) for k in ("n", "win_rate", "avg_r", "total_r", "profit_factor", "max_drawdown_r")}, **extra}


def rule_backtests_since(since: str, limit: int = 40) -> list[dict]:
    try:
        from backend.backtest.engine import list_runs
        runs = list_runs(limit=limit, date_from=since)
    except Exception:
        return []
    out = []
    for r in runs:
        out.append({"id": r["id"], "made": (r.get("created_at") or "")[:10], "segment": r.get("segment"),
                    "rule_set": r.get("rule_set"), "period": [r.get("start_date"), r.get("end_date")],
                    "split_date": (r.get("options") or {}).get("split_date"), "status": r.get("status"),
                    "shortlisted": _headline(r), "verdicts": r.get("verdicts")})
    return out


def research_backtests_since(since: str, limit: int = 40) -> list[dict]:
    try:
        from backend.research.backtests import list_runs
        runs = list_runs(limit=limit)
    except Exception:
        return []
    out = []
    for r in runs:
        if (r.get("created_at") or "")[:10] < since:
            continue
        p, s = r.get("params") or {}, r.get("summary") or {}
        a = s.get("all") or {}
        out.append({"id": r["id"], "made": (r.get("created_at") or "")[:10], "strategy": r.get("strategy"),
                    "period": [p.get("start_date"), p.get("end_date")], "split_date": p.get("split_date"),
                    "preset": p.get("preset"), "status": r.get("status"),
                    # research strategies take their costs off every trade before any figure is made
                    "all": {**{k: a.get(k) for k in ("n", "win_rate", "avg_r", "total_r", "profit_factor",
                                                     "max_drawdown_r")}, "basis": "after_costs"} if a else None,
                    "improvements": [_line(i["name"], i.get("train"), i.get("test"), "n")
                                     for i in (s.get("extra") or {}).get("improvements") or []]})
    return out


def _line(name: str, before: dict | None, after: dict | None, count: str = "trades") -> str:
    def one(s: dict | None) -> str:
        s = s or {}
        return f"{s.get(count) or 0} trades" + (f" {s['avg_r']:+.3f}R" if s.get("avg_r") is not None else "")
    return f"{name}: before the split {one(before)}, after {one(after)}"


def autotune_results(kind: str) -> dict:
    """{strategy: newest finished Auto-Tune result}: the live rules and every version tried, R after costs."""
    from backend.autotune import engine
    from backend.research import config as rcfg
    research = set(rcfg.load().get("strategies") or {})
    keys = [k for g in ("live", "books") for k in engine.active_strategies(g) if (k in research) == (kind == "research")]
    engine.ensure_tables()
    out: dict[str, dict] = {}
    with get_db() as conn:
        for run in conn.execute("SELECT id, created_at, results FROM autotune_runs WHERE status = 'done' AND results IS NOT NULL ORDER BY id DESC LIMIT 20"):
            for key, res in (json.loads(run["results"]) or {}).items():
                if key not in keys or key in out or not res.get("baseline"):
                    continue
                v = res.get("verdict") or {}
                out[key] = {"run": run["id"], "made": (run["created_at"] or "")[:10], "period_from": res.get("start"), "split": res.get("split"),
                            "live_rules": _line("live rules", res["baseline"].get("train"), res["baseline"].get("test")),
                            "versions_tried": [_line(x["label"], x["result"].get("train"), x["result"].get("test"))
                                               for x in res.get("versions") or [] if x.get("result")],
                            "verdict": f"passed: {v.get('label')}" if v.get("passed") else f"best change failed its checks: {v['label']}"
                            if v.get("label") else v.get("text")}
            if len(out) == len(keys):
                break
    return out


def live_books() -> dict:
    """What is live, shadow-only and retired now, and the experiment rule sets still being tested."""
    from backend.decision.config import experiment_index, get_config
    from backend.retire import retired_any_segment_setups, retired_books
    cfg = get_config()
    segments, setups = retired_books()
    idx = experiment_index()
    return {
        "retired_books": sorted(segments),
        "retired_setups": sorted(f"{seg}:{setup}" for seg, setup in setups) + sorted(retired_any_segment_setups()),
        "shadow_only": sorted(cfg.global_.shadow_strategies)
        + sorted(f"{seg}:{setup}" for seg, sts in cfg.global_.shadow_setups_by_book.items() for setup in sts),
        "experiments_being_tested": {name: (v or {}).get("note") for name, v in idx["testing"].items()},
        "experiments_archived": idx["archived"],
    }


def research_books() -> dict:
    """Each research strategy's on/off switch and its real settings (so proposals use real keys)."""
    from backend.research import config as rcfg
    strategies = rcfg.load().get("strategies") or {}
    from backend.research.live_book import LABELS, live_from
    return {"live_paper_with_telegram": sorted(k for k in LABELS if live_from(k)),
            "enabled": sorted(k for k, v in strategies.items() if (v or {}).get("enabled")),
            "retired": sorted(k for k, v in strategies.items() if not (v or {}).get("enabled")),
            "settings": {k: v for k, v in strategies.items() if (v or {}).get("enabled")}}


def memory(kind: str, week_start: date) -> dict:
    """Everything one review needs to remember: ``kind`` = "live" or "research"."""
    if kind == "live":
        earlier = earlier_reviews("weekly_postmortems", week_start, LIVE_SECTIONS)
    else:
        earlier = earlier_reviews("research_postmortems", week_start, RESEARCH_SECTIONS)
    since = earlier[0]["week_start"] if earlier else week_start.isoformat()
    out = {"earlier_reviews": earlier, "backtests_since": since}
    try:
        if kind == "live":
            out["rule_backtests"] = rule_backtests_since(since)
            out["books_now"] = live_books()
        else:
            out["research_backtests"] = research_backtests_since(since)
            out["books_now"] = research_books()
        out["autotune"] = autotune_results(kind)
    except Exception as exc:     # the review never fails because of its memory
        out["error"] = f"{type(exc).__name__}: {exc}"[:200]
    return out


INSTRUCTIONS = (
    "MEMORY explains what earlier weekly reviews said ('earlier_reviews': their flagged problems and "
    "proposed experiments, oldest first), the backtests run since then, and what is live, shadow-only "
    "or retired now ('books_now'). Use it like this:\n"
    "- Start with the heading '## Earlier suggestions'. Give one line for every experiment the earlier "
    "reviews proposed: DONE (cite the backtest id and its result, and say whether it supports the idea), "
    "CHANGED LIVE (the rule or book was changed, retired or made shadow-only; say which), NOT DONE "
    "(say for how many weeks it has been open), or NO LONGER RELEVANT (why). Then one line for each "
    "problem they flagged: still there, better, or gone. If there are no earlier reviews, say so in one line.\n"
    "- 'autotune' = the newest Auto-Tune run of each strategy with every version it tried. An idea listed there "
    "was DONE: cite the run and its two results, and don't propose it again or say it has no backtest.\n"
    "- 'left_out' (here or in the other blocks) names parts that did not fit. Say 'not given to me', never that the data doesn't exist.\n"
    "- Never propose again an experiment that was done or that concerns a retired book. A not-done one "
    "may be proposed again only with the same wording, so it is recognisable.\n"
    "- In the other sections, end each finding with '(new)' or '(recurring since <week>)'.\n"
    "- Name only setting keys that appear in the config given below; don't guess key names.\n"
)


def block(mem: dict, cap: int = 60000) -> str:
    return f"MEMORY (JSON):\n{fit(mem, cap)}\n"
