"""config/chart_learning.yaml (re-read when it changes; ``TRADINGAGENTS_CHART_LEARNING_CONFIG`` for tests)."""
from __future__ import annotations

import copy
import os
import threading
from pathlib import Path

import yaml

DEFAULT_PATH = Path(__file__).resolve().parents[2] / "config" / "chart_learning.yaml"
_lock = threading.Lock()
_cache: dict = {"path": None, "mtime": None, "data": None}
_override: dict | None = None

TIMEFRAMES = ("1h", "4h", "day", "week")


def _path() -> Path:
    return Path(os.getenv("TRADINGAGENTS_CHART_LEARNING_CONFIG") or DEFAULT_PATH)


def load() -> dict:
    if _override is not None:
        return copy.deepcopy(_override)
    path = _path()
    mtime = path.stat().st_mtime if path.exists() else None
    with _lock:
        if _cache["path"] != path or _cache["mtime"] != mtime:
            data = yaml.safe_load(path.read_text()) if path.exists() else {}
            for tf in TIMEFRAMES:
                if tf not in (data or {}).get("timeframes", {}):
                    raise ValueError(f"chart_learning.yaml: timeframes.{tf} missing")
            _cache.update(path=path, mtime=mtime, data=data or {})
        return copy.deepcopy(_cache["data"])


def set_override(data: dict | None) -> None:
    """Tests: use ``data`` instead of the file (None = back to the file)."""
    global _override
    _override = copy.deepcopy(data) if data is not None else None
