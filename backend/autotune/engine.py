"""One Auto-Tune run: baseline → fixed small changes (entry and exit) → AI review and suggestions → pick on the early trades → check on
the later ones. Runs in a background thread; every step is saved, so the page can be left and reopened."""

from __future__ import annotations

import json
import logging
import re
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable

import yaml

from backend.autotune import checks, report, runner, shift, spec as S, walk
from backend.db import get_db

log = logging.getLogger(__name__)
CONFIG = Path(__file__).resolve().parents[2] / "config" / "autotune.yaml"
_lock = threading.Lock()          # one heavy job at a time (a run or a shadow update)
_cancel = threading.Event()


def config() -> dict:
    return yaml.safe_load(CONFIG.read_text())


def _dates(cfg: dict) -> dict:
    return {**(cfg.get("strategies") or {}), **(cfg.get("book_strategies") or {})}


def active_strategies(group: str = "live") -> list[str]:
    """Strategies Auto-Tune runs: those with dates in config/autotune.yaml (21 Dec 2026: the live books only;
    a strategy taken out keeps its versions in spec.py and comes back by adding its line again)."""
    listed = _dates(config())
    return [k for k in S.STRATEGIES if k in listed and S.group_of(k) == group]


def ensure_tables() -> None:
    with get_db() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS autotune_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT DEFAULT (datetime('now', 'localtime')),
            status TEXT, progress TEXT, params TEXT, results TEXT, ai TEXT, finished_at TEXT);
        CREATE TABLE IF NOT EXISTS autotune_challengers (
            id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT DEFAULT (datetime('now', 'localtime')),
            run_id INTEGER, strategy TEXT, label TEXT, change TEXT, status TEXT, from_date TEXT, backtest TEXT,
            live_result TEXT, challenger_result TEXT, updated_at TEXT, error TEXT, pr_url TEXT, notified INTEGER DEFAULT 0);
        """)


def recover_interrupted() -> None:
    ensure_tables()
    with get_db() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM autotune_runs WHERE status = 'running'")]
        conn.execute("UPDATE autotune_runs SET status = 'interrupted', progress = 'backend restarted' WHERE status = 'running'")
    report.send_later(ids)


def _save(run_id: int, **f) -> None:
    vals = [json.dumps(v) if isinstance(v, (dict, list)) else v for v in f.values()]
    with get_db() as conn:
        conn.execute(f"UPDATE autotune_runs SET {', '.join(k + ' = ?' for k in f)} WHERE id = ?", (*vals, run_id))


def _decode(row, fields) -> dict:
    d = dict(row)
    for k in fields:
        d[k] = json.loads(d[k]) if d.get(k) else None
    return d


def get_run(run_id: int) -> dict | None:
    ensure_tables()
    with get_db() as conn:
        r = conn.execute("SELECT * FROM autotune_runs WHERE id = ?", (run_id,)).fetchone()
    return _decode(r, ("params", "results", "ai")) if r else None


def list_runs(limit: int = 20, group: str = "live") -> list[dict]:
    """The page's runs: a run belongs to the group of its strategies (28 Dec 2026: the book strategies have their own page)."""
    ensure_tables()
    with get_db() as conn:
        rows = [dict(r) for r in conn.execute("SELECT id, created_at, status, progress, finished_at, params FROM autotune_runs ORDER BY id DESC")]
    out = []
    for r in rows:
        keys = json.loads(r.pop("params") or "{}").get("strategies") or []
        if (S.group_of(keys[0]) if keys else "live") == group:
            out.append(r)
    return out[:limit]


def tried_before(strategy: str, run_id: int) -> list[str]:
    """Versions of this strategy tested in earlier runs: the more you try, the less one good result means."""
    with get_db() as conn:
        rows = conn.execute("SELECT results FROM autotune_runs WHERE id < ? AND results IS NOT NULL", (run_id,)).fetchall()
    seen = set()
    for r in rows:
        for v in ((json.loads(r["results"]) or {}).get(strategy) or {}).get("versions") or []:
            seen.add(json.dumps(v["change"], sort_keys=True))
    return sorted(seen)


# --- start / stop ------------------------------------------------------------------------------------

def busy() -> str | None:
    from backend.backtest import batch, engine as be
    if _lock.locked():
        return "Auto-Tune or a backtest of the book strategies is already running"
    if batch._lock.locked() or be._run_lock.locked():
        return "another backtest is running; wait for it to finish"
    return None


