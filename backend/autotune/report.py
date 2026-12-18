"""The Telegram message and the Excel file sent when an Auto-Tune run ends (17 Dec 2026). Read-only: it
only describes a stored run, and a failed send never changes the run."""

from __future__ import annotations

import json
import logging
import os
import threading

log = logging.getLogger(__name__)
HEAD = {"done": "finished", "error": "stopped on an error", "interrupted": "was cut off by a server restart"}
PARTS = (("all", "Whole period, every trade"), ("train", "Before the split, first trades"),
         ("test", "After the split, first trades"), ("test_without_best_symbol", "After the split, without the best instrument"),
         ("test_without_best_year", "After the split, without the best year"))
STATS = ("trades", "win_rate", "avg_r", "total_r", "profit_factor", "max_drawdown_r", "left_out")


def _line(name: str, s: dict | None) -> str:
    if not (s or {}).get("trades"):
        return f"{name}: no trades after the split"
    return f"{name}: {s['avg_r']:+.2f}R over {s['trades']} trades after the split"


def message(run: dict) -> str:
    """Plain text, short enough for one Telegram message (4,096 characters)."""
    out = [f"🔧 Auto-Tune run {run['id']} {HEAD.get(run['status'], run['status'])}"]
    if run["status"] != "done":
        out.append(str(run.get("progress") or "")[:200])
    results = run.get("results") or {}
    if run["status"] == "done":
        passed = sum(bool((r.get("verdict") or {}).get("passed")) for r in results.values())
        out.append(f"{passed} of {len(results)} strategies have a change that passed every check. R is after costs.")
    for r in results.values():
        out += ["", r["label"]]
        if r.get("error"):
            out.append(f"Could not be tested: {r['error'][:120]}")
            continue
        if not r.get("baseline"):
            out.append("Not tested yet")
            continue
        out.append(_line("Live rules", r["baseline"]["test"]))
        v = r.get("verdict")
        if not v:
            out.append("Changes not judged: the run did not finish")
            continue
        best = next((x for x in r["versions"] if x["key"] == v.get("version")), None)
        if best:
            out.append(_line(f"Best change, {best['label'][:60]}", best["result"]["test"]))
        failed = sum(not c["ok"] for c in v.get("checks") or [])
        out.append("✅ Passed every check: you can approve it for shadow" if v["passed"] else
                   f"Keep the live rules ({failed} of {len(v['checks'])} checks failed)" if best else
                   "Keep the live rules (no change was better before the split)")
        if (w := r.get("walk") or {}).get("enough"):
            out.append(f"Walk-forward: re-tuned {w['tuned'].get('avg_r') or 0:+.2f}R, live rules {w['live']['avg_r']:+.2f}R a trade; "
                       + ("beyond normal luck" if w["won"] else "not beyond normal luck"))
    ai = (run.get("ai") or {}).get("status")
    if ai and ai != "ok":
        out += ["", f"AI review {ai}"[:300]]
    elif ai:
        out += ["", "The AI's review of each strategy is in the file."]
    return "\n".join(out)[:4000]


