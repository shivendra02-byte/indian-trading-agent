"""Shortlist selection shared by every scan: one open trade per instrument.

A position "book" is (journal segment, symbol): stock futures from the hourly scan
and from ORB share the ``stock_futures`` book, cash swing and cup & handle each
have their own. A symbol is busy while a shortlisted or approved record of that
book is still pending (entry window) or open **and you were told about it** (2 Dec 2026): AI-approved,
a Telegram alert went out (rules only), or still waiting for its AI review inside its entry window.
A shortlisted record that was never reviewed or alerted (``not_sent``: lower score in the scan,
used-up AI budget, a portfolio limit) no longer blocks — on 22 Nov–2 Dec five MCX signals were
skipped as "already in a trade" behind such records. Busy symbols are not shortlisted:
the candidate stays valid, is journaled as ``not_selected`` with the reason, and is
shadow-tracked like any other. Within one scan a symbol is shortlisted once.
Switch: ``global.limits.one_open_trade_per_instrument``.

Add after breakeven (7 Dec 2026, ``instruments.<book>.add_after_breakeven``; live on MCX): a record
whose managed stop has already moved to its fill or beyond (``extra.stop_now.state`` breakeven or
trailing) no longer blocks its symbol, so a second trade can open while the first can't lose. The
commodity's open risk stays one trade's worth. In the replay the same rule uses the simulator's
``risk_free_ts``.

Second trade at half size (10 Dec 2026, ``instruments.<book>.second_trade: {enabled, size_mult}``; live on
MCX): a symbol with exactly one blocking record may take one more trade before the first reaches
breakeven, sized at ``size_mult`` (0.5) of the normal risk. The scan works out the half-size lots
(``second_trade_lots``); a row that can't be traded at half size (under one lot) stays skipped.
Never more than two open trades per symbol.
"""

from __future__ import annotations

from datetime import datetime
from typing import Callable, Iterable

from backend.decision.config import get_config
from backend.journal.store import ensure_journal_table
from backend.signals.setups import stage
from backend.db import get_db

POSITION_DECISIONS = ("shortlisted", "approved")
LIVE_STATUSES = ("pending", "open")


def add_after_breakeven(segment: str) -> bool:
    """Per-book switch (instrument extra ``add_after_breakeven``)."""
    inst = get_config().instruments.get(segment)
    return bool(inst is not None and (inst.model_extra or {}).get("add_after_breakeven"))


def is_risk_free(row) -> bool:
    """The record's managed stop is at its fill or beyond (stop_now state breakeven / trailing)."""
    import json
    try:
        extra = json.loads(row["extra"]) if isinstance(row["extra"], str) else (row["extra"] or {})
    except (TypeError, ValueError, KeyError, IndexError):
        return False
    state = ((extra or {}).get("stop_now") or {}).get("state")
    return state in ("breakeven", "trailing")


def second_trade(segment: str) -> dict | None:
    """``instruments.<segment>.second_trade`` when enabled: {"enabled": True, "size_mult": x}."""
    inst = get_config().instruments.get(segment)
    cfg = (inst.model_extra or {}).get("second_trade") if inst is not None else None
    if not cfg or not cfg.get("enabled"):
        return None
    return {"enabled": True, "size_mult": float(cfg.get("size_mult", 0.5))}


def _blocks(row, now_iso: str) -> bool:
    """A record you were told about, or one still waiting for its review in its entry window."""
    import json
    if add_after_breakeven(row["segment"]) and is_risk_free(row):
        return False
    if row["decision"] == "approved":
        return True
    try:
        panel = json.loads(row["panel"]) if row["panel"] else {}
    except (TypeError, ValueError):
        panel = {}
    if (panel or {}).get("alert") == "sent":
        return True
    return not row["panel_decision"] and str(row["fill_until"] or "") > now_iso


def open_positions(segments: Iterable[str], live_only: bool = False, now: datetime | None = None
                   ) -> set[tuple[str, str]]:
    """See ``open_counts``: the (segment, symbol) pairs with at least one blocking record."""
    return set(open_counts(segments, live_only, now))


def open_counts(segments: Iterable[str], live_only: bool = False, now: datetime | None = None
                ) -> dict[tuple[str, str], int]:
    """(segment, symbol) pairs with a shortlisted/approved record still pending or open that
    blocks the symbol (``_blocks``: approved, alerted, or awaiting its review — 2 Dec 2026).
    ``live_only`` (25 Nov 2026): ignore records of shadow strategies/setups (e.g. ORB, the NSE
    trend pullback) — they are only tracked and must not block a live setup on the same symbol."""
    segments = tuple(segments)
    if not segments:
        return set()
    ensure_journal_table()
    q = (f"SELECT segment, symbol, setup, decision, panel, panel_decision, fill_until, extra FROM trade_journal "
         f"WHERE segment IN ({', '.join('?' * len(segments))}) "
         f"AND decision IN ({', '.join('?' * len(POSITION_DECISIONS))}) "
         f"AND track_status IN ({', '.join('?' * len(LIVE_STATUSES))})")
    with get_db() as conn:
        rows = conn.execute(q, (*segments, *POSITION_DECISIONS, *LIVE_STATUSES)).fetchall()
    g = get_config().global_
    now_iso = (now or datetime.now()).isoformat(timespec="seconds")
    counts: dict[tuple[str, str], int] = {}
    for r in rows:
        if _blocks(r, now_iso) and not (live_only and g.is_shadow(r["segment"], r["setup"])):
            key = (r["segment"], r["symbol"])
            counts[key] = counts.get(key, 0) + 1
    return counts


def choose_shortlist(ranked: list[dict], limit: int | None, segment_of: Callable[[dict], str],
                     busy: set[tuple[str, str]] | dict[tuple[str, str], int] | None = None) -> list[dict]:
    """Mark ``shortlisted`` on the best ``limit`` rows of ``ranked`` (already sorted
    best first; None = no limit), skipping symbols already in a trade and repeats of
    a symbol within this scan. Skipped rows get a ``selection`` stage and a reason.
    ``busy`` may be a count per symbol (``open_counts``): with the book's ``second_trade`` on, a
    symbol with one open trade takes one more if the row carries ``second_trade_lots`` ≥ 1
    (marked ``second_trade``; the caller resizes it)."""
    enabled = get_config().global_.limits.one_open_trade_per_instrument
    if busy is None:
        busy = open_positions({segment_of(r) for r in ranked}) if enabled else set()
    chosen: list[dict] = []
    picked: set[tuple[str, str]] = set()
    for r in ranked:
        key = (segment_of(r), r["symbol"])
        if limit is not None and len(chosen) >= limit:
            break
        if enabled and key in busy:
            n_open = busy.get(key, 1) if isinstance(busy, dict) else 1
            if (n_open == 1 and key not in picked and second_trade(key[0])
                    and (r.get("second_trade_lots") or 0) >= 1):
                r["shortlisted"] = True
                r["second_trade"] = True
                picked.add(key)
                chosen.append(r)
                continue
            why = f"already in a trade on {r['symbol']}"
            if n_open == 1 and second_trade(key[0]):
                why += " (a second trade at half size would be under one lot)"
            _skip(r, why)
            continue
        if enabled and key in picked:
            _skip(r, f"another setup on {r['symbol']} ranked higher in this scan")
            continue
        r["shortlisted"] = True
        picked.add(key)
        chosen.append(r)
    return chosen


def _skip(r: dict, reason: str) -> None:
    r["shortlisted"] = False
    r["selection_skip"] = reason
    r["reject_reason"] = reason
    r.setdefault("stages", []).append(stage("selection", "fail", reason))
