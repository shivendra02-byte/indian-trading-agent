"""Would today's rules allow this setup in this regime? A copy for the report: the live gates stay where they are.

None = the setup is not gated by a regime label (or not by one this report rebuilds)."""

from __future__ import annotations

from backend.decision.config import get_config
from backend.signals.regime import HIGH_VOL, direction
from backend.signals.setups import block_matches

SWEEP, EXPANSION, TREND_PULLBACK = "sweep_range", "expansion_breakout", "trend_pullback"


def _side(row: dict) -> int:
    return 1 if row["direction"] == "long" else -1


def _base(setup: str) -> str:
    s = get_config().strategies.get(setup)
    return ((s.model_extra or {}).get("base") if s else None) or setup


def _with_trend(row: dict, fully: bool = True) -> bool:
    """The higher timeframe agrees; signals without one stored use the label with High Vol ignored."""
    if row.get("htf") is not None:
        return row["htf"] * _side(row) >= 1
    return direction(row["gate"]["trend"]) == ("up" if _side(row) > 0 else "down")


def source(row: dict) -> str:
    """Whose label decides: the market's (``gate``) or the instrument's ``own``."""
    return "own" if row["setup"] in (SWEEP, EXPANSION, TREND_PULLBACK) else "gate"


def allowed(row: dict, label: str | None) -> bool | None:
    if label is None:
        return None
    if row["group"] == "Option spreads":
        if row["source"] != "option_spreads":
            return None                                   # shadow books: gated by their own 2H label
        kind, d = row["setup"], direction(label)
        return label == "SIDEWAYS" if kind == "iron_condor" else d == "up" if kind in ("bull_put", "bull_call") else d == "down"
    setup, base = row["setup"], _base(row["setup"])
    inst = get_config().instrument(row["segment"])
    extra = inst.model_extra or {}
    if setup in (SWEEP, EXPANSION):
        block = extra.get("liquidity_sweep" if setup == SWEEP else "expansion_breakout") or {}
        wanted = block.get("range_regimes" if setup == SWEEP else "regimes") or ["SIDEWAYS" if setup == SWEEP else "UNSTABLE"]
        return label in wanted
    if base not in ("breakout", "pullback", "range_reversal"):
        return None
    if any(block_matches(b, setup, base, row["direction"], label, row["symbol"]) for b in extra.get("blocked_setups") or ()):
        return False
    perms = get_config().global_.permissions.get(label) or {}
    rule = perms.get(setup) or perms.get(base)
    if rule and row["direction"] in rule.directions:
        return not rule.with_trend_only or _with_trend(row)
    shorts = extra.get("breakdown_shorts") or {}
    if base == "breakout" and row["direction"] == "short" and shorts.get("enabled") and label in (shorts.get("extra_regimes") or []):
        return _with_trend(row)
    return False


def alternative(row: dict, name: str) -> str | None:
    return row[source(row)].get(name) if row.get(source(row)) else None


__all__ = ["allowed", "alternative", "source", "HIGH_VOL"]
