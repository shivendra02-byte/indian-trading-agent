"""R after charges for trade-journal records (asked 31 Dec 2026). Read-only.

``trade_journal.pnl_r`` is before charges while ``pnl_rupees`` is after them, so a book could show +4.4R and a loss in
rupees. ``net_r()`` takes the record's own charges off, so R and ₹ of one row agree. The stored R never changes: the
tracker, the tags and the weekly review's backtest comparison keep reading it.
"""

from __future__ import annotations

from typing import Iterable


def _num(x) -> float | None:
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def net_r(rec: dict) -> float | None:
    """* option buying priced on the real premium (``extra.premium``) already stores R after charges;
    * a sized trade: its recorded charges ÷ the rupees it risked;
    * no size or no charges stored (one lot was too big, a book closed on retirement): the backtests' cost model."""
    gross = _num(rec.get("pnl_r"))
    extra = rec.get("extra") if isinstance(rec.get("extra"), dict) else {}
    if gross is None or extra.get("premium"):
        return gross
    entry = _num(rec.get("fill_price")) or _num(rec.get("entry"))
    stop, qty, charges = _num(rec.get("stop")), _num(rec.get("qty")), _num(rec.get("charges"))
    if qty and charges and entry and stop is not None and entry != stop:
        from backend.journal.tracker import CASH_SEGMENTS
        per_point = 1.0 if rec["segment"] in CASH_SEGMENTS else _num(extra.get("value_per_point")) or 1.0
        return round(gross - charges / (qty * per_point * abs(entry - stop)), 3)
    from backend.journal.reasons import _net
    out = _net(rec, entry, stop)
    return None if out is None else round(out, 3)


def after_charges(rows: Iterable[dict]) -> list[dict]:
    """The records with ``pnl_r`` after charges, for a table of results."""
    return [{**r, "pnl_r": net_r(r)} for r in rows]
