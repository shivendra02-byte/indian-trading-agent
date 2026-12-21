"""Tables and image files for chart learning."""
from __future__ import annotations

import hashlib
import json
import os
from datetime import date
from typing import Any

from backend.db import get_db, get_db_path

MARK_FIELDS = ("symbol", "market", "timeframe", "direction", "entry_date", "entry_time", "entry_price",
               "stop_price", "tag")
IMAGE_TYPES = {b"\x89PNG": ("png", "image/png"), b"\xff\xd8\xff": ("jpg", "image/jpeg"),
               b"GIF8": ("gif", "image/gif"), b"RIFF": ("webp", "image/webp")}


def ensure_tables() -> None:
    with get_db() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS chart_marks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT DEFAULT (datetime('now', 'localtime')),
                status TEXT NOT NULL DEFAULT 'needs_check',
                image_file TEXT, image_sha TEXT, image_mime TEXT,
                ai_read TEXT, read_model TEXT,
                symbol TEXT, market TEXT, timeframe TEXT, direction TEXT,
                entry_date TEXT, entry_time TEXT, entry_price REAL, stop_price REAL, tag TEXT,
                bar_ts TEXT, bar_close REAL, snap_note TEXT, error TEXT,
                updated_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_chart_marks_status ON chart_marks (status);
            CREATE TABLE IF NOT EXISTS chart_learning_studies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT DEFAULT (datetime('now', 'localtime')),
                status TEXT NOT NULL,
                params TEXT, progress TEXT, result TEXT, finished_at TEXT
            );
        """)


def image_dir() -> str:
    path = os.path.join(os.path.dirname(get_db_path()), "chart_learning")
    os.makedirs(path, mode=0o700, exist_ok=True)
    return path


def image_kind(data: bytes) -> tuple[str, str] | None:
    """(extension, mime) from the file's first bytes; None for anything but PNG / JPEG / GIF / WebP."""
    for magic, kind in IMAGE_TYPES.items():
        if data.startswith(magic):
            if magic == b"RIFF" and data[8:12] != b"WEBP":
                return None
            return kind
    return None


def save_image(data: bytes) -> tuple[str, str, str]:
    """(file name, sha256, mime). Same picture twice → same file."""
    kind = image_kind(data)
    if not kind:
        raise ValueError("not a PNG, JPEG, GIF or WebP image")
    sha = hashlib.sha256(data).hexdigest()
    name = f"{sha[:32]}.{kind[0]}"
    path = os.path.join(image_dir(), name)
    if not os.path.exists(path):
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
    return name, sha, kind[1]


def read_image(name: str) -> bytes | None:
    if not name or "/" in name or "\\" in name or name.startswith("."):
        return None
    path = os.path.join(image_dir(), name)
    if not os.path.exists(path):
        return None
    with open(path, "rb") as fh:
        return fh.read()


def _decode(row) -> dict:
    d = dict(row)
    try:
        d["ai_read"] = json.loads(d["ai_read"]) if d.get("ai_read") else None
    except ValueError:
        d["ai_read"] = None
    return d


def add_mark(fields: dict[str, Any]) -> int:
    ensure_tables()
    cols = [k for k in fields if k in MARK_FIELDS + ("status", "image_file", "image_sha", "image_mime",
                                                    "ai_read", "read_model", "bar_ts", "bar_close",
                                                    "snap_note", "error")]
    vals = [json.dumps(fields[k]) if k == "ai_read" and fields[k] is not None else fields[k] for k in cols]
    with get_db() as conn:
        cur = conn.execute(f"INSERT INTO chart_marks ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", vals)
        return int(cur.lastrowid)


def update_mark(mark_id: int, fields: dict[str, Any]) -> None:
    ensure_tables()
    if not fields:
        return
    sets = ", ".join(f"{k} = ?" for k in fields)
    vals = [json.dumps(v) if k == "ai_read" and v is not None else v for k, v in fields.items()]
    with get_db() as conn:
        conn.execute(f"UPDATE chart_marks SET {sets}, updated_at = datetime('now', 'localtime') WHERE id = ?",
                     (*vals, mark_id))


def get_mark(mark_id: int) -> dict | None:
    ensure_tables()
    with get_db() as conn:
        row = conn.execute("SELECT * FROM chart_marks WHERE id = ?", (mark_id,)).fetchone()
    return _decode(row) if row else None


def list_marks(status: str | None = None) -> list[dict]:
    ensure_tables()
    q, params = "SELECT * FROM chart_marks", ()
    if status:
        q, params = q + " WHERE status = ?", (status,)
    with get_db() as conn:
        return [_decode(r) for r in conn.execute(q + " ORDER BY id DESC", params)]


def delete_mark(mark_id: int) -> bool:
    mark = get_mark(mark_id)
    if not mark:
        return False
    with get_db() as conn:
        conn.execute("DELETE FROM chart_marks WHERE id = ?", (mark_id,))
        others = conn.execute("SELECT COUNT(*) FROM chart_marks WHERE image_file = ?", (mark["image_file"],)).fetchone()[0]
    if mark.get("image_file") and not others:
        path = os.path.join(image_dir(), mark["image_file"])
        if os.path.exists(path):
            os.remove(path)
    return True


def reads_today(today: date | None = None) -> int:
    ensure_tables()
    day = (today or date.today()).isoformat()
    with get_db() as conn:
        return conn.execute("SELECT COUNT(*) FROM chart_marks WHERE ai_read IS NOT NULL AND substr(created_at, 1, 10) = ?",
                            (day,)).fetchone()[0]


# --- studies ---------------------------------------------------------------------------------------

def create_study(params: dict) -> int:
    ensure_tables()
    with get_db() as conn:
        cur = conn.execute("INSERT INTO chart_learning_studies (status, params, progress) VALUES ('running', ?, 'starting')",
                           (json.dumps(params),))
        return int(cur.lastrowid)


def update_study(study_id: int, **fields) -> None:
    if "result" in fields:
        fields["result"] = json.dumps(fields["result"], default=str)
    sets = ", ".join(f"{k} = ?" for k in fields)
    with get_db() as conn:
        conn.execute(f"UPDATE chart_learning_studies SET {sets} WHERE id = ?", (*fields.values(), study_id))


def get_study(study_id: int) -> dict | None:
    ensure_tables()
    with get_db() as conn:
        row = conn.execute("SELECT * FROM chart_learning_studies WHERE id = ?", (study_id,)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["params"] = json.loads(d["params"]) if d.get("params") else {}
    d["result"] = json.loads(d["result"]) if d.get("result") else None
    return d


def list_studies(limit: int = 20) -> list[dict]:
    ensure_tables()
    with get_db() as conn:
        rows = conn.execute("SELECT id, created_at, status, params, progress, finished_at FROM chart_learning_studies "
                            "ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [{**dict(r), "params": json.loads(r["params"]) if r["params"] else {}} for r in rows]


def interrupt_running() -> None:
    """A restart stops a study thread: mark it so the page doesn't wait for ever."""
    ensure_tables()
    with get_db() as conn:
        conn.execute("UPDATE chart_learning_studies SET status = 'error', progress = 'interrupted by restart' "
                     "WHERE status = 'running'")
