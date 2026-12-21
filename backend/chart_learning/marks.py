"""Marks: a screenshot read by the AI (or typed in), snapped to a stored bar, confirmed by you."""
from __future__ import annotations

import logging
import re
from typing import Any, Callable

from backend.chart_learning import bars as B, reader, store
from backend.chart_learning.settings import TIMEFRAMES, load as settings

STATUSES = ("needs_check", "confirmed", "error")
log = logging.getLogger(__name__)


class ReadLimit(Exception):
    """The day's screenshot-read allowance is used up, or the system is paused."""


def _clean(fields: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k in store.MARK_FIELDS:
        if k not in fields:
            continue
        v = fields[k]
        if isinstance(v, str):
            v = v.strip() or None
        out[k] = v
    if "symbol" in out and out["symbol"]:
        sym, market = B.normalize(out["symbol"])
        out["symbol"] = sym
        out.setdefault("market", market)
        if sym:
            out["market"] = B.market_of(sym)
    if out.get("timeframe") and out["timeframe"] not in TIMEFRAMES:
        out["timeframe"] = None
    if out.get("direction") and out["direction"] not in ("long", "short"):
        out["direction"] = None
    for k in ("entry_price", "stop_price"):
        if k in out and out[k] is not None:
            try:
                out[k] = float(out[k])
            except (TypeError, ValueError):
                out[k] = None
    return out


def missing(mark: dict) -> list[str]:
    return [k for k in ("symbol", "timeframe", "direction", "entry_date") if not mark.get(k)]


def snap_fields(mark: dict, raw: tuple | None = None) -> dict:
    """bar_ts / bar_close / snap_note / status for a mark's current fields."""
    gaps = missing(mark)
    if gaps:
        return {"bar_ts": None, "bar_close": None, "status": "needs_check",
                "snap_note": "fill in: " + ", ".join(g.replace("_", " ") for g in gaps)}
    try:
        s = B.series(mark["symbol"], mark["timeframe"], raw)
    except Exception as exc:          # unknown symbol, no instrument master yet
        return {"bar_ts": None, "bar_close": None, "status": "needs_check",
                "snap_note": f"no stored bars for {mark['symbol']} ({type(exc).__name__})"}
    if not s["bars"]:
        return {"bar_ts": None, "bar_close": None, "status": "needs_check",
                "snap_note": f"no stored {mark['timeframe']} bars for {mark['symbol']}"}
    hit = B.snap(s["bars"], mark["timeframe"], mark["entry_date"], mark.get("entry_time"), mark.get("entry_price"))
    if not hit["ok"]:
        first, last = s["bars"][0]["ts"][:10], s["bars"][-1]["ts"][:10]
        return {"bar_ts": None, "bar_close": None, "status": "needs_check",
                "snap_note": f"{hit['note']} (stored {first} → {last})"}
    return {"bar_ts": hit["bar_ts"], "bar_close": hit["close"], "snap_note": hit["note"],
            "status": "needs_check"}


def upload(data: bytes, tag: str | None = None, call: Callable | None = None, today=None) -> dict:
    from backend.system_state import is_paused
    cfg = settings()["reader"]
    if len(data) > float(cfg.get("max_image_mb", 8)) * 1024 * 1024:
        raise ValueError(f"image larger than {cfg.get('max_image_mb', 8)} MB")
    if not store.image_kind(data):
        raise ValueError("not a PNG, JPEG, GIF or WebP image")
    if is_paused():
        raise ReadLimit("the system is paused: resume it to let the AI read screenshots (or type the trade in)")
    used, limit = store.reads_today(today), int(cfg.get("max_reads_per_day", 60))
    if used >= limit:
        raise ReadLimit(f"today's {limit} screenshot reads are used up (reader.max_reads_per_day)")
    name, sha, mime = store.save_image(data)
    base = {"image_file": name, "image_sha": sha, "image_mime": mime, "tag": tag}
    return store.get_mark(store.add_mark(_read_into(base, data, mime, call)))


def error_text(exc: Exception) -> str:
    """The reader's failure in words (21 Dec 2026: only the exception's name was kept, so 14 failed
    reads said nothing about why). The API's own message, first line, without anything key-like."""
    msg = " ".join(str(exc).split())
    msg = re.sub(r"(sk-[A-Za-z0-9_-]{6})[A-Za-z0-9_-]+", r"\1…", msg)
    return f"AI could not read it: {type(exc).__name__}" + (f": {msg[:300]}" if msg else "")


def _read_into(mark: dict, data: bytes, mime: str, call: Callable | None) -> dict:
    """``mark`` + what the AI read and the snapped bar, or status error with the reason."""
    try:
        read, model = reader.read(data, mime, call)
    except Exception as exc:
        text = error_text(exc)
        log.warning("chart reader failed: %s", text)
        return {**mark, "status": "error", "ai_read": {"error": text}, "error": text}
    fields = _clean({k: read.get(k) for k in ("symbol", "timeframe", "direction", "entry_date", "entry_time",
                                              "entry_price", "stop_price")})
    out = {**mark, **fields, "ai_read": read, "read_model": model, "error": None}
    out.update(snap_fields(out))
    return out


def reread(mark_id: int, call: Callable | None = None, today=None) -> dict:
    """Read a stored screenshot again (after a failed read). Refused while paused or once today's
    allowance is used up, like an upload."""
    from backend.system_state import is_paused
    mark = store.get_mark(mark_id)
    if not mark:
        raise KeyError(mark_id)
    data = store.read_image(mark.get("image_file")) if mark.get("image_file") else None
    if not data:
        raise ValueError("this mark has no stored screenshot")
    if is_paused():
        raise ReadLimit("the system is paused: resume it to let the AI read screenshots (or type the trade in)")
    cfg = settings()["reader"]
    used, limit = store.reads_today(today), int(cfg.get("max_reads_per_day", 60))
    if used >= limit:
        raise ReadLimit(f"today's {limit} screenshot reads are used up (reader.max_reads_per_day)")
    out = _read_into({}, data, mark.get("image_mime") or "image/png", call)
    store.update_mark(mark_id, out)
    return store.get_mark(mark_id)


def add_manual(fields: dict) -> dict:
    mark = _clean(fields)
    mark.update(snap_fields(mark))
    return store.get_mark(store.add_mark(mark))


def edit(mark_id: int, fields: dict, confirm: bool = False) -> dict:
    """Change fields (re-snaps), and/or confirm. A mark is confirmed only once it points at a bar."""
    mark = store.get_mark(mark_id)
    if not mark:
        raise KeyError(mark_id)
    changes = _clean(fields)
    merged = {**mark, **changes}
    if changes or not mark.get("bar_ts"):
        changes.update(snap_fields(merged))
        merged.update(changes)
    if confirm:
        if not merged.get("bar_ts"):
            raise ValueError("can't confirm: " + (merged.get("snap_note") or "no bar matched"))
        changes["status"] = "confirmed"
    elif changes and mark.get("status") == "confirmed":
        changes["status"] = "needs_check"
    if mark.get("status") == "error" and "status" not in changes:
        changes["status"] = "needs_check"
    store.update_mark(mark_id, changes)
    return store.get_mark(mark_id)
