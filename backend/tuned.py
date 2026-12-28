"""Changes approved from Auto-Tune (17 Dec 2026): ``config/tuned.yaml``.

The live rules stay in ``config/decision_engine.yaml`` and ``config/research.yaml``. A change you make
live from the Auto-Tune page arrives as a pull request that adds one entry here, so it is small to
review and easy to undo (delete the entry). Format::

    decision_engine:            # dotted path → value, applied on top of decision_engine.yaml
      - {id: t12, strategy: mcx, note: "...", set: {instruments.mcx.exit_management: {...}}}
    research:                   # settings of one research strategy
      - {id: t13, strategy: trend_ewma, note: "...", set: {step_atr: 0.5}}

    books:                      # settings of one "Strategy from Books" strategy (28 Dec 2026)
      - {id: t14, strategy: first_touch, note: "...", set: {gap_bars: 30}}

Open trades keep the rules they started with: journal and momentum trades store their exit rule, and a
research change counts only for trades entered after the server first saw the entry
(``effective_from()``).
"""

from __future__ import annotations

import copy
import os
from datetime import date, timedelta
from pathlib import Path

import yaml

DEFAULT_PATH = Path(__file__).resolve().parents[1] / "config" / "tuned.yaml"
SECTIONS = ("decision_engine", "research", "books")


def path() -> Path:
    return Path(os.getenv("TRADINGAGENTS_TUNED_CONFIG") or DEFAULT_PATH)


def stamp() -> float | None:
    p = path()
    return p.stat().st_mtime if p.exists() else None


def parse(text: str) -> dict:
    data = yaml.safe_load(text) or {}
    if not isinstance(data, dict) or set(data) - set(SECTIONS):
        raise ValueError(f"tuned.yaml: only the sections {SECTIONS} are allowed")
    out = {}
    for sec in SECTIONS:
        rows = data.get(sec) or []
        for e in rows:
            if not isinstance(e, dict) or not e.get("id") or not isinstance(e.get("set"), dict) or not e["set"]:
                raise ValueError(f"tuned.yaml: every {sec} entry needs id and set")
            if sec != "decision_engine" and not e.get("strategy"):
                raise ValueError(f"tuned.yaml: a {sec} entry needs strategy")
        out[sec] = rows
    return out


def entries(section: str, strategy: str | None = None) -> list[dict]:
    p = path()
    if not p.exists():
        return []
    rows = parse(p.read_text())[section]
    return [e for e in rows if strategy is None or e.get("strategy") == strategy]


def _copy(x):
    """A full copy that also separates YAML anchors (a shared block would change in both books)."""
    return {k: _copy(v) for k, v in x.items()} if isinstance(x, dict) else [_copy(v) for v in x] if isinstance(x, list) else x


def apply(data: dict, changes: dict) -> dict:
    """``data`` with each dotted path set (a copy; missing parents are an error, so a typo can't pass)."""
    out = _copy(data)
    for dotted, value in changes.items():
        node, parts = out, dotted.split(".")
        for key in parts[:-1]:
            if not isinstance(node.get(key), dict):
                raise KeyError(f"unknown setting {dotted}")
            node = node[key]
        node[parts[-1]] = copy.deepcopy(value)
    return out


def effective_from(entry_id: str) -> str:
    """The first entry date a research change counts for: the day after this server first saw it."""
    from backend.db import get_setting, set_setting
    key = f"tuned_from:{entry_id}"
    day = get_setting(key)
    if not day:
        day = (date.today() + timedelta(days=1)).isoformat()
        set_setting(key, day)
    return day
