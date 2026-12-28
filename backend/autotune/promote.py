"""After a pass: shadow the new version on new market days, then open a pull request when you press
"Make live". Nothing here changes a live rule by itself.

Shadow = both versions are run over the days since you approved it (the same stored bars, so both see
exactly the same market), refreshed every weekend or on demand. No alerts, no journal records.
"""

from __future__ import annotations

import base64
import json
import os
import threading
import urllib.error
import urllib.request
from datetime import date, datetime

import yaml

from backend import tuned
from backend.autotune import checks, engine, runner, spec as S
from backend.db import get_db, get_setting, set_setting
from backend.decision import config as dconf

FIELDS = ("change", "backtest", "live_result", "challenger_result")
TOKEN_SETTING = "autotune_github_token"


def _rows(where: str = "1=1", args: tuple = ()) -> list[dict]:
    engine.ensure_tables()
    with get_db() as conn:
        rows = conn.execute(f"SELECT * FROM autotune_challengers WHERE {where} ORDER BY id DESC", args).fetchall()
    return [engine._decode(r, FIELDS) for r in rows]


def get(cid: int) -> dict | None:
    return next(iter(_rows("id = ?", (cid,))), None)


def _update(cid: int, **f) -> None:
    vals = [json.dumps(v) if isinstance(v, (dict, list)) else v for v in f.values()]
    with get_db() as conn:
        conn.execute(f"UPDATE autotune_challengers SET {', '.join(k + ' = ?' for k in f)} WHERE id = ?", (*vals, cid))


def list_all(group: str = "live") -> list[dict]:
    return [{**c, "strategy_label": S.STRATEGIES[c["strategy"]]["label"], **readiness(c)} for c in _rows()
            if c["strategy"] in S.STRATEGIES and S.group_of(c["strategy"]) == group]


def approve_shadow(run_id: int, strategy: str) -> int:
    run = engine.get_run(run_id)
    res = ((run or {}).get("results") or {}).get(strategy)
    verdict = (res or {}).get("verdict") or {}
    if not verdict.get("passed"):
        raise ValueError("this strategy has no version that passed every check in that run")
    if any(c["strategy"] == strategy for c in _rows("status = 'shadow'")):
        raise ValueError("this strategy already has a version in shadow; stop it first")
    v = next(x for x in res["versions"] if x["key"] == verdict["version"])
    with get_db() as conn:
        return conn.execute(
            "INSERT INTO autotune_challengers (run_id, strategy, label, change, status, from_date, backtest) "
            "VALUES (?, ?, ?, ?, 'shadow', ?, ?)",
            (run_id, strategy, v["label"], json.dumps(v["change"]), date.today().isoformat(),
             json.dumps({"live": res["baseline"], "challenger": v["result"]}))).lastrowid


def stop(cid: int) -> None:
    c = get(cid)
    if not c or c["status"] != "shadow":
        raise ValueError("not in shadow")
    _update(cid, status="stopped")


def readiness(c: dict) -> dict:
    """{ready, why, needed}: whether "Make live" may be pressed."""
    sh = engine.config()["shadow"]
    needed = sh["min_trades_slow"] if S.STRATEGIES[c["strategy"]].get("slow") else sh["min_trades"]
    new, old = c.get("challenger_result") or {}, c.get("live_result") or {}
    n = new.get("trades") or 0
    why = None
    if c["status"] != "shadow":
        why = f"status: {c['status']}"
    elif reason := S.step_is_test_only(c["strategy"], c["change"]):
        why = reason
    elif n < needed:
        why = f"{n} of {needed} shadow trades so far"
    elif (new.get("avg_r") or 0) <= 0:
        why = "it is losing money in shadow"
    elif (new.get("avg_r") or 0) <= (old.get("avg_r") or 0):
        why = "it is not beating the live rules in shadow"
    return {"ready": why is None, "why": why, "needed": needed}


def update(cid: int, run_fn=None) -> dict:
    """Run both versions over the days since the approval (call with ``engine._lock`` held)."""
    c = get(cid)
    try:
        out = (run_fn or runner.run)(c["strategy"], [{}, c["change"]], date.fromisoformat(c["from_date"]), date.today(),
                                     lambda m: None)
        for x in out:
            if isinstance(x, Exception):
                raise x
        first = [[r for r in rows if r["first"]] for rows in out]
        _update(cid, live_result=checks.stats(first[0]), challenger_result=checks.stats(first[1]), error=None,
                updated_at=datetime.now().isoformat(sep=" ", timespec="seconds"))
    except Exception as exc:
        _update(cid, error=f"{type(exc).__name__}: {exc}"[:200], updated_at=datetime.now().isoformat(sep=" ", timespec="seconds"))
    c = get(cid)
    if readiness(c)["ready"] and not c["notified"]:
        new, old = c["challenger_result"], c["live_result"]
        try:
            from backend.notifications.telegram import send_message
            send_message(f"🔧 Auto-Tune: {S.STRATEGIES[c['strategy']]['label']}\n\"{c['label']}\" is ready for your decision.\n"
                         f"Shadow since {c['from_date']}: {new['trades']} trades, {new['avg_r']:+.2f}R each\n"
                         f"Live rules, same days: {old.get('trades', 0)} trades, {old.get('avg_r') or 0:+.2f}R each\n"
                         f"Open Auto-Tune to make it live or stop it.")
            _update(cid, notified=1)
        except Exception:      # Telegram off or offline: tried again at the next update
            pass
    return c


def update_all() -> dict:
    """Refresh every shadow version in the background (weekend job and the page's button)."""
    ids = [c["id"] for c in _rows("status = 'shadow'")]
    if not ids:
        return {"status": "ok", "updating": 0}
    if why := engine.busy():
        return {"status": "busy", "reason": why}

    def work():
        with engine._lock:
            for cid in ids:
                update(cid)
    threading.Thread(target=work, daemon=True, name="autotune-shadow").start()
    return {"status": "started", "updating": len(ids)}


