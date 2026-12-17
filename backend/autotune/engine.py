"""One Auto-Tune run: baseline → fixed small changes → AI suggestions → pick on the early trades → check on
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

from backend.autotune import checks, report, runner, spec as S
from backend.db import get_db

log = logging.getLogger(__name__)
CONFIG = Path(__file__).resolve().parents[2] / "config" / "autotune.yaml"
_lock = threading.Lock()          # one heavy job at a time (a run or a shadow update)
_cancel = threading.Event()


def config() -> dict:
    return yaml.safe_load(CONFIG.read_text())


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


def list_runs(limit: int = 20) -> list[dict]:
    ensure_tables()
    with get_db() as conn:
        return [dict(r) for r in conn.execute("SELECT id, created_at, status, progress, finished_at FROM autotune_runs "
                                              "ORDER BY id DESC LIMIT ?", (limit,))]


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
        return "Auto-Tune is already running"
    if batch._lock.locked() or be._run_lock.locked():
        return "another backtest is running; wait for it to finish"
    return None


def start(strategies: list[str] | None = None, use_ai: bool = True) -> int:
    keys = [k for k in S.STRATEGIES if not strategies or k in strategies]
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
            spec, dates = S.STRATEGIES[key], cfg["strategies"][key]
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
            _add(res, rows[key], versions, out[1:], dates["split"])
            _save(run_id, results=results)

        if use_ai and any(r.get("baseline") for r in results.values()):
            _save(run_id, progress="asking the AI for suggestions")
            ai = suggest({k: r for k, r in results.items() if r.get("baseline")}, cfg["ai"], llm_call)
            _save(run_id, ai=ai)
            for n, key in enumerate(keys, 1):
                mine = [s for s in ai.get("suggestions") or [] if s["strategy"] == key]
                if not mine:
                    continue
                dates = cfg["strategies"][key]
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


# --- AI suggestions ----------------------------------------------------------------------------------

def prompt(results: dict, ai_cfg: dict) -> str:
    """Only results from BEFORE the split go to the AI: the later trades stay unseen until the final check."""
    data = {}
    for key, r in results.items():
        data[key] = {"name": r["label"], "live_rules": r["baseline"]["train"],
                     "tested": [{"change": v["change"], **(v["result"]["train"])} for v in r["versions"] if v.get("result")],
                     "settings_you_may_change": {k: {"min": lo, "max": hi} for k, (lo, hi) in S.STRATEGIES[key]["knobs"].items()}}
    return (
        "You help tune trading strategies for Indian futures, options and MCX. Each was backtested after costs with its "
        "live rules and with small changes. Results are in R (the amount risked per trade). step_atr / step_move_atr: the "
        "stop shifts step_move_atr ATR for every step_atr ATR the price moves in favour.\n\n"
        f"Suggest at most {ai_cfg['max_suggestions_per_strategy']} new versions per strategy, each changing 1 to "
        f"{ai_cfg['max_changes_per_suggestion']} of its listed settings inside the limits. Suggest only what the results "
        "support, such as a value between or near two that did better, or two helpful changes together. Average R after "
        "costs matters, not win rate. Where the results show no edge or fewer than 30 trades, suggest nothing. Don't repeat "
        "a tested change.\n\n"
        'Reply with JSON only: {"suggestions": [{"strategy": "<key>", "change": {"<setting>": <number>}, '
        '"label": "<under 12 words>", "reason": "<one sentence>"}]}\n\n'
        f"RESULTS:\n{json.dumps(data)}")


def suggest(results: dict, ai_cfg: dict, llm_call=None) -> dict:
    try:
        if llm_call is None:
            from backend.journal.postmortem import _default_llm_call as llm_call
        text, model = llm_call(prompt(results, ai_cfg))
        found = re.search(r"\{.*\}", text, re.S)
        raw = json.loads(found.group(0))["suggestions"]
        if not isinstance(raw, list):
            raise ValueError("no list of suggestions")
    except Exception as exc:
        log.warning("auto-tune AI suggestions failed: %s", exc)
        return {"status": f"failed: {type(exc).__name__}", "suggestions": [], "refused": []}
    good, refused, count = [], [], {}
    for s in raw[:40]:
        key = s.get("strategy") if isinstance(s, dict) else None
        try:
            if key not in results:
                raise ValueError("unknown strategy")
            if count.get(key, 0) >= ai_cfg["max_suggestions_per_strategy"]:
                raise ValueError("too many suggestions for this strategy")
            change = S.check_change(key, s.get("change"), ai_cfg["max_changes_per_suggestion"])
            known = [v["change"] for v in results[key]["versions"]] + [g["change"] for g in good if g["strategy"] == key]
            if change in known:
                raise ValueError("already tested")
        except ValueError as exc:
            refused.append({"strategy": str(key)[:40], "why": str(exc)})
            continue
        count[key] = count.get(key, 0) + 1
        good.append({"strategy": key, "change": change, "reason": str(s.get("reason") or "")[:300],
                     "label": str(s.get("label") or "AI suggestion")[:100]})
    return {"status": "ok", "model": model, "suggestions": good, "refused": refused}
