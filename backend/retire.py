"""Close every trade of a retired book (asked 11 Dec 2026: "close everything which is retired").

A book switched off in the config is no longer scanned, so its open trades were left "open" for ever:
the research books are skipped entirely, and the journal tracker kept re-simulating the old records of
retired scans. Here, every run:

* trade journal — a pending or open record of a retired book (an instrument block with
  ``enabled: false``, a setup switched off inside a live block, e.g. ``nr7_enabled: false``, or a
  chart-pattern trade in any segment once chart patterns are switched off) is closed: open → ``closed`` at the tracker's last close (``exit_reason: retired``, R and ₹ at that
  price); still waiting for its entry → ``no_fill`` ("book retired").
* research journal — an open trade of a research strategy with ``enabled: false`` is closed at its
  last marked close (``exit_reason: retired``).

Closed trades are history: nothing reopens them. Re-enabling a book only affects new signals.
"""

from __future__ import annotations

import json
from datetime import date, datetime

from backend.db import get_db

# setup switches inside a live instrument block → the setup they turn off
SETUP_SWITCHES = {"nr7_enabled": "nr7", "orb_enabled": "orb"}
FUTURES_BOOKS = ("stock_futures", "index_futures", "mcx")
# instrument blocks whose trades are journaled in other segments: block → (setup, segments)
OTHER_SEGMENT_SETUPS = {"fhm": ("fhm", ("index_futures", "mcx")),
                        "triangle": ("desc_triangle", ("stock_futures",))}   # the books a variant setup (setups.VARIANT_SETUPS) can run in

# Retired books whose trades you were told about, or took, are followed to their own exit (29 Dec 2026):
# closing them at the last price would also stop the "move your stop" messages for a position you hold.
FOLLOW_TOLD = ("winner_dip", "sector_leaders")


def retired_books() -> tuple[set[str], set[tuple[str, str]]]:
    """(retired journal segments, retired (segment, setup) pairs) from the live config."""
    from backend.decision.config import get_config
    from backend.signals.setups import VARIANT_SETUPS
    segments, setups = set(), set()
    for name, inst in get_config().instruments.items():
        if not getattr(inst, "enabled", True):
            segments.add(name)
            continue
        extra = inst.model_extra or {}
        for key, setup in SETUP_SWITCHES.items():
            if extra.get(key) is False:
                setups.add((name, setup))
        setups.update((name, s) for s in extra.get("tracking_off") or ())      # 28 Dec 2026
    # a block whose setup journals into other segments (first-half-hour momentum → index futures / MCX)
    for block, (setup, books) in OTHER_SEGMENT_SETUPS.items():
        if block in segments:
            setups.update((b, setup) for b in books)
    # RSI fade switched off in one futures book (stock futures, 22 Dec 2026; MCX keeps it)
    from backend.signals.rsi_extreme import SETUPS as RSI_SETUPS
    for name in ("stock_futures", "mcx"):
        inst = get_config().instruments.get(name)
        block = ((inst.model_extra or {}).get("rsi_extreme") if inst else None) or {}
        if inst is not None and name not in segments and not block.get("enabled"):
            setups.update((name, s) for s in RSI_SETUPS)
    # trend pullback switched off in every futures book (29 Dec 2026)
    for name in FUTURES_BOOKS:
        inst = get_config().instruments.get(name)
        block = ((inst.model_extra or {}).get("trend_pullback") if inst else None) or {}
        if inst is not None and name not in segments and not block.get("enabled"):
            setups.add((name, "mcx_trend" if name == "mcx" else "trend_pullback"))
    # liquidity sweep switched off on stock futures and MCX (23 Dec 2026)
    for name in ("stock_futures", "mcx"):
        inst = get_config().instruments.get(name)
        block = ((inst.model_extra or {}).get("liquidity_sweep") if inst else None) or {}
        if inst is not None and name not in segments and not block.get("enabled"):
            setups.update((name, s) for s in ("sweep_range", "sweep_trend"))
    # old NIFTY option books taken out of instruments.nifty_options.setups (22 Dec 2026)
    opt = get_config().instruments.get("nifty_options")
    if opt is not None and "nifty_options" not in segments:
        from backend.signals.nifty_options import SETUPS as OPT_SETUPS
        on = set((opt.model_extra or {}).get("setups") or ())
        setups.update(("nifty_options", s) for s in OPT_SETUPS if s not in on)
    # a variant setup taken off a futures book (pullback_wide off stock futures, 18 Dec 2026)
    for setup in VARIANT_SETUPS:
        strat = get_config().strategies.get(setup)
        books = (strat.model_extra or {}).get("books", ()) if strat else ()
        for name in FUTURES_BOOKS:
            if strat and name not in books and name not in segments:
                setups.add((name, setup))
    return segments, setups


