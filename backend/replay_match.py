"""Replay vs journal: does the replay find the trades the live scans found? (asked 21 Dec 2026)

Read-only. The replay re-runs **today's** rules over stored bars; the journal holds what the live
scans found at the time, under the rules then in force (``rule_version``). Matching them shows
where the two disagree, before a replay or backtest result is trusted:

* **matched** - same instrument, signal bar, setup and direction in both; entry / stop / target and
  the outcome in R are compared (``same_outcome`` when within ``R_TOLERANCE``);
* **setup differs** - same instrument, bar and direction but another setup name;
* **replay only** - the replay finds a valid signal the journal does not have (scan not run, data
  missing at the time, a rule changed since, or the replay is wrong);
* **journal only** - the journal has a valid signal the replay does not reproduce.

Sources:

* MCX: ``backend.mcx_replay`` with the live rules (``new``), matched to journal segment ``mcx``;
* futures (and any other rule-engine book): a finished rule backtest run on
  ``/rule-backtests`` (``--backtest-run ID``), matched to its journal segment. Stock / index
  futures backtests run on **spot** bars, so their levels sit a basis away from the contract's:
  compare them in %, and expect the outcome to differ a little.

For a backtest run, every **replay only** row also carries ``live_reason``: what the live hourly scan stored about that
stock in that hour (31 Dec 2026: none of a backtest's 15 breakout and pullback signals of 3-14 Dec was in the journal).
A signal whose one lot risks more than the per-trade limit is dropped before the journal, and the backtest has no such
check.

CLI::

    python -m backend.replay_match --since 2026-12-01 [--until 2026-12-19] [--symbol GOLDM]
    python -m backend.replay_match --backtest-run 61 [--since ...] [--list]
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import date

from backend.db import get_db

VALID_DECISIONS = ("shortlisted", "approved", "rejected_panel", "not_selected")   # valid, score >= minimum
TAKEN_DECISIONS = ("shortlisted", "approved")
R_TOLERANCE = 0.10
BACKTEST_SEGMENTS = {"stock_futures_proxy": "stock_futures", "index_futures_proxy": "index_futures"}


def _key(symbol: str, ts: str, setup: str, direction: str) -> tuple:
    return (symbol, str(ts)[:16].replace(" ", "T"), setup, direction)


def journal_records(segment: str, since: str, until: str) -> list[dict]:
    """Valid journal signals of one segment between two signal dates (inclusive)."""
    from backend.journal.store import ensure_journal_table
    ensure_journal_table()
    marks = ", ".join("?" * len(VALID_DECISIONS))
    with get_db() as conn:
        rows = conn.execute(
            f"SELECT id, symbol, signal_ts, signal_date, setup, direction, decision, panel_decision, score, entry, "
            f"stop, target, track_status, exit_reason, pnl_r, rule_version, extra FROM trade_journal "
            f"WHERE segment = ? AND signal_date BETWEEN ? AND ? AND decision IN ({marks}) ORDER BY signal_ts",
            (segment, since, until, *VALID_DECISIONS)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            extra = json.loads(d.pop("extra") or "{}")
        except ValueError:
            extra = {}
        d["vol_ratio"] = extra.get("vol_ratio")
        d["taken"] = d["decision"] in TAKEN_DECISIONS
        out.append(d)
    return out


def _pct(a, b) -> float | None:
    try:
        return round(100 * (float(a) - float(b)) / float(b), 3) if b else None
    except (TypeError, ValueError):
        return None


def _closed_r(row: dict, field: str = "pnl_r") -> float | None:
    v = row.get(field)
    return None if v is None else round(float(v), 3)


def match(replay_rows: list[dict], journal_rows: list[dict]) -> dict:
    """Pair replay signals with journal records. Replay rows need symbol, signal_ts, setup, direction,
    entry, stop, target and optionally ``taken`` / ``pnl_r`` / ``vol_ratio`` / ``result``."""
    rep = {}
    for r in replay_rows:
        rep.setdefault(_key(r["symbol"], r["signal_ts"], r["setup"], r["direction"]), r)
    jou = {_key(j["symbol"], j["signal_ts"], j["setup"], j["direction"]): j for j in journal_rows}
    matched, setup_differs, replay_only, journal_only = [], [], [], []
    loose_rep = {}
    for k, r in rep.items():
        loose_rep.setdefault((k[0], k[1], k[3]), []).append(k)
    used = set()
    for k, j in jou.items():
        r = rep.get(k)
        if r is None:
            others = [x for x in loose_rep.get((k[0], k[1], k[3]), []) if x not in used and x not in jou]
            if others:
                used.add(others[0])
                r2 = rep[others[0]]
                setup_differs.append({"symbol": k[0], "signal_ts": k[1], "direction": k[3],
                                      "journal_setup": k[2], "replay_setup": others[0][2],
                                      "journal_decision": j["decision"], "journal_r": _closed_r(j),
                                      "replay_r": _closed_r(r2)})
            else:
                journal_only.append({**{f: j.get(f) for f in ("id", "symbol", "signal_ts", "setup", "direction",
                                                              "decision", "score", "entry", "stop", "target",
                                                              "pnl_r", "rule_version", "vol_ratio")}})
            continue
        used.add(k)
        jr, rr = _closed_r(j), _closed_r(r)
        matched.append({
            "symbol": k[0], "signal_ts": k[1], "setup": k[2], "direction": k[3],
            "journal_id": j["id"], "journal_decision": j["decision"], "journal_taken": j["taken"],
            "replay_taken": bool(r.get("taken")), "replay_result": r.get("result"),
            "entry_diff_pct": _pct(r.get("entry"), j.get("entry")),
            "stop_diff_pct": _pct(r.get("stop"), j.get("stop")),
            "target_diff_pct": _pct(r.get("target"), j.get("target")),
            "journal_r": jr, "replay_r": rr,
            "r_diff": None if jr is None or rr is None else round(rr - jr, 3),
            "same_outcome": None if jr is None or rr is None else abs(rr - jr) <= R_TOLERANCE,
            "vol_ratio": r.get("vol_ratio") if r.get("vol_ratio") is not None else j.get("vol_ratio"),
            "rule_version": j.get("rule_version")})
    for k, r in rep.items():
        if k not in used and k not in jou:
            replay_only.append({f: r.get(f) for f in ("symbol", "signal_ts", "setup", "direction", "entry", "stop",
                                                      "target", "score", "taken", "pnl_r", "vol_ratio", "result")})
    return {"matched": matched, "setup_differs": setup_differs, "replay_only": replay_only,
            "journal_only": journal_only, "summary": _summary(matched, setup_differs, replay_only, journal_only)}


def live_reasons(rows: list[dict], scan: str = "fno_1h") -> list[str]:
    """Per backtest signal: why the live scan of that hour did not take it, from its stored rows. Reads only."""
    from backend.live_funnel import parts
    from backend.signals.setups import setup_display
    with get_db() as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if not {"scan_runs", "scan_candidates"} <= tables:
            return ["no live scans stored"] * len(rows)
        runs: dict[str, list[int]] = {}
        for day in sorted({r["signal_ts"][:10] for r in rows}):
            for run in conn.execute("SELECT id, detail FROM scan_runs WHERE segment = ? AND signal_date = ? AND status = 'ok' "
                                    "ORDER BY id", (scan, day)):
                try:
                    bar = (json.loads(run["detail"] or "{}") or {}).get("signal_bar")
                except ValueError:
                    bar = None
                if bar:
                    runs.setdefault(str(bar)[:16], []).append(run["id"])
        out = []
        for r in rows:
            ids = runs.get(str(r["signal_ts"])[:16].replace(" ", "T"))
            if not ids:
                out.append("no completed live scan for this hour")
                continue
            stored = conn.execute("SELECT setup, direction, valid, reject_reason FROM scan_candidates WHERE symbol = ? AND run_id IN "
                                  f"({', '.join('?' * len(ids))}) ORDER BY run_id DESC, id", (r["symbol"], *ids)).fetchall()
            out.append(_reason_for(r, stored, f"{r['direction']} {setup_display(r['setup'], r['direction'])}: ", parts))
    return out


def _reason_for(r: dict, stored: list, label: str, parts) -> str:
    if not stored:
        return "stock not in that live scan"
    same = next((s for s in stored if s["setup"] == r["setup"] and s["direction"] == r["direction"]), None)
    if same:
        return same["reject_reason"] or "the live scan found it too, but the journal has no record"
    whole = [s["reject_reason"] or "" for s in stored if not s["setup"]]
    if not whole:       # another setup was followed that hour: the scan keeps no reasons for the rest
        return "live followed another setup (" + ", ".join(sorted({f"{s['direction']} {s['setup']}" for s in stored})) + ")"
    for text in whole:
        if label in text:
            return parts(text[text.index(label):])[0][1]
        if text and all(name is None for name, _ in parts(text)):
            return text                                  # the whole contract was left out (data, ban, quote)
    return "the live scan did not see this setup on the future's own prices"


def _summary(matched, setup_differs, replay_only, journal_only) -> dict:
    both = [m for m in matched if m["same_outcome"] is not None]
    taken_both = [m for m in matched if m["journal_taken"] and m["replay_taken"]]
    total = len(matched) + len(setup_differs) + len(journal_only)
    return {
        "journal_signals": total, "replay_signals": len(matched) + len(setup_differs) + len(replay_only),
        "matched": len(matched), "setup_differs": len(setup_differs),
        "replay_only": len(replay_only), "journal_only": len(journal_only),
        "match_rate_pct": round(100 * len(matched) / total) if total else None,
        "closed_in_both": len(both), "same_outcome": sum(1 for m in both if m["same_outcome"]),
        "taken_in_both": len(taken_both),
        "journal_r_matched": round(sum(m["journal_r"] for m in both), 2) if both else 0.0,
        "replay_r_matched": round(sum(m["replay_r"] for m in both), 2) if both else 0.0,
        "replay_only_r": round(sum(r["pnl_r"] for r in replay_only if r.get("pnl_r") is not None), 2),
        "journal_only_r": round(sum(j["pnl_r"] for j in journal_only if j.get("pnl_r") is not None), 2),
        "journal_only_by_rule_version": dict(Counter(j.get("rule_version") or "?" for j in journal_only)),
        "replay_only_by_setup": dict(Counter(f"{r['direction']} {r['setup']}" for r in replay_only)),
        "journal_only_by_setup": dict(Counter(f"{j['direction']} {j['setup']}" for j in journal_only)),
    }


def mcx_report(since: date, until: date | None = None, symbols=None, today: date | None = None) -> dict:
    """The MCX replay with today's live rules against journal segment ``mcx``."""
    from backend import mcx_replay
    until = until or today or date.today()
    res = mcx_replay.replay(since, symbols, today=today, rule_sets=("new",))
    rows = [r for r in res["signals"] if r["rule_set"] == "new" and since.isoformat() <= r["signal_ts"][:10]
            <= until.isoformat()]
    journal = journal_records("mcx", since.isoformat(), until.isoformat())
    if symbols:
        journal = [j for j in journal if j["symbol"] in symbols]
    out = match(rows, journal)
    out.update(source="mcx_replay (live rules today)", segment="mcx", since=since.isoformat(),
               until=until.isoformat(), notes=res.get("notes", []))
    return out