def start(strategies: list[str] | None = None, use_ai: bool = True, group: str = "live") -> int:
    keys = [k for k in active_strategies(group) if not strategies or k in strategies]
    if not keys:
        raise ValueError("no strategy selected")
    if why := busy():
        raise RuntimeError(why)
    ensure_tables()
    end = (date.today() - timedelta(days=1)).isoformat()
    params = {"strategies": keys, "use_ai": use_ai, "end": end}
    with get_db() as conn:
        run_id = conn.execute("INSERT INTO autotune_runs (status, progress, params, results) VALUES ('running', 'starting', ?, '{}')",
                              (json.dumps(params),)).lastrowid
    _cancel.clear()
    threading.Thread(target=_safely, args=(run_id, keys, use_ai, date.fromisoformat(end)), daemon=True,
                     name=f"autotune-{run_id}").start()
    return run_id


def cancel() -> None:
    _cancel.set()


class Cancelled(BaseException):
    """Not an Exception, so a backtest that records its own errors can't swallow the stop."""


def _safely(run_id, *args) -> None:
    try:
        execute(run_id, *args)
    except Cancelled:
        _save(run_id, status="cancelled", progress="stopped by you")
        return                       # you pressed Stop: no message needed
    except Exception as exc:
        log.exception("auto-tune failed")
        _save(run_id, status="error", progress=f"{type(exc).__name__}: {exc}"[:300])
    report.send(run_id)


def execute(run_id: int, keys: list[str], use_ai: bool, end: date, run_fn=None,
            llm_call: Callable[[str], tuple[str, str]] | None = None) -> dict:
    run_fn = run_fn or runner.run
    cfg = config()
    results: dict[str, dict] = {}
    rows: dict[str, dict[str, list[dict]]] = {}
    before: dict[str, list[str]] = {}
    with _lock:
        def progress_for(n, key, what):
            def on_progress(msg):
                if _cancel.is_set():
                    raise Cancelled()
                _save(run_id, progress=f"{n}/{len(keys)} {S.STRATEGIES[key]['label']} · {what} · {msg}"[:200])
            on_progress("starting")
            return on_progress

        for n, key in enumerate(keys, 1):
            spec, dates = S.STRATEGIES[key], _dates(cfg)[key]
            res = results[key] = {"label": spec["label"], "start": dates["start"], "split": dates["split"], "versions": [],
                                  "baseline": None}
            earlier = tried_before(key, run_id)
            on_step = progress_for(n, key, "baseline and small changes")
            versions = [{"key": v["key"], "label": v["label"], "change": v["set"], "source": "fixed",
                         "neighbour": v.get("neighbour")} for v in spec["variants"]]
            try:
                out = run_fn(key, [{}, *[v["change"] for v in versions]], date.fromisoformat(dates["start"]), end, on_step)
                if isinstance(out[0], Exception):
                    raise out[0]
            except Cancelled:
                raise
            except Exception as exc:
                log.warning("auto-tune %s failed: %s", key, exc)
                res["error"] = (str(exc) if isinstance(exc, RuntimeError) else f"{type(exc).__name__}: {exc}")[:300]
                _save(run_id, results=results)
                continue
            rows[key] = {"": out[0]}
            before[key] = earlier
            res["baseline"] = checks.result(out[0], dates["split"])
            res["groups"] = checks.groups(out[0], dates["split"])
            _add(res, rows[key], versions, out[1:], dates["split"])
            names = {"": "Live rules", **{v["key"]: v["label"] for v in versions}}
            res["walk"] = walk.walk(rows[key], names, date.fromisoformat(dates["start"]), end, dates, cfg["walk_forward"])
            changes = {"": {}, **{v["key"]: v["change"] for v in versions}}
            res["walk"]["shift"] = shift.table(key, [changes[r["pick"]] for r in res["walk"]["rounds"]])
            _save(run_id, results=results)

        if use_ai and any(r.get("baseline") for r in results.values()):
            def on_review(msg):
                if _cancel.is_set():
                    raise Cancelled()
                _save(run_id, progress=msg[:200])
            ai = review_all({k: r for k, r in results.items() if r.get("baseline")}, cfg["ai"], llm_call, on_review)
            _save(run_id, ai=ai)
            for n, key in enumerate(keys, 1):
                mine = [s for s in ai.get("suggestions") or [] if s["strategy"] == key]
                if not mine:
                    continue
                dates = _dates(cfg)[key]
                versions = [{"key": f"ai_{i}", "label": s["label"], "change": s["change"], "source": "ai",
                             "reason": s["reason"]} for i, s in enumerate(mine, 1)]
                try:
                    out = run_fn(key, [v["change"] for v in versions], date.fromisoformat(dates["start"]), end,
                                 progress_for(n, key, "AI suggestions"))
                except Exception as exc:      # the fixed versions above still count
                    out = [exc] * len(versions)
                _add(results[key], rows[key], versions, out, dates["split"])
                _save(run_id, results=results)

        for key, res in results.items():
            if res.get("baseline"):
                _decide(key, res, rows[key], cfg["checks"], before[key])
        _save(run_id, status="done", progress="done", results=results,
              finished_at=datetime.now().isoformat(sep=" ", timespec="seconds"))
    return results