# --- pull request --------------------------------------------------------------------------------------

def token() -> str | None:
    return get_setting(TOKEN_SETTING) or os.getenv("AUTOTUNE_GITHUB_TOKEN") or None


def save_token(value: str | None) -> None:
    set_setting(TOKEN_SETTING, (value or "").strip() or None)


def entry(c: dict) -> tuple[str, dict]:
    """(section, entry) for config/tuned.yaml."""
    spec = S.STRATEGIES[c["strategy"]]
    base = {"id": f"t{c['id']}-{date.today():%Y%m%d}", "strategy": spec.get("research_key") or c["strategy"], "note": c["label"]}
    if spec["kind"] == "trend":
        from backend.research.config import strategy
        return "research", {**base, "set": S.research_set(c["change"], strategy(spec["research_key"]))}
    if spec["kind"] == "books":
        return "books", {**base, "set": c["change"]}
    live = dconf.exit_rule_for(spec["block"].split(".")[1]) if any(k.startswith("exit.") for k in c["change"]) else {}
    return "decision_engine", {**base, "set": S.overrides(c["strategy"], c["change"], live)}


HEADER = ("# Changes made live from Auto-Tune (backend/tuned.py explains the format). Each entry arrives as a pull\n"
          "# request. To undo one, delete its entry. Open trades keep the rules they started with.\n")


def new_file(current: str, c: dict) -> str:
    """``tuned.yaml`` with this change added, checked by loading the live rules with it."""
    data = tuned.parse(current)
    section, e = entry(c)
    data[section] = [*data[section], e]
    if section == "decision_engine":
        raw = yaml.safe_load(dconf.DEFAULT_PATH.read_text())
        for x in data[section]:
            raw = tuned.apply(raw, x["set"])
        dconf.DecisionConfig.model_validate(raw)
    text = HEADER + yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    tuned.parse(text)
    return text


def _github(method: str, path: str, body: dict | None = None):
    req = urllib.request.Request(f"https://api.github.com{path}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {token()}", "Accept": "application/vnd.github+json",
                                          "User-Agent": "indian-trading-agent", "X-GitHub-Api-Version": "2022-11-28"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read() or b"{}")


def make_live(cid: int, api=_github) -> str:
    """Open the pull request. The live rules change only when you merge it and run ``sudo ita-update``."""
    c = get(cid)
    if not c:
        raise ValueError("not found")
    state = readiness(c)
    if not state["ready"]:
        raise ValueError(state["why"])
    if not token():
        raise ValueError("no GitHub token saved; add one on the Auto-Tune page first")
    cfg = engine.config()
    repo, base = cfg["github_repo"], cfg["github_base"]
    branch = f"auto-tune/{c['strategy'].replace('_', '-')}-{cid}-{datetime.now():%Y%m%d%H%M%S}"
    try:
        sha = api("GET", f"/repos/{repo}/git/ref/heads/{base}")["object"]["sha"]
        try:
            f = api("GET", f"/repos/{repo}/contents/config/tuned.yaml?ref={base}")
            current, file_sha = base64.b64decode(f["content"]).decode(), f["sha"]
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
            current, file_sha = "", None
        text = new_file(current, c)
        api("POST", f"/repos/{repo}/git/refs", {"ref": f"refs/heads/{branch}", "sha": sha})
        title = f"Auto-Tune: {S.STRATEGIES[c['strategy']]['label']} — {c['label']}"
        api("PUT", f"/repos/{repo}/contents/config/tuned.yaml",
            {"message": title, "content": base64.b64encode(text.encode()).decode(), "branch": branch,
             **({"sha": file_sha} if file_sha else {})})
        url = api("POST", f"/repos/{repo}/pulls", {"title": title, "head": branch, "base": base, "body": body(c)})["html_url"]
    except urllib.error.HTTPError as exc:
        why = {401: "the token is wrong or expired", 403: "the token may not write to this repo",
               404: "the token can't see this repo"}.get(exc.code, "GitHub refused the request")
        raise RuntimeError(f"GitHub said {exc.code}: {why}") from None
    except urllib.error.URLError as exc:
        raise RuntimeError(f"could not reach GitHub: {exc.reason}") from None
    _update(cid, status="pull_request", pr_url=url)
    return url


def body(c: dict) -> str:
    def line(name, s):
        s = s or {}
        if not s.get("trades"):
            return f"| {name} | 0 | – | – | – |"
        return f"| {name} | {s['trades']} | {s['avg_r']:+.3f}R | {s['total_r']:+.1f}R | {s.get('profit_factor') or '–'} |"
    bt = c["backtest"]
    return "\n".join([
        f"**{S.STRATEGIES[c['strategy']]['label']}**: {c['label']}", "", f"Change: `{json.dumps(c['change'])}`", "",
        "After costs, first trades only:", "", "| | Trades | Average | Total | PF |", "|---|---|---|---|---|",
        line("Live rules, before the split", bt["live"]["train"]), line("New version, before the split", bt["challenger"]["train"]),
        line("Live rules, after the split", bt["live"]["test"]), line("New version, after the split", bt["challenger"]["test"]),
        line(f"Live rules, shadow since {c['from_date']}", c["live_result"]),
        line(f"New version, shadow since {c['from_date']}", c["challenger_result"]), "",
        "Merging this and running `sudo ita-update` makes it live. New trades only: open trades keep the rules they "
        "started with. To undo it, delete the entry from `config/tuned.yaml`.", "", "Opened by Auto-Tune after you pressed Make live."])
