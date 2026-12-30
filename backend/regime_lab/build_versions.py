"""Writes config/regime_versions.json: which regime settings each past rule version used.

Every journal record stores ``rule_version``, a hash of config/decision_engine.yaml. This walks the
file's git history, hashes each version the same way and groups them into eras with the same regime
settings. Run it again (needs the full git history) only after the regime settings change:

    python -m backend.regime_lab.build_versions
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
CONFIG = "config/decision_engine.yaml"
OUT = ROOT / "config" / "regime_versions.json"


def era_of(data: dict) -> dict:
    """The settings that decide the main regime label."""
    g, mcx = data["global"], data["instruments"].get("mcx") or {}
    return {"regime": g["regime"], "mcx_timeframe": mcx.get("regime_timeframe") or "day",
            "mcx_high_vol_trend": bool(mcx.get("regime_high_vol_trend")), "regime_4h": mcx.get("regime_4h")}


def _git(*args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, check=True).stdout


def build() -> dict:
    if _git("rev-parse", "--is-shallow-repository").decode().strip() == "true":
        raise SystemExit("needs the full git history (git fetch --unshallow)")
    eras: list[dict] = []
    versions: dict[str, int] = {}
    for commit in _git("log", "--reverse", "--format=%h", "--", CONFIG).decode().split():
        raw = _git("show", f"{commit}:{CONFIG}")
        data = yaml.safe_load(raw)
        era = era_of(data)
        if not eras or {k: v for k, v in eras[-1].items() if k != "from"} != era:
            when = _git("log", "-1", "--format=%cd", "--date=format-local:%Y-%m-%dT%H:%M:%S", commit).decode().strip()
            eras.append({"from": when, **era})
        versions.setdefault(f"v{data['version']}-{hashlib.sha256(raw).hexdigest()[:8]}", len(eras) - 1)
    return {"eras": eras, "versions": versions}


if __name__ == "__main__":
    import os
    os.environ["TZ"] = "Asia/Kolkata"
    data = build()
    OUT.write_text(json.dumps(data, indent=1) + "\n")
    print(f"{len(data['versions'])} rule versions in {len(data['eras'])} eras -> {OUT}")
