"""All journals in one Excel file (asked 23 Dec 2026).

``write_journals()`` puts the trade journal, the option-spread journals (live and shadow) and the
research journal, from the first record to now, into one plain .xlsx in the export folder and
returns its path. Read-only: nothing stored is changed.

Sheets: Summary, Trade journal, Option spreads, Shadow spreads, Research journal, Strategy from Books, Score 80+ check, Notes.
"""

from __future__ import annotations

import json
import math
import os
import re
from datetime import datetime
from typing import Any, Callable, Iterable

from backend.backtest.batch import export_dir, score_parts, write_workbook

ALL = 1_000_000
CELL_MAX = 32_000                                        # Excel refuses text over 32,767 characters
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")   # not allowed in an .xlsx
STATUS = {"pending": "waiting for entry", "no_fill": "never filled"}

NOTES = [
    ["Topic", "What it means"],
    ["Period", "Every record from the start of each journal up to the time in the file name (Indian time)."],
    ["R", "Profit or loss divided by the amount risked at the first stop. +1R = made what was risked, -1R = lost it."],
    ["R after charges", "The trade journal's R with the same charges taken off as its ₹ (31 Dec 2026); the Summary uses it. "
                        "Where no size or charges are stored, the backtests' estimated cost is used."],
    ["Told to you", "yes = approved, or a Telegram alert was sent. no = only tracked."],
    ["Trade journal", "One row per signal, also rejected ones, each followed to its outcome. ₹ are after charges. "
                      "Two setups with the same order on the same bar are two rows here; the Summary counts them once."],
    ["Score parts", "The points behind a trade's score. Each strategy has its own parts, so scores can't be compared across strategies."],
    ["Score 80+ check", "Whether alerted trades scoring 80 or more beat the rest, judged once on new trades only. No rule reads it."],
    ["Option spreads", "The live option strategy. R and ₹ are before costs."],
    ["Shadow spreads", "Option spreads in research, never alerted. R and ₹ are after estimated costs."],
    ["Research journal", "Rule-based books. R is after costs, the one-lot ₹ are what a single lot made. "
                         "₹ at 1% risk is filled for the live paper books and is what Today's P&L counts."],
    ["Strategy from Books", "Paper trades of the six book strategies. R and ₹ are after costs; each strategy has its own "
                            "₹10 lakh paper account."],
    ["Trades closed on retirement", "A book that was switched off had its open trades closed at the last price "
                                    "(exit reason retired). They are listed, but left out of the Summary."],
    ["Not in this file", "My futures trades and the momentum book, which have their own pages."],
    ["Reading the Summary", "Under 30 closed trades a line is too early to judge. Don't add the lines together: "
                            "most are signals that were never traded, and 1R is not the same ₹ in every book."],
]


def _clean(v: Any) -> Any:
    if isinstance(v, float) and not math.isfinite(v):
        return None
    if isinstance(v, (dict, list, tuple)):
        v = json.dumps(v, default=str, ensure_ascii=False)
    return _CONTROL.sub("", v)[:CELL_MAX] if isinstance(v, str) else v


def _sheet(columns: list[tuple[str, Callable[[dict], Any]]], rows: Iterable[dict]) -> list[list]:
    return [[name for name, _ in columns], *[[_clean(get(r)) for _, get in columns] for r in rows]]


def _col(key: str) -> Callable[[dict], Any]:
    return lambda r: r.get(key)


def _dict(v: Any) -> dict:
    return v if isinstance(v, dict) else {}


def _status(key: str) -> Callable[[dict], Any]:
    return lambda r: STATUS.get(r.get(key), r.get(key))


def _join(v: Any) -> Any:
    return "; ".join(str(x) for x in v) if isinstance(v, list) else v


def _ai(key: str) -> Callable[[dict], Any]:
    return lambda r: _join(_dict(r.get("panel")).get(key))


def _legs(r: dict) -> str:
    return " / ".join(f"{'Sell' if x.get('side') == 'short' else 'Buy'} {x.get('strike')} {x.get('type')} @ {x.get('price')}"
                      for x in r.get("legs") or [])


# --- the four journals --------------------------------------------------------------------------

def _trade_rows() -> list[dict]:
    from backend.decision.config import get_config
    from backend.journal.net import net_r
    from backend.journal.panel import was_alerted
    from backend.journal.store import list_records
    from backend.signals.setups import setup_display
    g = get_config().global_
    rows = list_records(limit=ALL)
    for r in rows:
        r["book"] = "research" if g.is_shadow(r["segment"], r["setup"], on=r["signal_date"]) else "live"
        r["told"] = was_alerted({**r, "panel": _dict(r.get("panel"))})
        r["setup_name"] = setup_display(r["setup"], r["direction"])
        r["net_r"] = net_r(r)
    return rows


