"""'Why no trade' funnel for the Trade Journal page (asked 2 Dec 2026).

Ten days without an NSE futures or MCX trade could only be explained by querying the database
by hand. ``funnel(date_from, date_to)`` reads what the scans and the AI panel already store and
returns, per scan, how far candidates got and what stopped them:

* **scans** — per scan segment (``scan_runs`` / ``scan_candidates``): runs ok / other, setups
  checked, valid live setups, valid shadow setups, live setups shortlisted, and the most common reasons
  live setups were rejected (numbers stripped so the same reason groups together; reasons of
  shadow setups are left out).
* **books** — per live journal segment (``trade_journal``, shadow strategies excluded):
  shortlisted, sent to the AI, AI-approved, AI-rejected, AI errors, not sent (with reasons from
  ``panel.skipped``), alerted (approved or a rules-only alert), plus the latest AI rejections.

Read-only; nothing is stored.
"""

from __future__ import annotations

import json
import re
from collections import Counter

from backend.db import get_db
from backend.decision.config import get_config

SCANS = {   # scan segment → (label, shadow)
    "fno_1h": ("NSE futures (hourly)", False),
    "mcx_1h": ("MCX (hourly)", False),
    "cash_swing": ("Cash swing", False),
    "fno_orb": ("Stock ORB (stocks in play)", False),
    "fhm_nse": ("First-half-hour momentum (NSE)", False),
    "fhm_mcx": ("First-half-hour momentum (MCX)", False),
    "winner_dip": ("Dip in a winner (cash)", False),
    "lowvol_mom": ("Low-vol momentum (cash, monthly)", False),
    "sector_leaders": ("Sector leaders (cash, shadow)", False),
    "triangle": ("Triangle breakouts (NIFTY 500, on trial)", True),
    "high52": ("52-week high (cash, retired)", True),
    "nifty_opt_5m": ("NIFTY option buying (5m, retired)", True),
    "cash_reversal": ("Cash reversal", True),
    "vcp": ("VCP", True),
    "cup_handle": ("Cup & handle", True),
    "wolfe": ("Wolfe Wave", True),
}
BOOKS = {"stock_futures": "Stock futures", "index_futures": "Index futures", "mcx": "MCX",
         "cash_swing": "Cash swing", "high52": "52-week high",
         "winner_dip": "Dip in a winner", "lowvol_mom": "Low-vol momentum",
         "sector_leaders": "Sector leaders", "triangle": "Triangles"}
# Futures scans have their own names; the live line-up is kept per journal book (29 Dec 2026: the live
# sweeps were counted as shadow, so the card said "valid 0").
SCAN_BOOKS = {"fno_orb": "stock_futures", "mcx_1h": "mcx", "fhm_nse": "index_futures", "fhm_mcx": "mcx"}
INDEX_FUTURES = ("NIFTY", "BANKNIFTY")
TOP = 8


def book_of(scan: str, symbol: str | None) -> str:
    """The journal book a scan candidate belongs to."""
    if scan == "fno_1h":
        return "index_futures" if symbol in INDEX_FUTURES else "stock_futures"
    return SCAN_BOOKS.get(scan, scan)


def strip(text: str | None) -> str:
    return re.sub(r"\d[\d,.]*", "#", (text or "").strip())[:120]


