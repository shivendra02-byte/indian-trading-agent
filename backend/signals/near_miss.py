"""Near misses (7 Dec 2026): more trades to look at, tracked so the weekly AI review can judge them.

The live futures / MCX rules reject most setups on context checks rather than on the setup
itself: the higher timeframe not agreeing, a confirmation timeframe against the trade, or the
regime not permitting that setup (14 days to 7 Dec 2026: 14,586 NSE futures rows checked, 2 valid;
no MCX trade). The owner was finding trades by hand that the system dropped without a record.

A near miss is a setup that passes **everything** in a relaxed re-check (scored mode, higher
timeframe as a score penalty, regime permission not required) but failed the live rules. Setup
structure, stop/target geometry, blocked setups, the hard regimes, events, ban, liquidity and
lot sizing stay exactly as live. Each near miss is:

* journaled with decision ``near_miss`` (the live reason kept in ``reject_reason`` / ``extra``) and
  tracked like any record, so the post-mortem compares it with the paper book;
* never shortlisted, never sent to the AI, never counted in the live limits, never blocks a symbol;
* the best ``max_per_scan`` per scan, up to ``max_alerts_per_day``, are sent on Telegram as a
  "watch idea (rules only)" naming the check that failed. Taking one is the owner's call: mark it
  Taken in the journal. Stop-move messages follow alerted near misses like rules-only alerts.

Config per book: ``instruments.<stock_futures|index_futures|mcx>.near_miss``
``{enabled, min_score, alert, max_per_scan, max_alerts_per_day, soft_alert_min_score, soft_alerts_per_day}``.

**Strong setups held back** (11 Dec 2026, CRUDEOILM breakdown scored 88, soft-rejected, no message):
a live setup that is journaled ``soft_rejected`` only for a soft check — regime permission,
volume, or the RSI turn — is already tracked, so it is never a near miss and was never alerted.
``soft_alerts()`` sends the best one per scan bar scoring ≥ ``soft_alert_min_score`` (80), up to
``soft_alerts_per_day`` (3), as "strong setup held back (rules only)". Records with any other
failure (blocked setups, sizing, daily context, duplicates …) or a shadow setup are never sent.
The record itself is unchanged: still ``soft_rejected``, never blocks a symbol or counts in limits.
"""
from __future__ import annotations

import html
import json
import re
from datetime import date

from backend.decision.config import get_config

DECISION = "near_miss"


def settings(segment: str) -> dict:
    inst = get_config().instruments.get(segment)
    cfg = dict(((inst.model_extra or {}).get("near_miss") or {}) if inst is not None else {})
    soft = cfg.get("soft_alert_min_score")
    return {"enabled": bool(cfg.get("enabled", False)), "min_score": float(cfg.get("min_score", 55)),
            "alert": bool(cfg.get("alert", False)), "max_per_scan": int(cfg.get("max_per_scan", 1)),
            "max_alerts_per_day": int(cfg.get("max_alerts_per_day", 4)),
            "soft_alert_min_score": float(soft) if soft is not None else None,
            "soft_alerts_per_day": int(cfg.get("soft_alerts_per_day", 3))}


def pick(live: list[dict], relaxed: list[dict], min_score: float) -> list[dict]:
    """Relaxed candidates that are valid with ``score >= min_score`` and whose live counterpart
    (same setup and direction) was not trackable — those are not journaled otherwise. A live
    counterpart that is trackable is already journaled and tracked, so it is left alone."""
    by_key = {(c.get("setup"), c.get("direction")): c for c in live}
    out = []
    for c in relaxed:
        if not (c.get("valid") and c.get("trackable")) or (c.get("score") or 0) < min_score:
            continue
        twin = by_key.get((c.get("setup"), c.get("direction")))
        if twin is not None and twin.get("trackable"):
            continue
        why = (twin or {}).get("reject_reason") or "not valid in the live rules"
        out.append({**c, "valid": False, "trackable": True, "near_miss": why,
                    "reject_reason": f"near miss: {why}"})
    return out


def _alerts_today(day: date) -> int:
    from backend.journal.store import list_records
    rows = list_records("decision = ? AND signal_date = ?", (DECISION, day.isoformat()), limit=1000)
    return sum(1 for r in rows if (r.get("panel") or {}).get("alert") == "sent")


def build_alert(rec: dict) -> str:
    from backend.journal.panel import SEGMENT_LABEL, _exit_line, _setup_label, _size_text
    e = html.escape
    extra = rec.get("extra") or {}
    arrow = "BUY" if rec["direction"] == "long" else "SELL"
    name = extra.get("tradingsymbol") or rec["symbol"]
    until = (rec.get("fill_until") or "").replace("T", " ")[:16]
    lines = [
        "<b>👀 Near miss — watch idea (rules only, not AI-reviewed)</b>",
        f"<b>{arrow} {e(name)}</b> · {e(SEGMENT_LABEL.get(rec['segment'], rec['segment']))} · {e(_setup_label(rec))}",
        f"Failed live check: {e(str(extra.get('near_miss') or '-'))}",
        f"Entry (limit): {rec['entry']} · valid until {e(until)}",
        f"Stop: {rec['stop']} · Target: {rec['target']} · R:R {rec.get('rr')}",
        f"Size: {e(_size_text(rec))} · Score {round(rec.get('score') or 0)} (after penalties) · "
        f"Regime {e(str(rec.get('regime') or '-'))}",
        _exit_line(rec),
    ]
    if extra.get("event_note"):
        lines.append(f"⚠️ {e(extra['event_note'])}")
    lines.append("Tracked in the Trade Journal (near miss). Mark Taken if you trade it; reviewed every Saturday.")
    return "\n".join(lines)


