"""Chart learning API (asked 21 Dec 2026): screenshots with your trade marks → a rule → its lookalikes."""
from __future__ import annotations

import base64
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from backend.chart_learning import learn, marks, store
from backend.chart_learning.settings import load as settings

router = APIRouter(prefix="/api/chart-learning", tags=["chart-learning"])

Timeframe = Literal["1h", "4h", "day", "week"]
Direction = Literal["long", "short"]
TAG_MAX = 40


class MarkIn(BaseModel):
    symbol: str | None = None
    timeframe: Timeframe | None = None
    direction: Direction | None = None
    entry_date: str | None = None
    entry_time: str | None = None
    entry_price: float | None = None
    stop_price: float | None = None
    tag: str | None = None


class MarkEdit(MarkIn):
    confirm: bool = False


class StudyIn(BaseModel):
    direction: Direction
    timeframe: Timeframe
    market: Literal["mcx", "nse"]
    tag: str | None = None


def _public(m: dict) -> dict:
    return {k: v for k, v in m.items() if k not in ("image_sha",)}


@router.get("/status")
def status():
    cfg = settings()
    rows = store.list_marks()
    groups: dict[tuple, int] = {}
    for m in rows:
        if m["status"] == "confirmed":
            key = (m.get("market"), m.get("timeframe"), m.get("direction"), m.get("tag") or "")
            groups[key] = groups.get(key, 0) + 1
    return {"reads_today": store.reads_today(), "reads_limit": int(cfg["reader"].get("max_reads_per_day", 60)),
            "counts": {s: sum(1 for m in rows if m["status"] == s) for s in marks.STATUSES},
            "groups": [{"market": k[0], "timeframe": k[1], "direction": k[2], "tag": k[3] or None, "confirmed": n}
                       for k, n in sorted(groups.items(), key=lambda kv: -kv[1])],
            "min_marks": int(cfg["learn"].get("min_marks", 30)), "running_study": learn.running()}


@router.get("/marks")
def list_marks(status: Literal["needs_check", "confirmed", "error"] | None = None):
    return {"marks": [_public(m) for m in store.list_marks(status)]}


@router.post("/marks/upload")
async def upload(request: Request, tag: str | None = Query(None)):
    if tag and len(tag) > TAG_MAX:       # a plain message: the page can't show FastAPI's list of errors
        raise HTTPException(422, f"Tag is too long ({TAG_MAX} characters maximum)")
    data = await request.body()
    if not data:
        raise HTTPException(400, "empty file")
    try:
        return _public(marks.upload(data, tag))
    except marks.ReadLimit as exc:
        raise HTTPException(429, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/marks")
def add(data: MarkIn):
    return _public(marks.add_manual(data.model_dump()))


@router.put("/marks/{mark_id}")
def edit(mark_id: int, data: MarkEdit):
    fields = data.model_dump(exclude_unset=True)
    confirm = bool(fields.pop("confirm", False))
    try:
        return _public(marks.edit(mark_id, fields, confirm=confirm))
    except KeyError as exc:
        raise HTTPException(404, "mark not found") from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/marks/{mark_id}/reread")
def reread(mark_id: int):
    try:
        return _public(marks.reread(mark_id))
    except KeyError as exc:
        raise HTTPException(404, "mark not found") from exc
    except marks.ReadLimit as exc:
        raise HTTPException(429, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.delete("/marks/{mark_id}")
def delete(mark_id: int):
    if not store.delete_mark(mark_id):
        raise HTTPException(404, "mark not found")
    return {"deleted": mark_id}


@router.get("/marks/{mark_id}/image")
def image(mark_id: int):
    m = store.get_mark(mark_id)
    data = store.read_image(m.get("image_file")) if m else None
    if not data:
        raise HTTPException(404, "no image for this mark")
    return {"data_url": f"data:{m.get('image_mime') or 'image/png'};base64,{base64.b64encode(data).decode()}"}


@router.post("/studies")
def start_study(data: StudyIn):
    try:
        return {"id": learn.start(data.model_dump())}
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/studies")
def studies():
    return {"studies": store.list_studies(), "running": learn.running()}


@router.get("/studies/{study_id}")
def study(study_id: int):
    s = store.get_study(study_id)
    if not s:
        raise HTTPException(404, "study not found")
    return s
