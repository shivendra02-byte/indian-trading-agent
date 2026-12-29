"""Settings of the book strategies: config/books.yaml plus the changes approved from Auto-Tune (config/tuned.yaml)."""

from __future__ import annotations

import copy
import os
from pathlib import Path

import yaml

DEFAULT_PATH = Path(__file__).resolve().parents[2] / "config" / "books.yaml"
_cache: dict = {"key": None, "data": None}
_override: dict | None = None


def _path() -> Path:
    return Path(os.getenv("TRADINGAGENTS_BOOKS_CONFIG") or DEFAULT_PATH)


def load() -> dict:
    if _override is not None:
        return copy.deepcopy(_override)
    path = _path()
    key = (str(path), path.stat().st_mtime)
    if _cache["key"] != key:
        data = yaml.safe_load(path.read_text())
        # a test copy (28 Dec 2026): the settings of ``copy_of`` with a few changed, its own journal and account.
        # ``live`` is never inherited: a copy is research unless it says so itself.
        data["strategies"] = {k: {**data["strategies"][s["copy_of"]], "live": None, **s} if s.get("copy_of") else s
                              for k, s in data["strategies"].items()}
        _cache.update(key=key, data=data)
    return copy.deepcopy(_cache["data"])


def set_override(data: dict | None) -> None:
    """Tests: use ``data`` instead of the file (None = back to the file)."""
    global _override
    _override = copy.deepcopy(data) if data is not None else None


def strategy(key: str) -> dict:
    """One strategy's settings with the shared block of its kind (``account``) and every approved change."""
    data = load()
    s = data["strategies"].get(key)
    if s is None:
        raise KeyError(f"unknown book strategy {key}")
    if _override is None and _path() == DEFAULT_PATH:
        from backend import tuned
        for e in tuned.entries("books", key):
            s = with_change(s, e["set"])
    return {**s, "key": key, "account": data[s["kind"]]}


def with_change(s: dict, change: dict) -> dict:
    """A copy of ``s`` with an Auto-Tune change: ``exit.*`` rebuilds the exit rule, ``skip`` adds to the blocks."""
    from backend.autotune.spec import exit_rule
    out = copy.deepcopy(s)
    for k, v in change.items():
        if k == "skip":
            out["skip"] = [*(out.get("skip") or []), *copy.deepcopy(v)]
        elif not k.startswith("exit."):
            out[k] = copy.deepcopy(v)
    rule = exit_rule(change, s["exit"]) if s.get("exit") else None
    if rule:
        out["exit"] = rule
    return out


def rule_of(key: str, s: dict) -> str:
    """The rule a strategy runs: its own, or the one it is a test copy of."""
    return s.get("copy_of") or key


def skipped(s: dict, *, symbol: str, regime: str | None) -> bool:
    return any(b.get("symbol", symbol) == symbol and b.get("regime", regime) == regime for b in s.get("skip") or ())


def keys(kind: str | None = None, enabled_only: bool = False) -> list[str]:
    return [k for k, s in load()["strategies"].items()
            if (kind is None or s["kind"] == kind) and (not enabled_only or s.get("enabled"))]