def _add(res: dict, rows: dict, versions: list[dict], out: list, split: str) -> None:
    for v, trades in zip(versions, out):
        v["part"] = S.part(v["change"])
        if isinstance(trades, Exception):
            v["error"] = f"{type(trades).__name__}: {trades}"[:200]
        else:
            v["result"] = checks.result(trades, split)
            rows[v["key"]] = trades
        res["versions"].append(v)


def _decide(key: str, res: dict, rows: dict, limits: dict, earlier: list[str]) -> None:
    best = checks.pick(res["versions"], res["baseline"], limits["min_train_trades"])
    tried = len({json.dumps(v["change"], sort_keys=True) for v in res["versions"]} | set(earlier))
    if best is None:
        res["verdict"] = {"passed": False, "text": "No change beat the live rules on the trades before the split "
                                                   "(or there were too few to tell). Keep the live rules."}
        return
    done = checks.judge(best, res["versions"], res["baseline"], limits)
    passed = all(c["ok"] for c in done)
    res["verdict"] = {
        "passed": passed, "version": best["key"], "label": best["label"], "checks": done, "tried": tried,
        "luck_r": checks.luck_r(rows[best["key"]], res["split"], tried),
        "not_live_reason": S.step_is_test_only(key, best["change"]),
        "text": "Passed every check. You can run it in shadow next to the live rules." if passed else
                f"Keep the live rules: it failed {sum(not c['ok'] for c in done)} of {len(done)} checks."}


# --- AI review ---------------------------------------------------------------------------------------

def live_settings(key: str) -> dict:
    """The strategy's live settings, as the AI reads them (no alert, shadow-setup or research blocks)."""
    from backend.decision.config import get_config
    spec = S.STRATEGIES[key]
    if spec["kind"] == "books":
        from backend.books.config import strategy
        return {k: v for k, v in strategy(key).items() if k not in ("label", "book", "key", "enabled")}
    if spec["kind"] == "trend":
        from backend.research.config import strategy
        return {k: v for k, v in strategy(spec["research_key"]).items() if k not in ("alerts", "live", "label")}
    cfg = get_config().model_dump(mode="json")
    book = dict(cfg["instruments"][spec["block"].split(".")[1]])
    for k in ("near_miss", "v2", "v3", "research", "reversal", "trend_pullback" if spec["kind"] == "proxy" else "",
              "rsi_extreme" if spec["kind"] == "proxy" else "", "" if spec.get("segment") == "sweep_proxy" else "liquidity_sweep"):
        book.pop(k, None)
    out = {"book": book}
    if spec.get("strategies"):
        out["setups"] = {k: v for k, v in cfg["strategies"].items() if k in spec["strategies"]}
        out["setups_allowed_by_regime"] = cfg["global_" if "global_" in cfg else "global"]["permissions"]
    return out


