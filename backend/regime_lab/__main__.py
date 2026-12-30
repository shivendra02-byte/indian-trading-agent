"""python -m backend.regime_lab [--no-backtests] [--db PATH] [--out DIR]"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path

from backend.db import get_db_path
from backend.regime_lab import collect, report
from backend.regime_lab.reader import Reader

FLAT = ("source", "group", "id", "symbol", "setup", "direction", "signal_ts", "decision_ts", "decision", "eligible", "passed", "recorded", "rebuilt",
        "match", "exact_rules", "era", "label_2h", "legacy", "missing", "r_net")


def save(out: Path, rows: list[dict], summary: dict, when: str) -> None:
    """The report's own database: this run's labels, and one summary line per run."""
    with sqlite3.connect(out / "regime_research.db") as conn:
        conn.execute("DROP TABLE IF EXISTS labels")
        conn.execute(f"CREATE TABLE labels ({', '.join(f'[{k}]' for k in FLAT)}, gate TEXT, own TEXT, market TEXT)")
        conn.executemany(f"INSERT INTO labels VALUES ({', '.join('?' * (len(FLAT) + 3))})",
                         [(*(r.get(k) for k in FLAT), *(json.dumps(r[k]) for k in ("gate", "own", "market"))) for r in rows])
        conn.execute("CREATE TABLE IF NOT EXISTS runs (made_at TEXT, signals INTEGER, summary TEXT)")
        conn.execute("INSERT INTO runs VALUES (?, ?, ?)", (when, len(rows), json.dumps(summary)))
    conn.close()
    with open(out / "mismatches.csv", "w", newline="") as f:
        w = csv.DictWriter(f, FLAT, extrasaction="ignore")
        w.writeheader()
        w.writerows(r for r in rows if r["match"] is False)


def run(db: str | Path, out: str | Path, backtests: bool = True, say=print) -> Path:
    out = Path(out)
    reader = Reader(db)
    try:
        if out.resolve() / "regime_research.db" == Path(db).resolve():
            raise ValueError("the report can't write to the app's database")
        b = collect.Builder(reader)
        rows = collect.journal_rows(b)
        say(f"journal: {len(rows)} signals")
        rows += collect.spread_rows(b)
        runs: list[dict] = []
        if backtests:
            say("backtests: labelling (the slow part) ...")
            more, runs = collect.backtest_rows(b)
            rows += more
        say(f"{len(rows)} signals labelled")
        history, old = collect.label_history(b), collect.old_experiments(reader)
    finally:
        reader.close()
    when = datetime.now().strftime("%Y-%m-%d %H:%M")
    doc, summary = report.build(rows, runs, history, old, when)
    out.mkdir(parents=True, exist_ok=True)
    save(out, rows, summary, when)
    (out / "regime-report.md").write_text(doc.markdown(), encoding="utf-8")
    (out / "regime-report.html").write_text(doc.html(), encoding="utf-8")
    return out


def main() -> None:
    p = argparse.ArgumentParser(prog="python -m backend.regime_lab", description="Regime research report (read-only on the app's database)")
    p.add_argument("--db", default=get_db_path(), help="the app's database (opened read-only)")
    p.add_argument("--out", default=None, help="folder for the report (default: regime_research next to the database)")
    p.add_argument("--no-backtests", action="store_true", help="journal and spreads only (faster)")
    a = p.parse_args()
    out = run(a.db, a.out or Path(os.path.dirname(os.path.abspath(a.db))) / "regime_research", not a.no_backtests)
    print(f"Report: {out / 'regime-report.html'}")


if __name__ == "__main__":
    main()