def backtest_report(run_id: int, since: date | None = None, until: date | None = None) -> dict:
    """A stored rule backtest run (futures proxies or any rule-engine segment) against its journal segment."""
    from backend.backtest import engine
    run = engine.get_run(run_id, with_trades=True)
    if not run:
        raise ValueError(f"backtest run {run_id} not found")
    if run.get("status") != "done":
        raise ValueError(f"backtest run {run_id} is {run.get('status')}, not finished")
    segment = BACKTEST_SEGMENTS.get(run["segment"], run["segment"])
    trades = [t for t in run.get("trades") or [] if t.get("decision") == "passed" and not t.get("shadow_setup")]
    start = since or date.fromisoformat(str(run.get("start_date"))[:10])
    end = until or date.fromisoformat(str(run.get("end_date"))[:10])
    rows = [{**t, "taken": bool(t.get("shortlisted"))} for t in trades
            if start.isoformat() <= t["signal_ts"][:10] <= end.isoformat()]
    out = match(rows, journal_records(segment, start.isoformat(), end.isoformat()))
    if run["segment"] in BACKTEST_SEGMENTS:
        from backend.live_funnel import kind
        for r, why in zip(out["replay_only"], live_reasons(out["replay_only"])):
            r["live_reason"] = why
        out["summary"]["replay_only_by_live_reason"] = dict(Counter(
            why if why.startswith(("no completed", "no live scans", "stock not", "live followed", "the live scan")) else kind(why)
            for why in (r["live_reason"] for r in out["replay_only"])).most_common())
    out.update(source=f"rule backtest #{run_id} ({run['segment']}, rule set {run.get('rule_set')})",
               segment=segment, since=start.isoformat(), until=end.isoformat(),
               notes=["futures proxies run on spot bars: levels differ by the basis"]
               if run["segment"] in BACKTEST_SEGMENTS else [])
    return out


