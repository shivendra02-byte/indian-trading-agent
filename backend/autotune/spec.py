"""What Auto-Tune tests: the nine strategies, their fixed one-change versions, and the settings the AI may
change (with limits). Everything is data; ``runner.py`` runs it.

A change is ``{setting: value}``. Settings starting with ``exit.`` describe the trailing stop of a futures
book (``exit.step_atr`` 0.5 = shift the stop for every 0.5 ATR in our favour) and become its
``exit_management`` block; all others are paths in the strategy's own settings block.
"""

from __future__ import annotations

import math

# The stepped stop you asked for, at three speeds. "neighbour": must also beat the live rules.
def _steps(prefix: str, extra: dict | None = None) -> list[dict]:
    e = extra or {}
    return [
        {"key": "step_050", "label": "Stop shifts 0.5 ATR for every 0.5 ATR in favour", "neighbour": "step_100",
         "set": {f"{prefix}step_atr": 0.5, f"{prefix}step_move_atr": 0.5, **e}},
        {"key": "step_050_fast", "label": "Stop shifts 0.75 ATR for every 0.5 ATR in favour (tightens)",
         "neighbour": "step_050", "set": {f"{prefix}step_atr": 0.5, f"{prefix}step_move_atr": 0.75, **e}},
        {"key": "step_100", "label": "Stop shifts 1 ATR for every 1 ATR in favour", "neighbour": "step_050",
         "set": {f"{prefix}step_atr": 1.0, f"{prefix}step_move_atr": 1.0, **e}},
    ]


_EXIT_KNOBS = {"exit.step_atr": (0.25, 2.0), "exit.step_move_atr": (0.25, 2.0), "exit.trail_atr": (1.0, 4.0),
               "exit.breakeven_at_r": (0.5, 2.0)}
_FUTURES_EXITS = [*_steps("exit."),
                  {"key": "trail_200", "label": "Trail 2 ATR instead of 1.5", "set": {"exit.trail_atr": 2.0}},
                  {"key": "breakeven_075", "label": "Stop to breakeven at 0.75R instead of 1R",
                   "set": {"exit.breakeven_at_r": 0.75}}]

