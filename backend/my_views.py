"""My view: your own direction on the market or a stock, shown on the Today page until you change it.

A reminder only (asked 16 Dec 2026): no scan, signal, AI review, size or limit reads this table.
One view per name; ``since`` is when the direction last changed, so editing the note keeps its age.
"""

from __future__ import annotations

import re
from datetime import datetime

from backend.db import get_db

DIRECTIONS = ("up", "down", "sideways")
MAX_NOTE = 300
_NAME = re.compile(r"[A-Z0-9][A-Z0-9 &._-]{0,29}")


def _ensure(conn) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS my_views (
        symbol TEXT PRIMARY KEY, direction TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
        since TEXT NOT NULL, updated_at TEXT NOT NULL)""")


def clean_name(symbol: str) -> str:
    name = " ".join((symbol or "").upper().split())
    if not _NAME.fullmatch(name):
        raise ValueError("Enter a market or stock name, e.g. NIFTY, GOLD or RELIANCE (up to 30 letters)")
    return name


def list_views() -> list[dict]:
    with get_db() as conn:
        _ensure(conn)
        return [dict(r) for r in conn.execute("SELECT * FROM my_views ORDER BY since DESC, symbol")]


def save_view(symbol: str, direction: str, note: str = "", now: datetime | None = None) -> dict:
    name, note = clean_name(symbol), (note or "").strip()
    if direction not in DIRECTIONS:
        raise ValueError("Direction must be up, down or sideways")
    if len(note) > MAX_NOTE:
        raise ValueError(f"Keep the note under {MAX_NOTE} characters")
    at = (now or datetime.now()).isoformat(timespec="seconds")
    with get_db() as conn:
        _ensure(conn)
        conn.execute("""INSERT INTO my_views (symbol, direction, note, since, updated_at) VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(symbol) DO UPDATE SET
                since = CASE WHEN my_views.direction = excluded.direction
                             THEN my_views.since ELSE excluded.since END,
                direction = excluded.direction, note = excluded.note, updated_at = excluded.updated_at""",
                     (name, direction, note, at, at))
        return dict(conn.execute("SELECT * FROM my_views WHERE symbol = ?", (name,)).fetchone())


def delete_view(symbol: str) -> bool:
    with get_db() as conn:
        _ensure(conn)
        return conn.execute("DELETE FROM my_views WHERE symbol = ?", (clean_name(symbol),)).rowcount > 0