TRADE_COLUMNS = [
    ("Id", _col("id")), ("Signal time", _col("signal_ts")), ("Market", _col("segment")), ("Symbol", _col("symbol")),
    ("Contract", lambda r: _dict(r.get("extra")).get("tradingsymbol") or _dict(r.get("extra")).get("contract")),
    ("Setup", _col("setup_name")), ("Side", _col("direction")), ("Live or research", _col("book")),
    ("Decision", _col("decision")), ("Told to you", _col("told")), ("Why rejected", _col("reject_reason")),
    ("Market regime", _col("regime")), ("Score", _col("score")), ("Entry", _col("entry")), ("Stop", _col("stop")),
    ("Target", _col("target")), ("Status", _status("track_status")), ("Filled at", _col("fill_ts")),
    ("Fill price", _col("fill_price")), ("Exit time", _col("exit_ts")), ("Exit price", _col("exit_price")),
    ("Exit reason", lambda r: r.get("exit_reason") or r.get("no_fill_reason")),
    ("Stop now", lambda r: _dict(_dict(r.get("extra")).get("stop_now")).get("level") if r.get("track_status") == "open" else None),
    ("R after charges", _col("net_r")), ("R before charges", _col("pnl_r")), ("₹", _col("pnl_rupees")), ("Charges ₹", _col("charges")), ("Quantity", _col("qty")),
    ("Best move R", _col("mfe_r")), ("Worst move R", _col("mae_r")), ("AI verdict", _col("panel_decision")),
    ("AI confidence", _ai("confidence")), ("AI reasons", _ai("reasons")), ("AI risks", _ai("risks")),
    ("Why not reviewed", _ai("skipped")), ("You", _col("user_action")), ("Your fill", _col("user_fill_price")),
    ("Your exit", _col("user_exit_price")), ("Your quantity", _col("user_qty")), ("Your note", _col("user_note")), ("Rule version", _col("rule_version")),
    ("Score parts", lambda r: score_parts(r.get("factors"))),
]


def _spread_rows() -> list[dict]:
    from backend.options.spreads import spreads, was_alerted
    return [{**r, "told": was_alerted(r)} for r in spreads(limit=ALL)]


def _shadow_rows() -> list[dict]:
    from backend.options.spread_v2 import spreads
    return spreads(limit=ALL)


def _spread_columns(shadow: bool) -> list[tuple[str, Callable[[dict], Any]]]:
    first = [("Book", _col("book"))] if shadow else [("Told to you", _col("told"))]
    last = [("Costs (points)", lambda r: _dict(r.get("extra")).get("cost_points")),
            ("Points before costs", lambda r: _dict(r.get("extra")).get("gross_points"))] if shadow else []
    return [
        ("Id", _col("id")), ("Signal day", _col("signal_date")), ("Signal time", _col("signal_ts")), *first,
        ("Index", _col("symbol")), ("Strategy", _col("strategy")), ("Expiry", _col("expiry")), ("Legs", _legs),
        ("Credit / debit", _col("credit")), ("Width", _col("width")), ("Lots", _col("lots")),
        ("Lot size", _col("lot_size")), ("Market regime", _col("regime")), ("India VIX", _col("vix")),
        ("IV percentile", _col("iv_pct")), ("Index at signal", _col("spot")), ("Decision", _col("decision")),
        ("Status", _col("status")), ("Last value", _col("last_value")), ("Last checked", _col("last_check_at")),
        ("Exit by", _col("exit_by")), ("Exit day", _col("exit_date")), ("Exit value", _col("exit_value")),
        ("Exit reason", _col("exit_reason")), ("Points", _col("pnl_points")), ("R", _col("pnl_r")),
        ("₹", _col("pnl_inr")), *last, ("Event note", _col("event_note")), ("AI verdict", _col("panel_decision")),
        ("AI confidence", _ai("confidence")), ("AI reasons", _ai("reasons")), ("AI risks", _ai("risks")),
        ("Why not reviewed", _ai("skipped")),
    ]


def _research_rows() -> list[dict]:
    from backend.research import config as rcfg, journal, live_book
    from backend.research.registry import all_entries
    entries = all_entries()
    live = {k: live_book.live_from(k) for k in live_book.LABELS}
    one_r = rcfg.one_r_rupees()
    rows = journal.list_trades(limit=ALL)
    for r in rows:
        e, start = entries.get(r["strategy"]) or {}, live.get(r["strategy"])
        r["label"] = e.get("label") or r["strategy"]
        counted = bool(start) and (r["status"] == "open" or str(r.get("exit_date") or "") >= start)
        r["book"] = "live paper" if counted else "research" if e.get("enabled") else "research, retired"
        r["pnl_1r"] = round(r["pnl_r"] * one_r, 2) if counted and r.get("pnl_r") is not None else None
    return rows


RESEARCH_COLUMNS = [
    ("Id", _col("id")), ("Strategy", _col("label")), ("Book", _col("book")), ("Symbol", _col("symbol")),
    ("Side", _col("direction")), ("Bars", _col("timeframe")), ("Status", _col("status")),
    ("Entry day", _col("entry_date")), ("Entry time", _col("entry_ts")), ("Entry", _col("entry_price")),
    ("Stop", _col("stop")), ("Target", _col("target")), ("Exit day", _col("exit_date")),
    ("Exit time", _col("exit_ts")), ("Exit", _col("exit_price")), ("Exit reason", _col("exit_reason")),
    ("R", _col("pnl_r")), ("₹ (one lot)", _col("pnl_rupees")), ("₹ at 1% risk", _col("pnl_1r")),
    ("Lots", _col("lots")), ("Legs", _col("legs")), ("First seen", _col("first_seen")),
    ("Added late, days (not in the results)", _col("late_days")),
]