STRATEGIES: dict[str, dict] = {
    "tsmom_metals": {
        "label": "Momentum 10×10, GOLDM + SILVERM", "kind": "trend", "research_key": "tsmom_metals",
        "can_go_live": True, "slow": True,
        "variants": [
            {"key": "no_2h_trail", "label": "Daily 5 ATR trail only (no 2H trail, as first backtested)", "set": {"trail": None}},
            *_steps("", {"trail": None}),
            {"key": "target_4r", "label": "Target 4R instead of 3R", "set": {"target_r": 4.0}, "neighbour": "no_target"},
            {"key": "no_target", "label": "No target, the trail alone", "set": {"target_r": None}, "neighbour": "target_4r"},
            {"key": "blend", "label": "Blended lookbacks 5 / 10 / 20", "set": {"lookback_blend": [5, 10, 20]}},
            {"key": "stop_3", "label": "Stop 3 ATR instead of 5", "set": {"stop_atr": 3.0}, "neighbour": "stop_4"},
            {"key": "stop_4", "label": "Stop 4 ATR instead of 5", "set": {"stop_atr": 4.0}, "neighbour": "stop_3"},
        ],
        "knobs": {"stop_atr": (2.0, 7.0), "target_r": (1.5, 8.0), "entry_threshold": (0.0, 0.6),
                  "breakeven_at_r": (0.5, 2.0), "short_size_mult": (0.0, 1.0), "step_atr": (0.25, 2.0),
                  "step_move_atr": (0.25, 2.0)}},
    "trend_ewma": {
        "label": "EWMA trend, 6 instruments", "kind": "trend", "research_key": "trend_ewma",
        "can_go_live": True, "slow": True,
        "variants": [
            *_steps(""),
            {"key": "target_4r", "label": "Target 4R instead of 3R", "set": {"target_r": 4.0}, "neighbour": "no_target"},
            {"key": "no_target", "label": "No target, the trail alone (the original rule)", "set": {"target_r": None},
             "neighbour": "target_4r"},
            {"key": "stop_4", "label": "Stop 4 ATR instead of 5", "set": {"stop_atr": 4.0}},
            {"key": "buffer_150", "label": "Entry buffer 1.5 ATR instead of 1", "set": {"entry_buffer_atr": 1.5}},
        ],
        "knobs": {"stop_atr": (2.0, 7.0), "target_r": (1.5, 8.0), "entry_buffer_atr": (0.0, 4.0),
                  "step_atr": (0.25, 2.0), "step_move_atr": (0.25, 2.0)}},
    "momentum": {
        "label": "Stock-futures momentum", "kind": "momentum", "block": "instruments.momentum", "can_go_live": True,
        "variants": [
            *_steps(""),
            {"key": "trail_250", "label": "Trail 2.5 ATR instead of 3", "set": {"trail_atr": 2.5}},
            {"key": "stop_250", "label": "First stop 2.5 ATR instead of 2", "set": {"stop_atr": 2.5}},
            {"key": "touch_050", "label": "Looser pullback: within 0.5 ATR of the 20 EMA", "set": {"pullback_touch_atr": 0.5}},
        ],
        "knobs": {"trail_atr": (1.5, 5.0), "stop_atr": (1.0, 4.0), "pullback_touch_atr": (0.1, 1.0),
                  "structure_bars": (3, 12), "top_n": (5, 20), "max_hold_days": (20, 120), "step_atr": (0.25, 2.0),
                  "step_move_atr": (0.25, 2.0)}},
    "option_spreads": {
        "label": "Option spreads (live intraday rules)", "kind": "spreads", "block": "instruments.option_spreads",
        "can_go_live": True,
        "variants": [
            {"key": "step_050r", "label": "Stop shifts 0.5R for every 0.5R of profit", "set": {"step_trail_r": 0.5},
             "test_only": "a spread has no stop in ATR; the live spread follower doesn't support a stepped stop yet",
             "neighbour": "step_100r"},
            {"key": "step_100r", "label": "Stop shifts 1R for every 1R of profit", "set": {"step_trail_r": 1.0},
             "test_only": "the live spread follower doesn't support a stepped stop yet", "neighbour": "step_050r"},
            {"key": "tp_40", "label": "Take profit at 40% of the credit instead of 50%", "set": {"take_profit_pct": 40}},
            {"key": "tp_65", "label": "Take profit at 65% of the credit instead of 50%", "set": {"take_profit_pct": 65}},
            {"key": "stop_200", "label": "Stop at 2× the credit instead of 1.5×", "set": {"stop_multiple": 2.0}},
            {"key": "delta_010", "label": "Short leg further out (delta 0.10–0.15)", "set": {"short_delta": [0.10, 0.15]}},
        ],
        "knobs": {"take_profit_pct": (25, 80), "stop_multiple": (1.25, 3.0), "min_credit_ratio_single": (0.08, 0.25),
                  "min_credit_ratio": (0.10, 0.30), "max_vix": (14.0, 30.0)}},
    "trend_spreads": {
        "label": "Bull put / bear call at 10% credit (live setting)", "kind": "spreads", "trend_only": True,
        "block": "instruments.option_spreads", "can_go_live": True,
        "shared": {"take_profit_pct", "stop_multiple", "short_delta", "max_vix"},   # also used by the iron condors
        "variants": [
            {"key": "credit_12", "label": "Minimum credit 12% instead of 10%", "set": {"min_credit_ratio_single": 0.12},
             "neighbour": "credit_11"},
            {"key": "credit_11", "label": "Minimum credit 11% instead of 10%", "set": {"min_credit_ratio_single": 0.11},
             "neighbour": "credit_12"},
            {"key": "step_050r", "label": "Stop shifts 0.5R for every 0.5R of profit", "set": {"step_trail_r": 0.5},
             "test_only": "the live spread follower doesn't support a stepped stop yet"},
            {"key": "tp_65", "label": "Take profit at 65% of the credit instead of 50%", "set": {"take_profit_pct": 65}},
            {"key": "stop_200", "label": "Stop at 2× the credit instead of 1.5×", "set": {"stop_multiple": 2.0}},
        ],
        "knobs": {"take_profit_pct": (25, 80), "stop_multiple": (1.25, 3.0), "min_credit_ratio_single": (0.08, 0.25),
                  "max_vix": (14.0, 30.0)}},
    "mcx_1h": {
        "label": "MCX 1H futures", "kind": "mcx", "block": "instruments.mcx", "can_go_live": True,
        "variants": [
            *_FUTURES_EXITS,
            {"key": "single_trade", "label": "One open trade per commodity (no add-ons, no second trade)",
             "set": {"add_after_breakeven": False, "second_trade.enabled": False}},
        ],
        "knobs": {**_EXIT_KNOBS, "one_lot_max_risk_pct": (1.0, 3.5)}},
    "stock_futures_1h": {
        "label": "1H stock futures", "kind": "proxy", "segment": "stock_futures_proxy", "block": "instruments.stock_futures",
        "exclude_setups": ["pullback_wide"], "can_go_live": True,
        "variants": [
            *_FUTURES_EXITS,
            {"key": "stop_floor", "label": "No stop closer than 0.5 daily ATR", "set": {"min_stop_daily_atr": 0.5}},
        ],
        "knobs": {**_EXIT_KNOBS, "min_stop_daily_atr": (0.25, 1.5)}},
    "sweep_trend": {
        "label": "Liquidity sweep (trend version)", "kind": "proxy", "segment": "sweep_proxy",
        "block": "instruments.stock_futures", "base": {"liquidity_sweep.setups": ["sweep_trend"]},
        "can_go_live": False, "why_not_live": "this strategy is retired; bringing it back is a separate decision",
        "variants": [
            *_FUTURES_EXITS,
            {"key": "confirm", "label": "Enter only after the next 1H bar confirms", "set": {"liquidity_sweep.entry": "confirm"}},
        ],
        "knobs": {**_EXIT_KNOBS, "liquidity_sweep.volume_mult": (1.0, 3.0), "liquidity_sweep.target_r": (1.0, 4.0),
                  "liquidity_sweep.min_depth_atr": (0.05, 0.3)}},
    "pullback_wide": {
        "label": "Wide pullback (stock futures)", "kind": "proxy", "segment": "stock_futures_proxy",
        "block": "instruments.stock_futures", "only_setups": ["pullback_wide"],
        "can_go_live": False, "why_not_live": "this setup is shadow on stock futures; making it live again is a separate decision",
        "variants": [
            *_FUTURES_EXITS,
            {"key": "low_stop", "label": "Stop under the pullback's own low",
             "set": {"strategies.pullback_wide.stop": "pullback_low"}},
        ],
        "knobs": {**_EXIT_KNOBS, "strategies.pullback_wide.touch_tolerance_atr": (0.1, 1.0)}},
}
INTEGER = {"structure_bars", "top_n", "max_hold_days"}