def prompt(key: str, r: dict, ai_cfg: dict) -> str:
    """One strategy: its rules, settings and results. Only results from BEFORE the split go to the AI: the
    later trades stay unseen until the final check."""
    spec = S.STRATEGIES[key]
    early = lambda rows: [{"name": g["name"], **g["train"]} for g in rows if g["train"].get("trades")]   # noqa: E731
    data = {"live_rules_result": r["baseline"]["train"],
            "live_rules_by_group": {name: early(rows) for name, rows in (r.get("groups") or {}).items()},
            "tested_changes": [{"label": v["label"], "change": v["change"], **v["result"]["train"]}
                               for v in r["versions"] if v.get("result")]}
    may = {k: v if isinstance(v, list) else {"min": v[0], "max": v[1]} for k, v in spec["knobs"].items()}
    skip = ""
    if spec.get("skip"):
        skip = ('To leave trades out use the setting "skip": a list of 1 to 3 rules, each with any of these fields, '
                f"e.g. [{json.dumps({f: v[0] for f, v in list(spec['skip'].items())[:1]})}]. "
                f"Allowed values: {json.dumps(spec['skip'])}\n")
    return (
        f"Review one trading strategy for Indian markets: {r['label']}. Look at the whole setup: which trades it takes, "
        "entry timing, filters, stops, targets and the markets it trades.\n\n"
        f"RULES\n{spec['rules']}\n\nLIVE SETTINGS\n{json.dumps(live_settings(key), default=str)}\n\n"
        f"BACKTEST RESULTS from {r['start']} to {r['split']} (after costs, in R = the amount risked per trade; first trades "
        f"only, add-ons left out)\n{json.dumps(data)}\n\n"
        f"SETTINGS YOU MAY CHANGE\n{json.dumps(may)}\n{skip}"
        "step_atr / step_move_atr: the stop shifts step_move_atr ATR for every step_atr ATR the price moves in favour.\n\n"
        "Write:\n"
        "1. review: what earns the money, what loses it, and the weakest part of the setup. Name the numbers. Plain English, "
        "short sentences. Say when a group has too few trades to judge (under 30).\n"
        f"2. suggestions: at most {ai_cfg['max_suggestions_per_strategy']} new versions to backtest now, each changing 1 to "
        f"{ai_cfg['max_changes_per_suggestion']} of the settings above (skip counts as one). Cover the entry as well as the "
        "exit when the results support it. Average R after costs matters, not win rate. Don't cut a group only because it "
        "lost on a few trades, and don't repeat a tested change. If nothing is supported, give none.\n"
        f"3. ideas: at most {ai_cfg['max_ideas_per_strategy']} improvements that need a new rule and can't be tested with these "
        "settings, with the reason from the results. Give none rather than a generic one.\n\n"
        'Reply with JSON only: {"review": {"earns": "<1-2 sentences>", "loses": "<1-2 sentences>", "weakest": "<1-2 sentences>"}, '
        '"suggestions": [{"change": {"<setting>": <value>}, "label": "<under 12 words>", "reason": "<one sentence>"}], '
        '"ideas": [{"idea": "<one sentence>", "why": "<one sentence>"}]}')


def review_all(results: dict, ai_cfg: dict, llm_call=None, on_step=lambda msg: None) -> dict:
    """One AI call per strategy. A failed call loses that strategy's review only."""
    from backend.system_state import is_paused
    out = {"status": "ok", "model": None, "suggestions": [], "refused": [], "reviews": {}}
    if is_paused():
        return {**out, "status": "skipped: the system is paused"}
    if llm_call is None:
        from backend.journal.postmortem import _default_llm_call as llm_call
    failed = []
    for n, (key, r) in enumerate(results.items(), 1):
        on_step(f"AI review {n}/{len(results)} · {r['label']}")
        try:
            text, out["model"] = llm_call(prompt(key, r, ai_cfg))
            raw = json.loads(re.search(r"\{.*\}", text, re.S).group(0))
            suggestions, ideas, review = raw.get("suggestions") or [], raw.get("ideas") or [], raw.get("review") or {}
            if not (isinstance(suggestions, list) and isinstance(ideas, list) and isinstance(review, dict)):
                raise ValueError("unexpected reply")
        except Exception as exc:
            log.warning("auto-tune AI review of %s failed: %s", key, exc)
            failed.append(f"{r['label']} ({type(exc).__name__})")
            continue
        out["reviews"][key] = {
            **{k: str(review.get(k) or "")[:600] for k in ("earns", "loses", "weakest")},
            "ideas": [{"idea": str(i.get("idea") or "")[:400], "why": str(i.get("why") or "")[:400]}
                      for i in ideas[:ai_cfg["max_ideas_per_strategy"]] if isinstance(i, dict) and i.get("idea")]}
        good, refused = _clean(key, suggestions, r, ai_cfg)
        out["suggestions"] += good
        out["refused"] += refused
    if failed:
        out["status"] = f"failed for {len(failed)} of {len(results)}: " + ", ".join(failed)
    return out


def _clean(key: str, raw: list, r: dict, ai_cfg: dict) -> tuple[list[dict], list[dict]]:
    good, refused = [], []
    for s in raw[:10]:
        try:
            if not isinstance(s, dict):
                raise ValueError("not a suggestion")
            if len(good) >= ai_cfg["max_suggestions_per_strategy"]:
                raise ValueError("too many suggestions for this strategy")
            change = S.check_change(key, s.get("change"), ai_cfg["max_changes_per_suggestion"])
            if change in [v["change"] for v in r["versions"]] + [g["change"] for g in good]:
                raise ValueError("already tested")
        except ValueError as exc:
            refused.append({"strategy": key, "why": str(exc)})
            continue
        good.append({"strategy": key, "change": change, "reason": str(s.get("reason") or "")[:300],
                     "label": str(s.get("label") or "AI suggestion")[:100]})
    return good, refused