def retired_any_segment_setups() -> set[str]:
    """Setups retired in every segment: the chart-pattern trades (cash, stock futures, MCX) once
    chart patterns or their trades are switched off (alerts section retired 11 Dec 2026)."""
    from backend.decision.config import get_config
    cp = get_config().global_.chart_patterns
    return set(cp.patterns) if not (cp.enabled and cp.trades.enabled) else set()


def _is_retired(rec: dict, segments: set[str], setups: set[tuple[str, str]],
                any_setups: frozenset | set = frozenset()) -> bool:
    return (rec["segment"] in segments or (rec["segment"], rec.get("setup")) in setups
            or rec.get("setup") in any_setups)


def close_retired_journal(now: datetime | None = None) -> dict:
    """Close pending/open trade-journal records of retired books. Returns counts."""
    from backend.journal.panel import was_alerted
    from backend.journal.store import list_records, update_record
    from backend.pnl_today import _journal_open_pnl
    now = now or datetime.now()
    segments, setups = retired_books()
    any_setups = retired_any_segment_setups()
    counts = {"closed": 0, "cancelled": 0}
    if not segments and not setups and not any_setups:
        return counts
    for rec in list_records("track_status IN ('pending', 'open')", limit=5000):
        if not _is_retired(rec, segments, setups, any_setups):
            continue
        if rec["segment"] in FOLLOW_TOLD and (rec.get("user_action") == "taken" or was_alerted(rec)):
            continue
        if rec["track_status"] == "pending":
            update_record(rec["id"], {"track_status": "no_fill", "no_fill_reason": "book retired"})
            counts["cancelled"] += 1
            continue
        r, pnl, last = _journal_open_pnl(rec)
        last = last if last is not None else rec.get("fill_price") or rec["entry"]
        update_record(rec["id"], {
            "track_status": "closed", "exit_reason": "retired", "exit_price": last,
            "exit_ts": now.isoformat(timespec="seconds"),
            "pnl_r": round(r, 3) if r is not None else 0.0,
            "pnl_rupees": round(pnl, 0) if pnl is not None else None,
        })
        counts["closed"] += 1
    return counts


def close_retired_research(today: date | None = None) -> dict:
    """Close open research trades of strategies switched off in research.yaml. Returns counts."""
    from backend.research import config as rcfg
    from backend.research.journal import ensure_tables
    today = today or date.today()
    off = [k for k, s in (rcfg.load().get("strategies") or {}).items() if not (s or {}).get("enabled", False)]
    if not off:
        return {"closed": 0}
    ensure_tables()
    closed = 0
    with get_db() as conn:
        marks = ",".join("?" for _ in off)
        rows = conn.execute(f"SELECT id, entry_price, extra FROM research_trades WHERE status = 'open' "
                            f"AND strategy IN ({marks})", off).fetchall()
        for row in rows:
            extra = json.loads(row["extra"] or "{}")
            price = extra.get("last_close") or row["entry_price"]
            extra["retired_on"] = today.isoformat()
            conn.execute("UPDATE research_trades SET status = 'closed', exit_reason = 'retired', exit_date = ?, "
                         "exit_price = ?, extra = ? WHERE id = ?",
                         (today.isoformat(), price, json.dumps(extra, default=str), row["id"]))
            closed += 1
    return {"closed": closed}
