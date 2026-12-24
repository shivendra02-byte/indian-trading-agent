"""Read-only "why no trade?" report for the scans (asked 4 Dec 2026).

Run on the server, paste the output:

    python -m backend.diag_scans --days 7
    python -m backend.diag_scans --days 7 --books cash_reversal,vcp

For each scan segment over the last ``--days`` days: how many runs ran (and their statuses or
errors), candidates checked, valid, shortlisted, and the top rejection reasons (numbers
stripped so similar reasons group). Then the journal records each book made in the period, by
decision and AI panel verdict. It only reads the database: no scan is run, nothing is written,
no keys or settings are printed.
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from datetime import date, timedelta

from backend.db import get_db

DEFAULT_SEGMENTS = ("winner_dip", "lowvol_mom", "sector_leaders", "triangle", "high52", "fhm_nse", "fhm_mcx", "cash_swing", "cash_reversal", "vcp", "fno_1h", "mcx_1h", "fno_orb", "nr7_daily", "nr7_1h",
                    "nifty_opt_5m")


def reason_key(reason: str | None) -> str:
    text = re.sub(r"\([^)]*\)", "", reason or "no reason recorded")
    text = re.sub(r"[-+]?\d+(\.\d+)?", "N", text)
    return re.sub(r"\s+", " ", text).strip()[:110]


def _tables(conn) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def report(days: int = 7, books: list[str] | None = None, top: int = 8, today: date | None = None) -> str:
    today = today or date.today()
    since = (today - timedelta(days=days - 1)).isoformat()
    out = [f"Scan report {since} to {today.isoformat()} (read-only)"]
    with get_db() as conn:
        tables = _tables(conn)
        if "scan_runs" not in tables:
            return "\n".join(out + ["No scan_runs table yet: no scan has run on this database."])
        segs = books or sorted({r[0] for r in conn.execute(
            "SELECT DISTINCT segment FROM scan_runs WHERE signal_date >= ?", (since,))} | set(DEFAULT_SEGMENTS))
        for seg in segs:
            runs = conn.execute("SELECT id, signal_date, status, detail FROM scan_runs WHERE segment = ? "
                                "AND signal_date >= ? ORDER BY id", (seg, since)).fetchall()
            out.append("")
            out.append(f"== {seg} ==")
            if not runs:
                out.append("  no runs in the period (not scheduled, switched off, paused, or another segment name)")
                continue
            st = Counter(r["status"] for r in runs)
            days_run = sorted({r["signal_date"] for r in runs})
            out.append(f"  runs: {len(runs)} on {len(days_run)} day(s) ({', '.join(days_run)}); "
                       f"status: {dict(st)}")
            other = [r for r in runs if r["status"] != "ok"]
            reasons = Counter()
            for r in other:
                try:
                    d = json.loads(r["detail"] or "{}")
                except ValueError:
                    d = {}
                reasons[reason_key(d.get("reason") or d.get("error") or r["status"])] += 1
            for text, n in reasons.most_common(top):
                out.append(f"  not ok x{n}: {text}")
            ids = [r["id"] for r in runs]
            marks = ",".join("?" * len(ids))
            cands = conn.execute(f"SELECT symbol, setup, direction, valid, shortlisted, reject_reason FROM "
                                 f"scan_candidates WHERE run_id IN ({marks})", ids).fetchall()
            n_valid = sum(1 for c in cands if c["valid"])
            n_short = sum(1 for c in cands if c["shortlisted"])
            symbols = len({c["symbol"] for c in cands})
            out.append(f"  candidates: {len(cands)} rows on {symbols} instruments; valid {n_valid}; shortlisted {n_short}")
            by_setup = Counter(f"{c['setup'] or '?'} {c['direction'] or ''}".strip() for c in cands)
            if by_setup:
                out.append("  checked by setup: " + ", ".join(f"{k} {v}" for k, v in by_setup.most_common(10)))
            rej = Counter()
            for c in cands:
                if c["valid"]:
                    continue
                first = (c["reject_reason"] or "").split(" | ")[0].split("; ")[0]
                rej[reason_key(first)] += 1
            for text, n in rej.most_common(top):
                out.append(f"  rejected x{n}: {text}")
            for c in [c for c in cands if c["shortlisted"]][:10]:
                out.append(f"  shortlisted: {c['symbol']} {c['setup']} {c['direction']}")
        if "trade_journal" in tables:
            out.append("")
            out.append("== journal records made in the period ==")
            rows = conn.execute("SELECT segment, setup, decision, panel, panel_decision FROM trade_journal WHERE "
                                "substr(signal_ts, 1, 10) >= ?", (since,)).fetchall()
            if not rows:
                out.append("  none")
            groups: Counter = Counter()
            for r in rows:
                try:
                    panel = json.loads(r["panel"] or "{}") if isinstance(r["panel"], str) else (r["panel"] or {})
                except ValueError:
                    panel = {}
                verdict = r["panel_decision"] or panel.get("decision") or panel.get("status") or "-"
                if books and r["segment"] not in books and r["setup"] not in books:
                    continue
                groups[(r["segment"], r["setup"], r["decision"], verdict)] += 1
            for (seg, setup, decision, verdict), n in sorted(groups.items()):
                out.append(f"  {seg} / {setup}: {decision} (AI: {verdict}) x{n}")
    return "\n".join(out)


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description="Read-only scan report: why no trade?")
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--books", default="", help="comma-separated scan segments, e.g. cash_reversal,vcp")
    p.add_argument("--top", type=int, default=8, help="rejection reasons shown per segment")
    a = p.parse_args(argv)
    books = [b.strip() for b in a.books.split(",") if b.strip()] or None
    print(report(max(1, a.days), books, a.top))


if __name__ == "__main__":
    main()