def sheets(run: dict) -> list[tuple[str, list[list]]]:
    results, params = run.get("results") or {}, run.get("params") or {}
    summary = [["Strategy", "Tested from", "Split", "Best change", "Passed", "Versions tried so far",
                "Average R luck alone could show", "Can't go live from here because", "Result"]]
    versions = [["Strategy", "Version", "Source", "Entry or exit", "Change", "Period", "Trades", "Win %", "Avg R", "Total R", "Profit factor",
                 "Max drawdown R", "Left out", "AI reason or error"]]
    checks = [["Strategy", "Best change", "Check", "Passed", "Detail"]]
    for r in results.values():
        v = r.get("verdict") or {}
        summary.append([r["label"], r.get("start"), r.get("split"), v.get("label"), {True: "yes", False: "no"}.get(v.get("passed")),
                        v.get("tried"), v.get("luck_r"), v.get("not_live_reason"), r.get("error") or v.get("text") or "not judged"])
        rows = [{"label": "Live rules", "source": "live", "change": {}, "result": r["baseline"]}] if r.get("baseline") else []
        for x in rows + (r.get("versions") or []):
            lead, note = [r["label"], x["label"], x["source"], x.get("part"), json.dumps(x["change"])], x.get("error") or x.get("reason")
            if not x.get("result"):
                versions.append([*lead, "", *[None] * len(STATS), note])
            for part, name in PARTS:
                if s := (x.get("result") or {}).get(part):
                    versions.append([*lead, name, *[s.get(k) for k in STATS], note])
        checks += [[r["label"], v["label"], c["check"], "yes" if c["ok"] else "no", c["detail"]] for c in v.get("checks") or []]
    ai = run.get("ai") or {}
    groups = [["Strategy", "Group", "Value", "Trades before", "Win % before", "Avg R before", "Total R before",
               "Trades after", "Win % after", "Avg R after", "Total R after"]]
    for r in results.values():
        for name, rows_ in (r.get("groups") or {}).items():
            groups += [[r["label"], name, g["name"], *[g[p].get(k) for p in ("train", "test")
                                                       for k in ("trades", "win_rate", "avg_r", "total_r")]] for g in rows_]
    review = [["Strategy", "Part", "Text", "Why"]]
    for key, v in (ai.get("reviews") or {}).items():
        label = (results.get(key) or {}).get("label") or key
        review += [[label, name, v[k], None] for k, name in (("earns", "What earns"), ("loses", "What loses"),
                                                             ("weakest", "Weakest part")) if v.get(k)]
        review += [[label, "Idea, needs a new rule (not tested)", i["idea"], i["why"]] for i in v["ideas"]]
    walks = [["Strategy", "Test period", "To", "Chosen on earlier trades", "Earlier trades", "Avg R while tuning",
              "Trades re-tuned", "Avg R re-tuned", "Total R re-tuned", "Trades live rules", "Avg R live rules", "Total R live rules", "Result"]]
    for r in results.values():
        w = r.get("walk")
        if not w:
            continue
        for x in w["rounds"]:
            walks.append([r["label"], x["from"], x["to"], x["label"], x["past_trades"], x["past"].get("avg_r"),
                          *[x[p].get(k) for p in ("tuned", "live") for k in ("trades", "avg_r", "total_r")]])
        total = [w[p].get(k) for p in ("tuned", "live") for k in ("trades", "avg_r", "total_r")] if w["enough"] else [None] * 6
        walks.append([r["label"], "All test periods", None, None, None, (w.get("illusion") or {}).get("before"), *total,
                      w["text"]])
    shifts = [["Strategy", "Setting", "Live rules now", "Test period", "Value used", "Differs from live"]]
    for r in results.values():
        w = r.get("walk") or {}
        shifts += [[r["label"], s["setting"], s["live"], f"{x['from']} to {x['to']}", c["value"], "yes" if c["changed"] else "no"]
                   for s in w.get("shift") or [] for x, c in zip(w["rounds"], s["rounds"])]
    about = [["Item", "Value"], ["Run", run["id"]], ["Status", run["status"]], ["Progress", run.get("progress")],
             ["Started", run.get("created_at")], ["Finished", run.get("finished_at")], ["Last day tested", params.get("end")],
             ["AI review", ai.get("status") or "not used"], ["AI model", ai.get("model")],
             *[["AI suggestion refused", f"{x['strategy']}: {x['why']}"] for x in ai.get("refused") or []],
             ["How to read it", "R is after costs. The best change is chosen on trades before the split only and judged on the "
                                "later ones. First trades leave out add-ons on the same move."]]
    return [("Summary", summary), ("Versions", versions), ("Checks", checks), ("Walk-forward", walks), ("Parameter shift", shifts),
            ("Won and lost", groups), ("AI review", review), ("About", about)]


def write_file(run: dict) -> str:
    from backend.backtest.batch import export_dir, write_workbook
    path = os.path.join(export_dir(), f"auto-tune-run-{run['id']}.xlsx")
    write_workbook(path, sheets(run))
    os.chmod(path, 0o600)
    return path


def send(run_id: int) -> dict:
    """Message, then the file. Each is tried on its own; nothing raises."""
    from backend.autotune import engine
    from backend.backup import send_to_telegram
    from backend.notifications.telegram import TelegramConfigError, send_message
    out = {}
    try:
        run = engine.get_run(run_id)
        try:
            send_message(message(run))
            out["message"] = "sent"
        except TelegramConfigError as exc:
            return {"message": str(exc)}
        except Exception as exc:
            out["message"] = f"failed: {type(exc).__name__}"
        if any(r.get("baseline") or r.get("error") for r in (run.get("results") or {}).values()):
            out["file"] = send_to_telegram(write_file(run), f"Auto-Tune run {run_id}: every version, before and after the split, "
                                                            f"and the checks")["status"]
    except Exception as exc:
        log.exception("auto-tune report failed")
        out["error"] = type(exc).__name__
    log.info("auto-tune run %s report: %s", run_id, out)
    return out


def send_later(run_ids: list[int]) -> None:
    """At startup: a slow or unreachable Telegram must not hold up the server."""
    if run_ids:
        threading.Thread(target=lambda: [send(i) for i in run_ids], daemon=True, name="autotune-report").start()
