"""Your own market / stock views (a reminder on the Today page; nothing trades on them)."""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from backend import my_views

router = APIRouter(prefix="/api/my-views", tags=["my-views"])


class ViewBody(BaseModel):
    symbol: str
    direction: str
    note: str = ""


@router.get("")
def get_views():
    return my_views.list_views()


@router.put("")
def put_view(body: ViewBody):
    try:
        return my_views.save_view(body.symbol, body.direction, body.note)
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.delete("/{symbol}")
def remove_view(symbol: str):
    try:
        found = my_views.delete_view(symbol)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not found:
        raise HTTPException(404, "No view saved for that name")
    return {"status": "removed"}
