"""Your trades vs the system (7 Dec 2026): why did the scans not give the trade you took?

For each of your own futures trades (``my_trades``) entered in a period, look at what the system
saw on that underlying in the hours before your entry:

* ``signalled`` — a journal record on the same symbol and direction (with its decision: approved,
  shortlisted, near_miss, soft_rejected …);
* ``rejected`` — the hourly scans checked the symbol but every same-direction setup failed; the
  distinct reasons are listed (numbers kept, so the AI can see how far off each check was);
* ``not_scanned`` — no hourly scan looked at the symbol in the window (SENSEX, copper, zinc,
  a scan that didn't run, or an instrument outside the universe).

The weekly post-mortem puts this in front of the AI review, so a rule that keeps missing the
trades you take by hand shows up as a proposed experiment. Read-only; never changes a rule.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta

from backend.db import get_db

LOOKBACK_HOURS = 4          # scans before your entry that could have given the trade
AFTER_MINUTES = 15          # a scan that finished just after you entered still counts
MAX_REASONS = 6
SCAN_SEGMENTS = {"NFO": ("fno_1h", "fno_orb", "nr7_1h"), "BFO": ("fno_1h",), "MCX": ("mcx_1h",)}


def _parse(ts: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(str(ts)[:19]) if ts else None
    except ValueError:
        return None


def _result_r(t: dict) -> float | None:
    for k in ("realised_r", "open_r"):
        if t.get(k) is not None:
            return round(float(t[k]), 2)
    return None


def system_view(conn, symbol: str, exchange: str, direction: str, entry: datetime) -> dict:
    """What the scans and the journal show for one of your trades."""
    start = (entry - timedelta(hours=LOOKBACK_HOURS)).isoformat(timespec="seconds")
    end = (entry + timedelta(minutes=AFTER_MINUTES)).isoformat(timespec="seconds")
    try:
        recs = conn.execute(
            "SELECT setup, direction, decision, panel_decision, reject_reason, score, signal_ts FROM trade_journal "
            "WHERE symbol = ? AND direction = ? AND signal_ts BETWEEN ? AND ? ORDER BY signal_ts DESC",
            (symbol, direction, start, end)).fetchall()
    except Exception:   # journal table not created yet
        recs = []
    if recs:
        r = recs[0]
        return {"verdict": "signalled", "decision": r["decision"], "setup": r["setup"], "score": r["score"],
                "signal_ts": r["signal_ts"], "reason": r["reject_reason"]}
    segs = SCAN_SEGMENTS.get(exchange.upper(), ())
    rows = []
    if segs:
        try:
            rows = conn.execute(
                f"SELECT c.setup, c.direction, c.valid, c.reject_reason, r.started_at FROM scan_candidates c "
                f"JOIN scan_runs r ON r.id = c.run_id WHERE c.symbol = ? "
                f"AND c.segment IN ({', '.join('?' * len(segs))}) AND r.started_at BETWEEN ? AND ? "
                f"ORDER BY r.started_at DESC", (symbol, *segs, start, end)).fetchall()
        except Exception:
            rows = []
    if not rows:
        return {"verdict": "not_scanned",
                "reason": f"no {exchange} hourly scan checked {symbol} in the {LOOKBACK_HOURS} h before your entry"}
    reasons: list[str] = []
    for c in rows:
        if c["direction"] not in (direction, None):
            continue
        why = c["reject_reason"] or ("valid" if c["valid"] else "")
        label = f"{c['setup']}: {why}" if c["setup"] else why
        # an instrument-level row lists every candidate as "long pullback: …; short breakout: …"
        other = "short " if direction == "long" else "long "
        for part in [p.strip() for p in str(label).split("; ") if p.strip()]:
            if part.startswith(other) or part in reasons:
                continue
            if part not in reasons:
                reasons.append(part)
    return {"verdict": "rejected", "scans_checked": len({c["started_at"] for c in rows}),
            "reasons": reasons[:MAX_REASONS] or ["no same-direction setup found"]}


def your_trades_vs_system(start: date, end: date) -> dict:
    """Your trades entered between ``start`` and ``end`` with the system's view of each."""
    try:
        with get_db() as conn:
            trades = [dict(r) for r in conn.execute(
                "SELECT * FROM my_trades WHERE substr(entry_time, 1, 10) BETWEEN ? AND ? ORDER BY entry_time",
                (start.isoformat(), end.isoformat())).fetchall()]
            out = []
            for t in trades:
                entry = _parse(t.get("entry_time"))
                if entry is None:
                    continue
                view = system_view(conn, t["symbol"], t["exchange"], t["direction"], entry)
                out.append({"symbol": t["symbol"], "contract": t.get("contract"), "exchange": t["exchange"],
                            "direction": t["direction"], "entry_time": t["entry_time"], "status": t.get("status"),
                            "result_r": _result_r(t), "note": t.get("note"), **view})
    except Exception as exc:   # my_trades table missing on a fresh install: nothing to compare
        return {"trades": [], "summary": {}, "error": f"{type(exc).__name__}"[:80]}
    summary: dict[str, dict] = {}
    for row in out:
        s = summary.setdefault(row["verdict"], {"n": 0, "total_r": 0.0, "with_result": 0})
        s["n"] += 1
        if row["result_r"] is not None:
            s["total_r"] = round(s["total_r"] + row["result_r"], 2)
            s["with_result"] += 1
    return {"trades": out, "summary": summary}


__all__ = ["your_trades_vs_system", "system_view", "json"]