def alert_new(segments: list[str], signal_ts: str, now_day: date, busy: set | None = None) -> dict:
    """Send the best new near misses of one scan bar. Returns {sent: [...], skipped: reason?}."""
    from backend.journal.panel import _send
    from backend.journal.store import list_records, update_record
    from backend.system_state import is_paused
    segs = [s for s in segments if settings(s)["enabled"] and settings(s)["alert"]]
    if not segs or is_paused():
        return {"sent": []}
    q = (f"decision = ? AND signal_ts = ? AND segment IN ({', '.join('?' * len(segs))})")
    rows = [r for r in list_records(q, (DECISION, signal_ts, *segs), limit=1000)
            if not (r.get("panel") or {}).get("alert")]
    rows.sort(key=lambda r: r.get("score") or 0, reverse=True)
    cap = max(settings(s)["max_alerts_per_day"] for s in segs)
    left = cap - _alerts_today(now_day)
    per_scan = max(settings(s)["max_per_scan"] for s in segs)
    sent, seen = [], set()
    for r in rows:
        if left <= 0 or len(sent) >= per_scan:
            break
        if r["symbol"] in seen or (r["segment"], r["symbol"]) in (busy or set()):
            continue
        status = _send(build_alert(r))
        update_record(r["id"], {"panel": {**(r.get("panel") or {}), "alert": status, "alert_kind": "near_miss"}})
        seen.add(r["symbol"])
        if status == "sent":
            sent.append(r["symbol"])
            left -= 1
    return {"sent": sent, **({"skipped": "daily near-miss alert limit reached"} if left <= 0 and rows else {})}


SOFT_REASONS = re.compile(r"not allowed in |^volume [\d.]+x < [\d.]+x$|^RSI did not turn|^RSI not stretched")


def soft_only(rec: dict) -> bool:
    """True when a soft-rejected record failed nothing but soft checks (regime permission, volume,
    RSI turn): every part of its reason is one of those and no stage after eligibility failed."""
    parts = [p.strip() for p in str(rec.get("reject_reason") or "").split(";") if p.strip()]
    if not parts or not all(SOFT_REASONS.search(p) for p in parts):
        return False
    return not any(st.get("decision") == "fail" and st.get("stage") != "eligibility"
                   for st in (rec.get("stages") or []))


def build_soft_alert(rec: dict) -> str:
    text = build_alert(rec)
    return (text.replace("<b>👀 Near miss — watch idea (rules only, not AI-reviewed)</b>",
                         "<b>👀 Strong setup held back — watch idea (rules only, not AI-reviewed)</b>")
                .replace("Failed live check: ", "Held back by: ")
                .replace("(near miss)", "(soft rejected)"))


def _soft_alerts_today(day: date) -> int:
    from backend.journal.store import list_records
    rows = list_records("decision = 'soft_rejected' AND signal_date = ?", (day.isoformat(),), limit=5000)
    return sum(1 for r in rows if (r.get("panel") or {}).get("alert_kind") == "soft_reject"
               and (r.get("panel") or {}).get("alert") == "sent")


def soft_alerts(segments: list[str], signal_ts: str, now_day: date, busy: set | None = None) -> dict:
    """Send the best strong soft-rejected setup of one scan bar (see the module note)."""
    from backend.journal.panel import _send
    from backend.journal.store import list_records, update_record
    from backend.system_state import is_paused
    segs = [s for s in segments if settings(s)["enabled"] and settings(s)["soft_alert_min_score"] is not None]
    if not segs or is_paused():
        return {"sent": []}
    g = get_config().global_
    q = f"decision = 'soft_rejected' AND signal_ts = ? AND segment IN ({', '.join('?' * len(segs))})"
    rows = [r for r in list_records(q, (signal_ts, *segs), limit=2000)
            if not (r.get("panel") or {}).get("alert") and not g.is_shadow(r["segment"], r.get("setup"))
            and (r.get("score") or 0) >= settings(r["segment"])["soft_alert_min_score"] and soft_only(r)
            and (r["segment"], r["symbol"]) not in (busy or set())]
    if not rows:
        return {"sent": []}
    rows.sort(key=lambda r: r.get("score") or 0, reverse=True)
    left = max(settings(s)["soft_alerts_per_day"] for s in segs) - _soft_alerts_today(now_day)
    if left <= 0:
        return {"sent": [], "skipped": "daily held-back alert limit reached"}
    r = rows[0]
    status = _send(build_soft_alert(r))
    update_record(r["id"], {"panel": {**(r.get("panel") or {}), "alert": status, "alert_kind": "soft_reject"}})
    return {"sent": [r["symbol"]] if status == "sent" else [], "status": status}


def summary_of(records: list[dict]) -> dict:
    """Reason counts for the scan result (numbers stripped)."""
    import re
    from collections import Counter
    c = Counter(re.sub(r"\d+(\.\d+)?", "#", str(r.get("near_miss") or ""))[:80] for r in records)
    return dict(c.most_common(8))


__all__ = ["DECISION", "settings", "pick", "alert_new", "build_alert", "soft_only", "soft_alerts",
           "build_soft_alert", "summary_of", "json"]