def _print(rep: dict, show_list: bool) -> None:
    s = rep["summary"]
    print(f"{rep['source']} vs journal '{rep['segment']}', {rep['since']} → {rep['until']}")
    for n in rep.get("notes") or []:
        print(f"  note: {n}")
    print(f"  journal signals {s['journal_signals']} · replay signals {s['replay_signals']} · matched {s['matched']}"
          f" ({s['match_rate_pct']}% of the journal) · setup differs {s['setup_differs']}")
    print(f"  closed in both {s['closed_in_both']}: same outcome {s['same_outcome']} · "
          f"journal {s['journal_r_matched']:+.2f}R vs replay {s['replay_r_matched']:+.2f}R")
    print(f"  replay only {s['replay_only']} ({s['replay_only_r']:+.2f}R) by setup: {s['replay_only_by_setup']}")
    if s.get("replay_only_by_live_reason"):
        print("  why the live scan did not take them: " +
              ", ".join(f"{k} {n}" for k, n in s["replay_only_by_live_reason"].items()))
    print(f"  journal only {s['journal_only']} ({s['journal_only_r']:+.2f}R) by setup: {s['journal_only_by_setup']}")
    print(f"  journal only by rule version: {s['journal_only_by_rule_version']}")
    if not show_list:
        return
    for m in rep["matched"]:
        print(f"MATCH   {m['signal_ts']} {m['symbol']:<12} {m['direction']:<5} {m['setup']:<16} "
              f"journal {m['journal_decision']:<13} {m['journal_r']} R · replay {m['replay_r']} R · "
              f"entry {m['entry_diff_pct']}% stop {m['stop_diff_pct']}% · vol {m['vol_ratio']}x")
    for m in rep["setup_differs"]:
        print(f"SETUP   {m['signal_ts']} {m['symbol']:<12} {m['direction']:<5} journal {m['journal_setup']} "
              f"vs replay {m['replay_setup']}")
    for r in rep["replay_only"]:
        print(f"REPLAY  {r['signal_ts']} {r['symbol']:<12} {r['direction']:<5} {r['setup']:<16} score {r['score']} "
              f"vol {r.get('vol_ratio')}x · {r.get('result') or r.get('pnl_r')}"
              + (f" · live: {r['live_reason']}" if r.get("live_reason") else ""))
    for j in rep["journal_only"]:
        print(f"JOURNAL {j['signal_ts']} {j['symbol']:<12} {j['direction']:<5} {j['setup']:<16} {j['decision']:<13} "
              f"score {j['score']} · {j['pnl_r']} R · rules {j['rule_version']}")


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--since", help="first signal date (MCX default: 30 days ago)")
    p.add_argument("--until", help="last signal date (default: today / the run's end)")
    p.add_argument("--symbol", action="append", help="MCX underlying (repeatable)")
    p.add_argument("--backtest-run", type=int, help="a finished rule backtest run id (futures and other books)")
    p.add_argument("--list", action="store_true", help="list every row")
    a = p.parse_args(argv)
    since = date.fromisoformat(a.since) if a.since else None
    until = date.fromisoformat(a.until) if a.until else None
    if a.backtest_run:
        rep = backtest_report(a.backtest_run, since, until)
    else:
        from datetime import timedelta
        rep = mcx_report(since or date.today() - timedelta(days=30), until, a.symbol)
    _print(rep, a.list)


if __name__ == "__main__":
    main()