def _book_rows() -> list[dict]:
    from backend.books import config as bcfg, journal
    from backend.books.live import live_from
    labels = {k: s["label"] for k, s in bcfg.load()["strategies"].items()}
    live = {k: live_from(k) for k in labels}

    def book(t: dict) -> str:
        start = live.get(t["strategy"])
        return "live paper" if start and (t["status"] in ("open", "waiting") or str(t["exit_date"] or "") >= start) else "research"
    return [{**t, "book": book(t), "label": labels.get(t["strategy"], t["strategy"]), "legs": t["plan"].get("legs"), "why": t["plan"].get("why")}
            for t in journal.trades()]


BOOK_COLUMNS = [
    ("Id", _col("id")), ("Strategy", _col("label")), ("Live or research", _col("book")), ("Symbol", _col("symbol")), ("Status", _col("status")),
    ("Signal day", _col("signal_date")), ("Why", _col("why")), ("Legs", _legs), ("NIFTY regime", _col("regime")),
    ("Entry day", _col("entry_date")), ("Entry", _col("entry_price")), ("Stop", _col("stop")), ("Target", _col("target")),
    ("Shares or lots", _col("qty")), ("Exit day", _col("exit_date")), ("Exit", _col("exit_price")),
    ("Exit reason", _col("exit_reason")), ("R", _col("pnl_r")), ("₹", _col("pnl_rupees")),
]


# --- summary ------------------------------------------------------------------------------------

SUMMARY_HEADER = ["Journal", "Strategy", "Book", "Told to you", "Open", "Closed", "Win %", "Avg R", "Total R",
                  "₹", "Enough trades to judge"]


def _summary(name: str, rows: Iterable[dict], key: Callable[[dict], tuple], status: str, rupees: str,
             r_key: str = "pnl_r") -> list[list]:
    groups: dict[tuple, list[dict]] = {}
    for r in rows:
        if r.get("exit_reason") != "retired":
            groups.setdefault(key(r), []).append(r)
    out = []
    for k, items in groups.items():
        closed = [r for r in items if r.get(status) == "closed" and r.get(r_key) is not None]
        opened = sum(1 for r in items if r.get(status) == "open")
        if not closed and not opened:
            continue
        rs = [r[r_key] for r in closed]
        money = [r[rupees] for r in closed if r.get(rupees) is not None]
        n = len(rs)
        out.append([name, *k, opened, n, round(100 * sum(1 for x in rs if x > 0) / n, 1) if n else None,
                    round(sum(rs) / n, 3) if n else None, round(sum(rs), 2) if n else None,
                    round(sum(money), 2) if money else None, n >= 30])
    return sorted(out, key=lambda x: (x[2] not in ("live", "live paper"), x[3] is False, str(x[1]), str(x[2])))


def journal_sheets() -> list[tuple[str, list[list]]]:
    from backend.journal import score_check
    from backend.journal.dedupe import dedupe_same_trade
    trades, live, shadow, research, books = _trade_rows(), _spread_rows(), _shadow_rows(), _research_rows(), _book_rows()
    summary = [
        SUMMARY_HEADER,
        *_summary("Trade journal", dedupe_same_trade(trades),
                  lambda r: (f"{r['segment']} · {r['setup_name']}", r["book"], r["told"]), "track_status", "pnl_rupees", "net_r"),
        *_summary("Option spreads", live, lambda r: (r["strategy"], "live", r["told"]), "status", "pnl_inr"),
        *_summary("Shadow spreads", shadow, lambda r: (r["book"], "research", False), "status", "pnl_inr"),
        *_summary("Research journal", research, lambda r: (r["label"], r["book"], None), "status", "pnl_1r"),
        *_summary("Strategy from Books", books, lambda r: (r["label"], r["book"], None), "status", "pnl_rupees"),
    ]
    return [("Summary", summary), ("Trade journal", _sheet(TRADE_COLUMNS, trades)),
            ("Option spreads", _sheet(_spread_columns(False), live)),
            ("Shadow spreads", _sheet(_spread_columns(True), shadow)),
            ("Research journal", _sheet(RESEARCH_COLUMNS, research)),
            ("Strategy from Books", _sheet(BOOK_COLUMNS, books)),
            ("Score 80+ check", score_check.sheet(trades)), ("Notes", NOTES)]


def write_journals(now: datetime | None = None) -> str:
    """Build the file and return its path; the previous journal export is replaced."""
    folder = export_dir()
    name = f"journals-{(now or datetime.now()):%Y-%m-%d-%H%M}.xlsx"
    path = os.path.join(folder, name)
    write_workbook(path, journal_sheets(), autofilter=True)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    for old in os.listdir(folder):
        if re.fullmatch(r"journals-\d{4}-\d{2}-\d{2}-\d{4}\.xlsx", old) and old != name:
            try:
                os.remove(os.path.join(folder, old))
            except OSError:
                pass
    return path
