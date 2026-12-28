"""Auto-Tune routes (17 Dec 2026): run it, shadow a version that passed, open the pull request."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from backend.autotune import engine, promote
from backend.autotune.spec import STRATEGIES

router = APIRouter(prefix="/api/autotune", tags=["autotune"])


def _try(fn, *args):
    try:
        return fn(*args)
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))


class RunRequest(BaseModel):
    strategies: list[str] | None = Field(default=None, max_length=20)
    use_ai: bool = True
    group: Literal["live", "books"] = "live"        # 28 Dec 2026: the book strategies have their own page


class ShadowRequest(BaseModel):
    run_id: int
    strategy: str = Field(max_length=40)


class TokenRequest(BaseModel):
    token: str = Field(default="", max_length=300)


@router.get("")
def overview(group: Literal["live", "books"] = "live"):
    runs = engine.list_runs(group=group)
    return {"runs": runs, "latest": engine.get_run(runs[0]["id"]) if runs else None, "challengers": promote.list_all(group),
            "strategies": [{"key": k, "label": STRATEGIES[k]["label"]} for k in engine.active_strategies(group)],
            "github_ready": bool(promote.token()), "busy": engine.busy()}


@router.get("/runs/{run_id}")
def run(run_id: int):
    r = engine.get_run(run_id)
    if not r:
        raise HTTPException(status_code=404, detail="Run not found")
    return r


@router.post("/run")
def start(data: RunRequest):
    return {"id": _try(engine.start, data.strategies, data.use_ai, data.group), "status": "running"}


@router.post("/cancel")
def cancel():
    engine.cancel()
    return {"status": "stopping"}


@router.post("/shadow")
def shadow(data: ShadowRequest):
    return {"id": _try(promote.approve_shadow, data.run_id, data.strategy)}


@router.post("/shadow/update")
def shadow_update():
    return promote.update_all()


@router.post("/challengers/{cid}/stop")
def stop(cid: int):
    _try(promote.stop, cid)
    return {"status": "stopped"}


@router.post("/challengers/{cid}/make-live")
def make_live(cid: int):
    return {"pr_url": _try(promote.make_live, cid)}


@router.post("/github-token")
def github_token(data: TokenRequest):
    """Write only: the token is never sent back."""
    promote.save_token(data.token)
    return {"github_ready": bool(promote.token())}