def _table_exists(conn, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone() is not None


def _scans(conn, date_from: str, date_to: str, g) -> list[dict]:
    if not (_table_exists(conn, "scan_runs") and _table_exists(conn, "scan_candidates")):
        return []
    runs: dict[str, Counter] = {}
    last: dict[str, str] = {}
    for r in conn.execute("SELECT segment, status, COUNT(*) n, MAX(started_at) last FROM scan_runs "
                          "WHERE signal_date BETWEEN ? AND ? GROUP BY segment, status", (date_from, date_to)):
        runs.setdefault(r["segment"], Counter())[r["status"]] += r["n"]
        last[r["segment"]] = max(last.get(r["segment"], ""), r["last"] or "")
    out = []
    for seg in sorted(runs,
                      key=lambda s: (SCANS.get(s, (s, True))[1], list(SCANS).index(s) if s in SCANS else 99, s)):
        label, shadow_scan = SCANS.get(seg, (seg, True))
        checked = valid_live = valid_shadow = shortlisted = 0
        reasons: Counter = Counter()
        for c in conn.execute("SELECT symbol, setup, valid, shortlisted, reject_reason, signal_date FROM scan_candidates "
                              "WHERE segment = ? AND signal_date BETWEEN ? AND ?", (seg, date_from, date_to)):
            checked += 1
            shadow = shadow_scan or g.is_shadow(book_of(seg, c["symbol"]), c["setup"], on=c["signal_date"])
            if c["valid"]:
                if shadow:
                    valid_shadow += 1
                else:
                    valid_live += 1
                    shortlisted += bool(c["shortlisted"])   # live only, like "valid"
                continue
            for part in (c["reject_reason"] or "").split(";"):
                part = part.strip()
                if part and (shadow_scan or "(shadow)" not in part):
                    reasons[strip(part)] += 1
        ok = runs[seg].get("ok", 0)
        out.append({"segment": seg, "label": label, "shadow": shadow_scan, "runs_ok": ok,
                    "runs_other": dict((k, v) for k, v in runs[seg].items() if k != "ok"),
                    "last_run": last.get(seg), "checked": checked, "valid": valid_live,
                    "valid_shadow": valid_shadow, "shortlisted": shortlisted,
                    "top_reasons": [{"reason": k, "count": v} for k, v in reasons.most_common(TOP)]})
    return out


def _books(conn, date_from: str, date_to: str, g) -> list[dict]:
    if not _table_exists(conn, "trade_journal"):
        return []
    books: dict[str, dict] = {}
    for r in conn.execute("SELECT segment, setup, symbol, signal_ts, signal_date, decision, panel, panel_decision, reject_reason "
                          "FROM trade_journal WHERE signal_date BETWEEN ? AND ? ORDER BY signal_ts DESC",
                          (date_from, date_to)):
        if g.is_shadow(r["segment"], r["setup"], on=r["signal_date"]) or r["segment"] not in BOOKS:
            continue
        b = books.setdefault(r["segment"], {
            "segment": r["segment"], "label": BOOKS[r["segment"]], "candidates": 0, "shortlisted": 0,
            "sent_to_ai": 0, "approved": 0, "ai_rejected": 0, "ai_error": 0, "not_sent": 0, "alerted": 0,
            "not_sent_reasons": Counter(), "decisions": Counter(), "ai_rejections": []})
        try:
            panel = json.loads(r["panel"]) if r["panel"] else {}
        except ValueError:
            panel = {}
        panel = panel or {}
        b["candidates"] += 1
        b["decisions"][r["decision"]] += 1
        if r["decision"] in ("shortlisted", "approved", "rejected_panel"):
            b["shortlisted"] += 1
        pd = r["panel_decision"]
        if pd in ("approve", "reject"):
            b["sent_to_ai"] += 1
        if r["decision"] == "approved":
            b["approved"] += 1
        if pd == "reject":
            b["ai_rejected"] += 1
            if len(b["ai_rejections"]) < 5:
                b["ai_rejections"].append({"symbol": r["symbol"], "at": r["signal_ts"], "setup": r["setup"],
                                           "reason": (r["reject_reason"] or "").replace("AI panel: ", "")[:240]})
        if pd == "error":
            b["ai_error"] += 1
        if pd == "not_sent":
            b["not_sent"] += 1
            b["not_sent_reasons"][strip(panel.get("skipped") or "no reason recorded")] += 1
        if r["decision"] == "approved" or (panel.get("alert") == "sent" and r["decision"] != "near_miss"):
            b["alerted"] += 1
    out = []
    for seg in BOOKS:
        if seg in books:
            b = books[seg]
            b["not_sent_reasons"] = [{"reason": k, "count": v} for k, v in b["not_sent_reasons"].most_common(TOP)]
            b["decisions"] = dict(b["decisions"])
            out.append(b)
    return out


def funnel(date_from: str, date_to: str) -> dict:
    g = get_config().global_
    with get_db() as conn:
        return {"date_from": date_from, "date_to": date_to,
                "scans": _scans(conn, date_from, date_to, g), "books": _books(conn, date_from, date_to, g)}