def check_change(key: str, change: dict, max_changes: int = 2) -> dict:
    """An AI suggestion, cleaned: only the strategy's own settings, only numbers inside their limits."""
    spec = STRATEGIES[key]
    if not isinstance(change, dict) or not 1 <= len(change) <= max_changes:
        raise ValueError(f"1 to {max_changes} changes expected")
    out = {}
    for name, value in change.items():
        if name not in spec["knobs"]:
            raise ValueError(f"{name} is not a setting Auto-Tune may change")
        lo, hi = spec["knobs"][name]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not lo <= value <= hi:
            raise ValueError(f"{name} must be a number between {lo} and {hi}")
        out[name] = int(value) if name in INTEGER else float(value)
    if any(k.endswith("step_move_atr") for k in out) and not any(k.endswith("step_atr") for k in out):
        raise ValueError("step_move_atr needs step_atr")
    return out


def step_is_test_only(key: str, change: dict) -> str | None:
    """Why this change can't go live from here, or None."""
    spec = STRATEGIES[key]
    if not spec["can_go_live"]:
        return spec["why_not_live"]
    if "step_trail_r" in change:
        return "the live spread follower doesn't support a stepped stop yet"
    shared = set(change) & set(spec.get("shared") or ())
    if shared:
        return f"{', '.join(sorted(shared))} is shared with the iron condors; tune it under Option spreads"
    return None


def exit_rule(change: dict, live_rule: dict) -> dict | None:
    """The ``exit_management`` block for a change's ``exit.*`` settings (None = it has none)."""
    part = {k[5:]: v for k, v in change.items() if k.startswith("exit.")}
    if not part:
        return None
    if part.get("step_atr"):
        return {"mode": "step_trail", "step_atr": part["step_atr"],
                "step_move_atr": part.get("step_move_atr") or part["step_atr"]}
    rule = {k: v for k, v in {**live_rule, **part, "mode": "breakeven_trail"}.items() if not k.startswith("step_")}
    if rule.get("trail_start_r", 1.0) < rule.get("breakeven_at_r", 1.0):
        rule["trail_start_r"] = rule["breakeven_at_r"]
    return rule


def overrides(key: str, change: dict, live_rule: dict | None = None) -> dict:
    """Dotted decision-engine paths for a change (futures, MCX, momentum, spreads)."""
    spec = STRATEGIES[key]
    out = {}
    for name, value in change.items():
        if name.startswith("exit."):
            continue
        out[name if name.startswith("strategies.") else f"{spec['block']}.{name}"] = value
    rule = exit_rule(change, live_rule or {})
    if rule:
        out[f"{spec['block']}.exit_management"] = rule
    return out
