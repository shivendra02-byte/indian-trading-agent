"""One trade, one outcome (3 Dec 2026).

Two setups can fire on the same bar with identical entry/stop/target (RADICO 30 Nov 2026:
pullback and breakout). Both rows are journaled and shadow-tracked, so the same price path
closes twice. Learning statistics and the win-probability model must count it once.
"""
from __future__ import annotations

from typing import Iterable

# Keep the row that went furthest through the pipeline (the one actually reviewed/alerted).
DECISION_RANK = {"approved": 0, "rejected_panel": 1, "shortlisted": 2, "not_selected": 3,
                 "below_score": 4, "near_miss": 5, "soft_rejected": 6}


def _rank(r: dict) -> tuple:
    """A trade you were told about first (31 Dec 2026: a CRUDEOILM short alerted as a 10-bar breakdown was dropped for
    its equally ranked twin, so a winner you were alerted on went missing), then the decision."""
    panel = r.get("panel")
    told = r.get("decision") == "approved" or (isinstance(panel, dict) and panel.get("alert") == "sent")
    return (not told, DECISION_RANK.get(r.get("decision"), 9))


def trade_key(r: dict) -> tuple:
    """Same book, symbol, signal bar, direction and levels = the same trade."""
    return (r.get("segment"), r.get("symbol"), r.get("signal_ts") or r.get("signal_date"),
            r.get("direction"), r.get("entry"), r.get("stop"), r.get("target"))


def dedupe_same_trade(records: Iterable[dict]) -> list[dict]:
    """Records with one ``trade_key`` collapsed to the one you were told about, else the best-ranked decision;
    order kept."""
    best: dict[tuple, dict] = {}
    order: list[tuple] = []
    for r in records:
        k = trade_key(r)
        if k not in best:
            best[k] = r
            order.append(k)
        elif _rank(r) < _rank(best[k]):
            best[k] = r
    return [best[k] for k in order]


def mark_repeats(records: Iterable[dict]) -> list[dict]:
    """``repeat_of`` = the id of an earlier listed record of the same book, symbol, setup and direction that
    was still waiting or open when this one signalled (30 Dec 2026: a 10-bar breakdown signals again on
    every new low). For the journal page only: every record is kept and tracked, no statistic reads it.
    A signal you were told about, or marked Taken / skipped, is never a repeat."""
    rows = list(records)
    first: dict[tuple, list[dict]] = {}
    marks: dict[int, int] = {}
    for r in sorted(rows, key=lambda x: (x["signal_ts"], x["id"])):
        running = first.setdefault((r["segment"], r["symbol"], r["setup"], r["direction"]), [])
        told = (r["decision"] in ("approved", "shortlisted") or r.get("user_action")
                or (r.get("panel") or {}).get("alert") == "sent")
        same = None if told else next(
            (x for x in running if x["signal_ts"] < r["signal_ts"] and x["track_status"] != "no_fill"
             and (x["track_status"] in ("pending", "open") or (x.get("exit_ts") or "") > r["signal_ts"])), None)
        if same:
            marks[r["id"]] = same["id"]
        else:
            running.append(r)
    return [{**r, "repeat_of": marks.get(r["id"])} for r in rows]
