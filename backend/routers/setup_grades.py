"""Setup grades (1 Jan 2027): read-only."""

from fastapi import APIRouter

from backend import setup_grades

router = APIRouter(prefix="/api/setup-grades", tags=["setup-grades"])


@router.get("")
def grades():
    return setup_grades.overview()
