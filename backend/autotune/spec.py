"""What Auto-Tune tests: the nine strategies (dip in a winner added 28 Dec 2026; triangles added 24 Dec 2026; seven from 18 Dec; nine until 18 Dec 2026: the liquidity sweep's trend version and the wide pullback were dropped), their fixed one-change versions, and the settings the AI may
change (with limits). Everything is data; ``runner.py`` runs it.

A change is ``{setting: value}``. Settings starting with ``exit.`` describe the trailing stop of a futures
book (``exit.step_atr`` 0.5 = shift the stop for every 0.5 ATR in our favour) and become its
``exit_management`` block; all others are paths in the strategy's own settings block.

``skip`` (17 Dec 2026) leaves trades out: a list of ``{setup, direction, symbol, regime}`` (any of them),
e.g. ``{"skip": [{"setup": "breakout", "direction": "long"}]}``. It becomes the same block the live scan
reads (``blocked_setups`` / ``blocked_strategies``; for a trend book its instruments and sides).

``knobs``: what the AI may change, as (lowest, highest) or a list of allowed values. ``skip`` in a strategy:
the values the AI may leave out. ``rules``: the entry rules in plain words, for the AI.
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
                  {"key": "trail_050", "label": "Trail 0.5 ATR instead of 1.5", "set": {"exit.trail_atr": 0.5}},
                  {"key": "breakeven_075", "label": "Stop to breakeven at 0.75R instead of 1R",
                   "set": {"exit.breakeven_at_r": 0.75}}]



def _skip(key: str, label: str, *blocks: dict) -> dict:
    return {"key": key, "label": label, "set": {"skip": list(blocks)}}


_SIDES = [_skip("long_only", "Longs only", {"direction": "short"}), _skip("short_only", "Shorts only", {"direction": "long"})]
_REGIMES = ["STRONG_UP", "MODERATE_UP", "SIDEWAYS", "MODERATE_DOWN", "STRONG_DOWN", "HIGH_VOL"]
_BOTH = ["long", "short"]
_METALS = ["GOLDM", "SILVERM"]
_FUTURES_RULES = (
    "Signals on completed 1H bars. Setups: pullback (price dips to the 20 EMA in a trend and a rejection candle closes "
    "back; pullback_wide = a looser version), breakout (close beyond the 20-bar high/low on higher volume; a short is a "
    "breakdown; breakout_10 = the same on 10 bars), range_reversal (fade the edge of a range, sideways market only). "
    "Blocking pullback or breakout also blocks its looser version. Stop beyond the last swing + 0.25 ATR, target at least "
    "min_rr before the next level. Entry: limit at the signal close for 2 bars. ")
_SPREAD_RULES = (
    "The index's daily regime picks the spread: uptrend = bull put, downtrend = bear call, sideways = iron condor (cheap "
    "volatility can turn a trend spread into a debit spread). Trend entry: 4H trend check, then a 1H pullback to the 20 EMA "
    "or a close through the last swing, then the first 15-minute close beyond the last 3 bars. Condor entry: a 1H rejection "
    "at the edge of the range. 1R = the loss at the stop. ")
_SPREAD_ENTRIES = [
    # 23 Dec 2026: the live rules dropped the higher-lows check, so the test now puts it back
    {"key": "h4_strict", "label": "4H trend with the higher-lows check", "set": {"intraday.h4_structure": True},
     "neighbour": "h1_trend"},
    {"key": "h1_trend", "label": "1H trend check instead of 4H",
     "set": {"intraday.h4_check": False, "intraday.h1_trend_check": True}, "neighbour": "h4_strict"},
]
_SPREAD_KNOBS = {"intraday.h4_structure": [True, False], "intraday.h4_check": [True, False],
                 "intraday.h1_trend_check": [True, False], "intraday.trigger_tf": ["15m", "1h"],
                 "intraday.pullback_bars": (3, 14), "intraday.pullback_touch_atr": (0.1, 1.0),
                 "intraday.trigger_lookback": (2, 6)}
_TIMING_KNOBS = {"strategies.pullback.touch_tolerance_atr": (0.1, 1.0), "strategies.pullback.min_rr": (1.0, 3.0),
                 "strategies.breakout.volume_multiplier": (1.0, 2.5), "strategies.breakout.lookback": (10, 40),
                 "strategies.breakout.min_rr": (1.0, 3.0)}
STRATEGIES: dict[str, dict] = {
    "tsmom_metals": {
        "label": "Momentum 10×10, GOLDM + SILVERM", "kind": "trend", "research_key": "tsmom_metals",
        "can_go_live": True, "slow": True, "skip": {"symbol": _METALS, "direction": _BOTH},
        "rules": "Weekly, on daily bars: the average sign of 10 blocks of 10 days of volatility-scaled returns. Above "
                 "entry_threshold = long, below minus it = short, between = flat. Entry at the next open, stop stop_atr ATR(33).",
        "variants": [
            {"key": "threshold_010", "label": "Weaker signal is enough: 0.1 instead of 0.2", "set": {"entry_threshold": 0.1}},
            {"key": "threshold_040", "label": "Stronger signal needed: 0.4 instead of 0.2", "set": {"entry_threshold": 0.4}},
            *_SIDES,
            _skip("no_silver", "Gold only", {"symbol": "SILVERM"}), _skip("no_gold", "Silver only", {"symbol": "GOLDM"}),
            {"key": "no_2h_trail", "label": "Daily 5 ATR trail only (no 2H trail, as first backtested)", "set": {"trail": None}},
            *_steps("", {"trail": None}),
            {"key": "target_4r", "label": "Target 4R instead of 3R", "set": {"target_r": 4.0}, "neighbour": "no_target"},
            {"key": "no_target", "label": "No target, the trail alone", "set": {"target_r": None}, "neighbour": "target_4r"},
            {"key": "blend", "label": "Blended lookbacks 5 / 10 / 20", "set": {"lookback_blend": [5, 10, 20]}},
            {"key": "stop_3", "label": "Stop 3 ATR instead of 5", "set": {"stop_atr": 3.0}, "neighbour": "stop_4"},
            {"key": "stop_4", "label": "Stop 4 ATR instead of 5", "set": {"stop_atr": 4.0}, "neighbour": "stop_3"},
            {"key": "trail_050", "label": "From +1R: stop to breakeven, then trail 0.5 daily ATR (2H trail kept)",
             "set": {"trail_atr": 0.5}},
        ],
        "knobs": {"stop_atr": (2.0, 7.0), "target_r": (1.5, 8.0), "entry_threshold": (0.0, 0.6), "block_days": (5, 20), "blocks": (5, 20),
                  "breakeven_at_r": (0.5, 2.0), "short_size_mult": (0.0, 1.0), "step_atr": (0.25, 2.0),
                  "step_move_atr": (0.25, 2.0)}},
    "trend_ewma": {
        "label": "EWMA trend, commodities, buys only", "kind": "trend", "research_key": "trend_ewma",
        "can_go_live": True, "slow": True,
        "skip": {"symbol": [*_METALS, "CRUDEOILM", "NATGASMINI"]},
        "rules": "On daily bars, buys only (since 28 Dec 2026; sells and the indices lost): long when the fast EWMA is above the "
                 "slow EWMA by entry_buffer_atr ATR; entry at the next open; trailing stop stop_atr ATR(33).",
        "variants": [
            {"key": "slow_200", "label": "Slow average 200 days instead of 250", "set": {"slow": 200}, "neighbour": "slow_150"},
            {"key": "slow_150", "label": "Slow average 150 days instead of 250", "set": {"slow": 150}, "neighbour": "slow_200"},
            {"key": "buffer_050", "label": "Entry buffer 0.5 ATR instead of 1", "set": {"entry_buffer_atr": 0.5}},
            {"key": "with_shorts", "label": "Sells too, as before 28 Dec 2026", "set": {"short_enabled": True}},
            {"key": "with_indices", "label": "NIFTY and BANKNIFTY too, as before 28 Dec 2026",
             "set": {"instruments": [*_METALS, "CRUDEOILM", "NATGASMINI", "NIFTY", "BANKNIFTY"]}},
            _skip("no_energy", "Without crude and natural gas", {"symbol": "CRUDEOILM"}, {"symbol": "NATGASMINI"}),
            *_steps(""),
            {"key": "target_4r", "label": "Target 4R instead of 3R", "set": {"target_r": 4.0}, "neighbour": "no_target"},
            {"key": "no_target", "label": "No target, the trail alone (the original rule)", "set": {"target_r": None},
             "neighbour": "target_4r"},
            {"key": "stop_3", "label": "Stop 3 ATR instead of 5", "set": {"stop_atr": 3.0}, "neighbour": "stop_4"},
            {"key": "stop_4", "label": "Stop 4 ATR instead of 5", "set": {"stop_atr": 4.0}, "neighbour": "stop_3"},
            {"key": "base_metals", "label": "Zinc and copper too (29 Dec 2026, for more trades)",
             "set": {"instruments": [*_METALS, "CRUDEOILM", "NATGASMINI", "ZINCMINI", "COPPER"]}},
            {"key": "trail_050", "label": "From +1R: stop to breakeven, then trail 0.5 ATR", "set": {"trail_atr": 0.5}},
            {"key": "buffer_150", "label": "Entry buffer 1.5 ATR instead of 1", "set": {"entry_buffer_atr": 1.5}},
        ],
        "knobs": {"stop_atr": (2.0, 7.0), "target_r": (1.5, 8.0), "entry_buffer_atr": (0.0, 4.0), "fast": (5, 60), "slow": (100, 300),
                  "step_atr": (0.25, 2.0), "step_move_atr": (0.25, 2.0)}},
    "momentum": {
        "label": "Stock-futures momentum", "kind": "momentum", "block": "instruments.momentum", "can_go_live": True,
        "rules": "Weekly rank of F&O stocks by return over lookbacks_days (leaving out the last skip_days) minus NIFTY's; the "
                 "top_n strongest can be bought. Entry: daily trend up, then on 1H bars a touch of the 20 EMA within "
                 "pullback_bars and the first close above the last structure_bars highs. At most 3 positions a side.",
        "variants": [
            *_steps(""),
            {"key": "trail_250", "label": "Trail 2.5 ATR instead of 3", "set": {"trail_atr": 2.5}},
            {"key": "trail_050", "label": "Trail 0.5 ATR instead of 3", "set": {"trail_atr": 0.5}},
            {"key": "stop_250", "label": "First stop 2.5 ATR instead of 2", "set": {"stop_atr": 2.5}},
            {"key": "touch_050", "label": "Looser pullback: within 0.5 ATR of the 20 EMA", "set": {"pullback_touch_atr": 0.5}},
            {"key": "structure_3", "label": "Enter above the last 3 bars instead of 5", "set": {"structure_bars": 3}},
            {"key": "structure_8", "label": "Enter above the last 8 bars instead of 5", "set": {"structure_bars": 8}},
            {"key": "top_5", "label": "Only the 5 strongest stocks instead of 10", "set": {"top_n": 5}},
            {"key": "rank_126", "label": "Rank on the 6-month return only", "set": {"lookbacks_days": [126]}},
            {"key": "both_sides", "label": "Short the weakest stocks too", "set": {"short_enabled": True}},
        ],
        "knobs": {"trail_atr": (1.5, 5.0), "stop_atr": (1.0, 4.0), "pullback_touch_atr": (0.1, 1.0),
                  "structure_bars": (3, 12), "top_n": (5, 20), "max_hold_days": (20, 120), "pullback_bars": (4, 16),
                  "skip_days": (0, 30), "short_enabled": [True, False], "step_atr": (0.25, 2.0),
                  "step_move_atr": (0.25, 2.0)}},
    "option_spreads": {
        "label": "Option spreads (live intraday rules)", "kind": "spreads", "block": "instruments.option_spreads",
        "can_go_live": True, "rules": _SPREAD_RULES,
        "skip": {"setup": ["bull_put", "bear_call", "iron_condor", "bull_call", "bear_put"],
                 "symbol": ["NIFTY", "BANKNIFTY", "SENSEX"], "regime": _REGIMES},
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
            *_SPREAD_ENTRIES,
            _skip("no_condor", "No iron condors", {"setup": "iron_condor"}),
            _skip("no_debit", "No debit spreads", {"setup": "bull_call"}, {"setup": "bear_put"}),
            _skip("no_banknifty", "Without BANKNIFTY", {"symbol": "BANKNIFTY"}),
            _skip("no_sensex", "Without SENSEX", {"symbol": "SENSEX"}),
        ],
        "knobs": {"take_profit_pct": (25, 80), "stop_multiple": (1.25, 3.0), "min_credit_ratio_single": (0.08, 0.25),
                  "min_credit_ratio": (0.10, 0.30), "max_vix": (14.0, 30.0), **_SPREAD_KNOBS,
                  "intraday.range_bars": (15, 60), "intraday.range_edge_pct": (10, 35)}},
    "trend_spreads": {
        "label": "Bull put / bear call at 12% credit (live setting)", "kind": "spreads", "trend_only": True,
        "block": "instruments.option_spreads", "can_go_live": True, "rules": _SPREAD_RULES + "Only bull puts and bear calls count here.",
        "skip": {"setup": ["bull_put", "bear_call"], "symbol": ["NIFTY", "BANKNIFTY", "SENSEX"], "regime": _REGIMES},
        "shared": {"take_profit_pct", "stop_multiple", "short_delta", "max_vix"},   # also used by the iron condors
        "variants": [
            {"key": "credit_10", "label": "Minimum credit 10% instead of 12%", "set": {"min_credit_ratio_single": 0.10},
             "neighbour": "credit_11"},
            {"key": "credit_11", "label": "Minimum credit 11% instead of 12%", "set": {"min_credit_ratio_single": 0.11},
             "neighbour": "credit_10"},
            {"key": "credit_15", "label": "Minimum credit 15% instead of 12%", "set": {"min_credit_ratio_single": 0.15}},
            {"key": "step_050r", "label": "Stop shifts 0.5R for every 0.5R of profit", "set": {"step_trail_r": 0.5},
             "test_only": "the live spread follower doesn't support a stepped stop yet"},
            {"key": "tp_65", "label": "Take profit at 65% of the credit instead of 50%", "set": {"take_profit_pct": 65}},
            {"key": "stop_200", "label": "Stop at 2× the credit instead of 1.5×", "set": {"stop_multiple": 2.0}},
            *_SPREAD_ENTRIES,
            _skip("no_bear_call", "Bull puts only", {"setup": "bear_call"}),
            _skip("no_bull_put", "Bear calls only", {"setup": "bull_put"}),
            _skip("no_sensex", "Without SENSEX", {"symbol": "SENSEX"}),
        ],
        "knobs": {"take_profit_pct": (25, 80), "stop_multiple": (1.25, 3.0), "min_credit_ratio_single": (0.08, 0.25),
                  "max_vix": (14.0, 30.0), **_SPREAD_KNOBS}},
    "mcx_1h": {
        "label": "MCX 1H futures", "kind": "mcx", "block": "instruments.mcx", "can_go_live": True,
        "strategies": ["pullback", "pullback_wide", "breakout", "breakout_10", "range_reversal", "mcx_trend"],
        "rules": _FUTURES_RULES + "Also mcx_trend (4H trend, 2H pullback, 1H trigger) and rsi14_fade / rsi2_fade (daily RSI "
                 "extreme, 1H reversal, only with the 200-day average). The market regime is each commodity's own on 4H bars. "
                 "Since 18 Dec 2026, expansion_breakout: only in an UNSTABLE 4H regime, a 4-bar 1H coil at most 2 ATR "
                 "wide, then a close beyond the 10-bar high/low on 1.5x the same hour's volume, in the outer quarter of "
                 "the bar, at most 1 ATR beyond the coil; stop beyond the coil, target 2R.",
        "skip": {"setup": ["pullback", "pullback_wide", "breakout", "breakout_10", "range_reversal", "mcx_trend",
                           "rsi14_fade", "rsi2_fade", "expansion_breakout"],
                 "direction": _BOTH, "symbol": [*_METALS, "CRUDEOILM", "NATGASMINI", "ZINCMINI"],
                 "regime": [*_REGIMES, "UNSTABLE"]},
        "variants": [
            *_FUTURES_EXITS,
            {"key": "single_trade", "label": "One open trade per commodity (no add-ons, no second trade)",
             "set": {"add_after_breakeven": False, "second_trade.enabled": False}},
            _skip("no_breakout", "No breakouts or breakdowns", {"setup": "breakout"}),
            _skip("no_pullback", "No pullbacks", {"setup": "pullback"}),
            _skip("no_mcx_trend", "No trend pullbacks (4H/2H/1H)", {"setup": "mcx_trend"}),
            _skip("no_range", "No range reversals", {"setup": "range_reversal"}),
            _skip("no_rsi", "No RSI fades", {"setup": "rsi14_fade"}, {"setup": "rsi2_fade"}),
            _skip("no_expansion", "No expansion breakouts (live since 18 Dec)", {"setup": "expansion_breakout"}),
            {"key": "expansion_vol_12", "label": "Expansion breakout volume 1.2× instead of 1.5×",
             "set": {"expansion_breakout.volume_mult": 1.2}},
            *_SIDES,
            *[_skip(f"no_{s.lower()}", f"Without {s}", {"symbol": s})
              for s in (*_METALS, "CRUDEOILM", "NATGASMINI", "ZINCMINI")],
        ],
        "knobs": {**_EXIT_KNOBS, "one_lot_max_risk_pct": (1.0, 3.5), **_TIMING_KNOBS,
                  "expansion_breakout.volume_mult": (1.0, 2.5), "expansion_breakout.box_max_atr": (1.0, 3.0),
                  "expansion_breakout.box_bars": [3, 4, 5, 6], "expansion_breakout.max_extension_atr": (0.5, 2.0)}},
    "stock_futures_1h": {
        "label": "1H stock futures", "kind": "proxy", "segment": "stock_futures_proxy", "block": "instruments.stock_futures",
        "can_go_live": True,
        "strategies": ["pullback", "breakout", "breakout_10", "range_reversal"],
        "rules": _FUTURES_RULES + "About 200 F&O stocks, the best 2 signals per hour by score. The regime is NIFTY's daily one. "
                 "Since 18 Dec 2026: pullback and breakout longs only in the 20 stocks beating NIFTY most over 63 days, "
                 "shorts only in the 20 trailing it most (relative_strength_filter), and a trade that is not +0.5R in "
                 "favour by the close of its 4th 1H bar is closed there (exit.early_exit_bars, 0 = off).",
        "skip": {"setup": ["pullback", "breakout", "breakout_10", "range_reversal"], "direction": _BOTH, "regime": _REGIMES},
        "variants": [
            *_FUTURES_EXITS,
            {"key": "stop_floor", "label": "No stop closer than 0.5 daily ATR", "set": {"min_stop_daily_atr": 0.5}},
            _skip("no_breakout", "No breakouts or breakdowns", {"setup": "breakout"}),
            _skip("no_breakout_10", "No 10-bar breakouts", {"setup": "breakout_10"}),
            _skip("no_pullback", "No pullbacks", {"setup": "pullback"}),
            _skip("no_range", "No range reversals", {"setup": "range_reversal"}),
            *_SIDES,
            _skip("no_sideways", "No trades while NIFTY is sideways", {"regime": "SIDEWAYS"}),
            {"key": "volume_120", "label": "Breakout volume 1.2× instead of 1.5×",
             "set": {"strategies.breakout.volume_multiplier": 1.2}},
            # 18 Dec 2026: the early exit and the relative-strength filter went live; these test them
            {"key": "no_early_exit", "label": "Without the 4-bar early exit", "set": {"exit.early_exit_bars": 0}},
            {"key": "early_3", "label": "Early exit after 3 bars instead of 4", "neighbour": "early_6",
             "set": {"exit.early_exit_bars": 3}},
            {"key": "early_6", "label": "Early exit after 6 bars instead of 4", "neighbour": "early_3",
             "set": {"exit.early_exit_bars": 6}},
            {"key": "early_030", "label": "Early exit unless +0.3R (instead of +0.5R)",
             "set": {"exit.early_exit_min_r": 0.3}},
            {"key": "no_rs", "label": "Without the relative-strength filter",
             "set": {"relative_strength_filter.enabled": False}},
            {"key": "rs_top_40", "label": "Strongest / weakest 40 instead of 20",
             "set": {"relative_strength_filter.top_n": 40, "relative_strength_filter.bottom_n": 40}},
            {"key": "rs_126", "label": "Strength over 126 days instead of 63",
             "set": {"relative_strength_filter.lookback_days": 126}},
        ],
        "knobs": {**_EXIT_KNOBS, "min_stop_daily_atr": (0.25, 1.5), **_TIMING_KNOBS,
                  "exit.early_exit_bars": [0, 2, 3, 4, 5, 6, 8], "exit.early_exit_min_r": (0.2, 1.0),
                  "relative_strength_filter.enabled": [True, False],
                  "relative_strength_filter.top_n": (10, 60), "relative_strength_filter.bottom_n": (10, 60),
                  "relative_strength_filter.lookback_days": [21, 42, 63, 126]}},
    # 29 Dec 2026 (asked): every live strategy can be tuned. Copies of a live book share its versions.
    "sweep_range": {
        "label": "Liquidity sweep (stock futures, 1H)", "kind": "proxy", "segment": "sweep_proxy",
        "block": "instruments.stock_futures", "only_setups": ["sweep_range"], "can_go_live": False,
        "why_not_live": "the sweep shares its trailing stop with the other stock-futures setups; a version that holds up needs its own pull request",
        "rules": "1H bars of the F&O stocks, only while the stock's own daily regime is sideways. A bar trades a little (min_depth_atr to "
                 "max_depth_atr ATR) through a recent swing or yesterday's high / low on volume_mult to max_volume_mult x the same hour's "
                 "volume and closes back on the same bar: trade the other way at the next bar. Stop beyond the sweep + stop_buffer_atr ATR, "
                 "at least min_stop_pct % away; target target_r R; breakeven at 1R, then a 1.5 ATR trail.",
        "skip": {"direction": _BOTH, "regime": [*_REGIMES, "UNSTABLE"]},
        "variants": [
            *_FUTURES_EXITS, *_SIDES,
            {"key": "target_3r", "label": "Target 3R instead of 2R", "set": {"liquidity_sweep.target_r": 3.0}, "neighbour": "target_150"},
            {"key": "target_150", "label": "Target 1.5R instead of 2R", "set": {"liquidity_sweep.target_r": 1.5}, "neighbour": "target_3r"},
            {"key": "stop_150", "label": "Stop at least 1.5% away instead of 1%", "set": {"liquidity_sweep.min_stop_pct": 1.5}, "neighbour": "stop_075"},
            {"key": "stop_075", "label": "Stop at least 0.75% away instead of 1%", "set": {"liquidity_sweep.min_stop_pct": 0.75}, "neighbour": "stop_150"},
            {"key": "volume_2", "label": "Sweep volume at least 2x instead of 1.5x", "set": {"liquidity_sweep.volume_mult": 2.0}},
        ],
        "knobs": {**_EXIT_KNOBS, "liquidity_sweep.target_r": (1.0, 4.0), "liquidity_sweep.min_stop_pct": (0.5, 2.5),
                  "liquidity_sweep.volume_mult": (1.0, 2.4), "liquidity_sweep.max_volume_mult": (2.0, 5.0),
                  "liquidity_sweep.max_depth_atr": (0.3, 1.0)}},
    "mcx_breakout": {
        "label": "Breakout / breakdown (MCX, 1H)", "kind": "mcx", "block": "instruments.mcx", "only_setups": ["breakout"],
        "strategies": ["breakout"], "can_go_live": False,
        "why_not_live": "MCX setups share their stop and trail; a version that holds up needs its own pull request",
        # tested alone, as live: the research setups never take a slot from it
        "base": {"tracking_off": ["range_reversal", "pullback_wide", "pullback", "breakout_10", "expansion_breakout", "mcx_trend",
                                  "rsi14_fade", "rsi2_fade", "sweep_range"]},
        "rules": "1H bars of the MCX minis: a close beyond the 20-bar high (low) on volume_multiplier x the same hour's volume, with the "
                 "commodity's own 4H regime and trend. Stop beyond the last swing + 0.25 ATR, target at least min_rr; breakeven at 1R, "
                 "then a 1.5 ATR trail; out by the end of the 3rd day.",
        "skip": {"direction": _BOTH, "symbol": [*_METALS, "CRUDEOILM", "NATGASMINI", "ZINCMINI"], "regime": [*_REGIMES, "UNSTABLE"]},
        "variants": [
            *_FUTURES_EXITS, *_SIDES,
            {"key": "volume_120", "label": "Breakout volume 1.2x instead of 1.5x", "set": {"strategies.breakout.volume_multiplier": 1.2},
             "neighbour": "volume_200"},
            {"key": "volume_200", "label": "Breakout volume 2x instead of 1.5x", "set": {"strategies.breakout.volume_multiplier": 2.0},
             "neighbour": "volume_120"},
            *[_skip(f"no_{s.lower()}", f"Without {s}", {"symbol": s}) for s in (*_METALS, "CRUDEOILM", "NATGASMINI", "ZINCMINI")],
        ],
        "knobs": {**_EXIT_KNOBS, "strategies.breakout.volume_multiplier": (1.0, 2.5), "strategies.breakout.lookback": (10, 40),
                  "strategies.breakout.min_rr": (1.0, 3.0)}},
    "donchian_squeeze": {
        "label": "Donchian squeeze breakout (MCX, daily)", "kind": "trend", "research_key": "donchian_squeeze", "can_go_live": True,
        "slow": True, "skip": {"symbol": [*_METALS, "CRUDEOILM", "NATGASMINI", "ZINCMINI"], "direction": _BOTH},
        "rules": "Daily bars: after the range (ATR as % of price) was in its lowest squeeze_pct % of 60 days, a close beyond the "
                 "channel_days high (low) on a bar at least range_mult x ATR wide. Next open, stop stop_atr ATR, breakeven at 1R, then "
                 "the trail_days channel; target target_r R; out after 15 sessions.",
        "variants": [
            *_SIDES,
            {"key": "no_squeeze", "label": "Without the quiet-market condition", "set": {"squeeze_pct": 100}},
            {"key": "squeeze_15", "label": "Quieter market: lowest 15% instead of 25%", "set": {"squeeze_pct": 15}, "neighbour": "squeeze_35"},
            {"key": "squeeze_35", "label": "Less quiet market: lowest 35% instead of 25%", "set": {"squeeze_pct": 35}, "neighbour": "squeeze_15"},
            {"key": "channel_40", "label": "40-day breakout instead of 20", "set": {"channel_days": 40}},
            {"key": "stop_3", "label": "Stop 3 ATR instead of 2", "set": {"stop_atr": 3.0}},
            {"key": "target_5r", "label": "Target 5R instead of 3R", "set": {"target_r": 5.0}, "neighbour": "no_target"},
            {"key": "no_target", "label": "No target, the trail alone", "set": {"target_r": None}, "neighbour": "target_5r"},
            {"key": "hold_30", "label": "Out after 30 sessions instead of 15", "set": {"max_hold_days": 30}},
            _skip("no_energy", "Without crude and natural gas", {"symbol": "CRUDEOILM"}, {"symbol": "NATGASMINI"}),
        ],
        "knobs": {"squeeze_pct": (10, 100), "channel_days": (10, 60), "stop_atr": (1.0, 5.0), "target_r": (1.5, 8.0),
                  "range_mult": (0.5, 2.0), "trail_days": (5, 20), "max_hold_days": (8, 60)}},
    "donchian_1h": {
        "label": "Donchian 20/10-day breakout (MCX, buys)", "kind": "trend", "research_key": "donchian_1h", "can_go_live": True,
        "slow": True, "skip": {"symbol": [*_METALS, "CRUDEOILM", "ZINCMINI"]},
        "rules": "Buys only: a close above the previous entry_days sessions' high; fixed stop stop_atr x the 20-day ATR; out after a close "
                 "below the previous exit_days sessions' low. No target. Live it reads 1H closes; this test uses daily bars, the only "
                 "long history.",
        "variants": [
            {"key": "entry_30", "label": "30-day breakout instead of 20", "set": {"entry_days": 30}, "neighbour": "entry_55"},
            {"key": "entry_55", "label": "55-day breakout, 20-day exit (the slower classic)", "set": {"entry_days": 55, "exit_days": 20},
             "neighbour": "entry_30"},
            {"key": "exit_5", "label": "Out below the 5-day low instead of 10", "set": {"exit_days": 5}, "neighbour": "exit_15"},
            {"key": "exit_15", "label": "Out below the 15-day low instead of 10", "set": {"exit_days": 15}, "neighbour": "exit_5"},
            {"key": "stop_3", "label": "Stop 3 ATR instead of 2", "set": {"stop_atr": 3.0}},
            {"key": "with_shorts", "label": "Sells too, as before 28 Dec 2026", "set": {"short_enabled": True}},
            {"key": "energy_copper", "label": "Natural gas and copper too",
             "set": {"instruments": [*_METALS, "CRUDEOILM", "NATGASMINI", "ZINCMINI", "COPPER"]}},
            _skip("no_crude", "Without crude", {"symbol": "CRUDEOILM"}),
        ],
        "knobs": {"entry_days": (10, 80), "exit_days": (3, 30), "stop_atr": (1.0, 5.0)}},
    "winner_dip": {   # asked 28 Dec 2026: 391 past trades -53.5R; live 18 closed, 1 winner
        "label": "Dip in a winner (daily, shares)", "kind": "dip", "block": "instruments.winner_dip", "can_go_live": False,
        "why_not_live": "dip in a winner is tracked only for now; a version that holds up needs its own pull request",
        "base": {"nifty_filter": None, "entry": "limit_close"},
        "rules": "Daily bars, buys only. A stock up at least min_momentum_pct over 12 months (last month left out), min_rs_pct "
                 "points stronger than NIFTY over 6 months and in an uptrend dips to its 20-day average, at least min_depth_atr "
                 "ATR below the recent high, without closing under the 50-day average. Buy the next session after the first close "
                 "above the previous day's high (entry buy_stop: only once price trades above the signal day's high). Stop "
                 "under the dip, target target_r R, breakeven then a trail, out after max_hold_trading_days. The best "
                 "shortlist_per_scan stocks a day are bought. The regime is NIFTY's daily one.",
        # each version answers something seen in the losing trades: they fell together with the market, never moved
        # in favour at all, came out at breakeven, or were ranges rather than dips
        "variants": [
            {"key": "nifty_up", "label": "Only while NIFTY is above a rising 200-day average",
             "set": {"nifty_filter": {"mode": "sma200_rising"}}, "neighbour": "nifty_regime"},
            {"key": "nifty_regime", "label": "Not while NIFTY trends down or keeps changing direction",
             "set": {"nifty_filter": {"mode": "regime", "block": ["STRONG_DOWN", "MODERATE_DOWN", "UNSTABLE"]}},
             "neighbour": "nifty_up"},
            {"key": "one_a_day", "label": "Only the best stock a day instead of 2", "set": {"shortlist_per_scan": 1}},
            {"key": "buy_stop", "label": "Buy only once price trades above the signal day's high", "set": {"entry": "buy_stop"}},
            {"key": "trending", "label": "20-day average must have been rising (0.5 ATR in 10 days)",
             "set": {"ema_rise_bars": 10, "min_ema_rise_atr": 0.5}},
            {"key": "deeper", "label": "Dip at least 2 ATR deep instead of 1", "set": {"min_depth_atr": 2.0}},
            {"key": "quiet_dip", "label": "Volume in the dip no higher than normal", "set": {"max_dip_volume_ratio": 1.0}},
            {"key": "momentum_40", "label": "Up at least 40% over 12 months instead of 20%", "set": {"min_momentum_pct": 40.0}},
            {"key": "strength_25", "label": "25 points stronger than NIFTY instead of 10", "set": {"min_rs_pct": 25.0}},
            {"key": "wide_stop", "label": "Stop at least 2 ATR away instead of 1", "set": {"min_stop_atr": 2.0}},
            {"key": "breakeven_150", "label": "Stop to breakeven at 1.5R instead of 1R", "set": {"exit.breakeven_at_r": 1.5}},
            {"key": "trail_300", "label": "Trail 3 ATR instead of 2", "set": {"exit.trail_atr": 3.0}},
            {"key": "target_150", "label": "Target 1.5R instead of 2.5R", "set": {"target_r": 1.5}, "neighbour": "target_200"},
            {"key": "target_200", "label": "Target 2R instead of 2.5R", "set": {"target_r": 2.0}, "neighbour": "target_150"},
            {"key": "hold_10", "label": "Out after 10 trading days instead of 20", "set": {"max_hold_trading_days": 10}},
            {"key": "hold_40", "label": "Out after 40 trading days instead of 20", "set": {"max_hold_trading_days": 40}},
        ],
        "knobs": {**_EXIT_KNOBS, "entry": ["limit_close", "buy_stop"], "min_momentum_pct": (0.0, 80.0), "min_rs_pct": (0.0, 40.0),
                  "min_depth_atr": (0.5, 4.0), "touch_atr": (0.0, 1.0), "dip_bars": (3, 10), "ema_dip": [10, 20, 30],
                  "max_dip_volume_ratio": (0.5, 1.5), "stop_buffer_atr": (0.0, 1.0), "min_stop_atr": (0.5, 3.0),
                  "target_r": (1.0, 5.0), "max_hold_trading_days": (5, 60), "shortlist_per_scan": [1, 2, 3]}},
    "triangles": {   # asked 24 Dec 2026, after the first backtest lost 39.6R over 397 trades
        "label": "Triangle breakout / breakdown (daily, NIFTY 500)", "kind": "triangles", "block": "instruments.triangle",
        "can_go_live": False,
        "why_not_live": "triangles are on trial, not a live book; a version that holds up needs its own pull request",
        "base": {"entry": "breakout"},
        "rules": "Daily bars, NIFTY 500. Ascending: at least min_touches highs within flat_tol_pct on a flat line, each low "
                 "above the one before, min_bars to max_bars long, after a rise of prior_move_pct; buy after the first daily "
                 "close above the line. Descending is the mirror, shorted in F&O stocks only. Entry next session; stop "
                 "stop_buffer_atr ATR beyond the last low (stop_line_atr > 0: that many ATR inside the line instead); target = "
                 "line + height (target_r > 0: that many R instead), refused under min_rr; fixed stop and target; out after "
                 "max_hold_trading_days (shorts short_max_hold_days). min_volume_ratio 0 = volume not required. The regime is "
                 "NIFTY's daily one.",
        "skip": {"direction": _BOTH, "regime": [*_REGIMES, "UNSTABLE"]},
        "variants": [
            _skip("long_only", "Ascending only (buys)", {"direction": "short"}),
            _skip("short_only", "Descending only (shorts)", {"direction": "long"}),
            _skip("with_nifty", "No buys while NIFTY trends down, no shorts while it trends up",
                  {"direction": "long", "regime": "STRONG_DOWN"}, {"direction": "long", "regime": "MODERATE_DOWN"},
                  {"direction": "short", "regime": "STRONG_UP"}, {"direction": "short", "regime": "MODERATE_UP"}),
            {"key": "retest", "label": "Wait for price to return to the line and hold", "set": {"entry": "retest"}},
            {"key": "volume_150", "label": "Breakout volume at least 1.5× normal", "set": {"min_volume_ratio": 1.5},
             "neighbour": "volume_200"},
            {"key": "volume_200", "label": "Breakout volume at least 2× normal", "set": {"min_volume_ratio": 2.0},
             "neighbour": "volume_150"},
            {"key": "touches_3", "label": "3 touches of the line instead of 2", "set": {"min_touches": 3}},
            {"key": "tight_050", "label": "Narrower at the end: last low within 50% of the height (not 75%)",
             "set": {"max_last_gap": 0.5}},
            {"key": "long_30", "label": "At least 30 days long instead of 20", "set": {"min_bars": 30}},
            {"key": "stop_line_1", "label": "Stop 1 ATR inside the line instead of beyond the last low",
             "set": {"stop_line_atr": 1.0}, "neighbour": "stop_line_150"},
            {"key": "stop_line_150", "label": "Stop 1.5 ATR inside the line instead of beyond the last low",
             "set": {"stop_line_atr": 1.5}, "neighbour": "stop_line_1"},
            {"key": "target_2r", "label": "Target 2R instead of the triangle's height", "set": {"target_r": 2.0},
             "neighbour": "target_3r"},
            {"key": "target_3r", "label": "Target 3R instead of the triangle's height", "set": {"target_r": 3.0},
             "neighbour": "target_2r"},
            {"key": "trail_200", "label": "From +1R: stop to breakeven, then trail 2 ATR", "neighbour": "trail_300",
             "set": {"exit.breakeven_at_r": 1.0, "exit.trail_atr": 2.0}},
            {"key": "trail_300", "label": "From +1R: stop to breakeven, then trail 3 ATR", "neighbour": "trail_200",
             "set": {"exit.breakeven_at_r": 1.0, "exit.trail_atr": 3.0}},
            {"key": "hold_10", "label": "Out after 2 weeks (10 trading days)", "neighbour": "hold_20",
             "set": {"max_hold_trading_days": 10, "short_max_hold_days": 10}},
            {"key": "hold_20", "label": "Out after 4 weeks (20 trading days)", "neighbour": "hold_10",
             "set": {"max_hold_trading_days": 20, "short_max_hold_days": 20}},
        ],
        "knobs": {**_EXIT_KNOBS, "entry": ["breakout", "retest"], "min_volume_ratio": (0.0, 3.0), "min_touches": [2, 3, 4],
                  "flat_tol_pct": (0.5, 3.0), "max_last_gap": (0.3, 0.9), "min_bars": (15, 60), "max_bars": (60, 126),
                  "prior_move_pct": (0.0, 30.0), "min_pullback_atr": (0.5, 3.0), "stop_buffer_atr": (0.0, 1.0),
                  "stop_line_atr": (0.5, 3.0), "max_stop_pct": (4.0, 15.0), "target_r": (1.5, 5.0), "min_rr": (1.0, 3.0),
                  "max_hold_trading_days": (5, 60), "short_max_hold_days": (5, 20)}},
}


def group_of(key: str) -> str:
    """"books" for the strategies of the "Strategy from Books" page, else "live"."""
    return (STRATEGIES.get(key) or {}).get("group", "live")


INTEGER = {"gap_bars", "confirm_days", "entry_number", "swing_bars", "max_pullback_bars", "retest_bars", "dip_bars", "min_days", "max_days",
           "far_min_days", "min_bars", "max_bars", "max_hold_trading_days", "short_max_hold_days", "structure_bars", "top_n", "bottom_n", "box_bars", "lookback_days", "early_exit_bars", "max_hold_days", "fast", "slow", "block_days", "blocks", "pullback_bars", "skip_days",
           "trigger_lookback", "range_bars", "lookback", "reclaim_bars", "touch_bars"}
_EXIT_WORDS = {"stop_pct", "min_stop_atr", "max_hold_trading_days", "short_max_hold_days", "stop_line_atr", "stop_buffer_atr", "early_exit_bars", "early_exit_min_r", "stop_atr", "target_r", "trail", "trail_atr", "breakeven_at_r", "step_atr", "step_move_atr", "step_trail_r",
               "take_profit_pct", "stop_multiple", "max_hold_days", "stop", "min_stop_daily_atr"}


def part(change: dict) -> str:
    """"exit" when a change only touches stops, targets and holding time, else "entry"."""
    return "exit" if all(k.startswith("exit.") or k.split(".")[-1] in _EXIT_WORDS for k in change) else "entry"


def check_skip(key: str, blocks) -> list[dict]:
    allowed = STRATEGIES[key].get("skip") or {}
    if not allowed:
        raise ValueError("nothing can be skipped in this strategy")
    if not isinstance(blocks, list) or not 1 <= len(blocks) <= 3:
        raise ValueError("skip needs a list of 1 to 3 rules")
    out = []
    for b in blocks:
        if not isinstance(b, dict) or not b:
            raise ValueError("a skip rule needs at least one of " + ", ".join(allowed))
        for field, value in b.items():
            if field not in allowed or value not in allowed[field]:
                raise ValueError(f"can't skip {field} {value}"[:120])
        if STRATEGIES[key]["kind"] == "trend" and len(b) > 1:
            raise ValueError("a trend book can skip a market or a side, not a combination")
        out.append(dict(b))
    return out


def check_change(key: str, change: dict, max_changes: int = 2) -> dict:
    """An AI suggestion, cleaned: only the strategy's own settings, only values it may take."""
    spec = STRATEGIES[key]
    if not isinstance(change, dict) or not 1 <= len(change) <= max_changes:
        raise ValueError(f"1 to {max_changes} changes expected")
    out = {}
    for name, value in change.items():
        if name == "skip":
            out[name] = check_skip(key, value)
            continue
        if name not in spec["knobs"]:
            raise ValueError(f"{name} is not a setting Auto-Tune may change")
        limits = spec["knobs"][name]
        if isinstance(limits, list):
            if not any(value == x and type(value) is type(x) for x in limits):
                raise ValueError(f"{name} must be one of {limits}")
            out[name] = value
            continue
        lo, hi = limits
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not lo <= value <= hi:
            raise ValueError(f"{name} must be a number between {lo} and {hi}")
        out[name] = int(value) if name.split(".")[-1] in INTEGER else float(value)
    if any(k.endswith("step_move_atr") for k in out) and not any(k.endswith("step_atr") for k in out):
        raise ValueError("step_move_atr needs step_atr")
    return out


def research_set(change: dict, live: dict) -> dict:
    """A trend book's change as its own settings: ``skip`` becomes fewer instruments or one side off."""
    out = {k: v for k, v in change.items() if k != "skip"}
    for b in change.get("skip") or ():
        if "symbol" in b:
            out["instruments"] = [s for s in out.get("instruments", live["instruments"]) if s != b["symbol"]]
        if "direction" in b:
            out[f"{b['direction']}_enabled"] = False
    return out


def _live_blocks(block: str, name: str) -> list[dict]:
    from backend.decision.config import get_config
    return list((get_config().instrument(block.split(".")[1]).model_extra or {}).get(name) or [])


def step_is_test_only(key: str, change: dict) -> str | None:
    """Why this change can't go live from here, or None."""
    spec = STRATEGIES[key]
    if not spec["can_go_live"]:
        return spec["why_not_live"]
    if "step_trail_r" in change:
        return "the live spread follower doesn't support a stepped stop yet"
    if any(k.startswith("strategies.") for k in change):
        return "this setting is shared with other futures books, which were not tested here"
    shared = set(change) & set(spec.get("shared") or ())
    if shared:
        return f"{', '.join(sorted(shared))} is shared with the iron condors; tune it under Option spreads"
    return None


def exit_rule(change: dict, live_rule: dict) -> dict | None:
    """The ``exit_management`` block for a change's ``exit.*`` settings (None = it has none)."""
    part = {k[5:]: v for k, v in change.items() if k.startswith("exit.")}
    if not part:
        return None
    # 18 Dec 2026: the early exit is kept from the live rule unless the change sets it (bars 0 = off)
    early = {k: v for k, v in {**live_rule, **part}.items() if k.startswith("early_exit_") and v is not None}
    if not early.get("early_exit_bars"):
        early = {}
    elif "early_exit_min_r" not in early:
        early["early_exit_min_r"] = 0.5
    part = {k: v for k, v in part.items() if not k.startswith("early_exit_")}
    if part.get("step_atr"):
        return {"mode": "step_trail", "step_atr": part["step_atr"],
                "step_move_atr": part.get("step_move_atr") or part["step_atr"], **early}
    rule = {k: v for k, v in {**live_rule, **part, "mode": live_rule.get("mode") or "breakeven_trail"}.items()
            if not k.startswith(("step_", "early_exit_"))}
    if rule["mode"] == "step_trail":   # a live stepped stop with only the early exit changed
        rule = {**{k: v for k, v in live_rule.items() if k.startswith("step_") or k == "mode"}, **part}
    elif rule["mode"] != "breakeven_trail" and part:
        rule["mode"] = "breakeven_trail"
    if rule.get("trail_start_r", 1.0) < rule.get("breakeven_at_r", 1.0):
        rule["trail_start_r"] = rule["breakeven_at_r"]
    return {**rule, **early}


def overrides(key: str, change: dict, live_rule: dict | None = None) -> dict:
    """Dotted decision-engine paths for a change (futures, MCX, momentum, spreads)."""
    spec = STRATEGIES[key]
    out = {}
    for name, value in change.items():
        if name.startswith("exit."):
            continue
        if name == "skip":
            spreads = spec["kind"] == "spreads"
            field = "blocked_strategies" if spreads else "blocked_setups"
            out[f"{spec['block']}.{field}"] = _live_blocks(spec["block"], field) + [
                {**({("strategy" if spreads else "setup"): b["setup"]} if "setup" in b else {}),
                 **({"directions": [b["direction"]]} if "direction" in b else {}),
                 **({"regimes": [b["regime"]]} if "regime" in b else {}),
                 **({"symbols": [b["symbol"]]} if "symbol" in b else {})}
                # the trend spreads never block the iron condors they share the settings with
                for x in value for b in ([{**x, "setup": s} for s in spec["skip"]["setup"]]
                                         if spec.get("trend_only") and "setup" not in x else [x])]
            continue
        out[name if name.startswith("strategies.") else f"{spec['block']}.{name}"] = value
    rule = exit_rule(change, live_rule or {})
    if rule:
        out[f"{spec['block']}.exit_management"] = rule
    return out


from backend.autotune.spec_books import STRATEGIES as _BOOK_STRATEGIES  # noqa: E402 - needs the helpers above

STRATEGIES.update(_BOOK_STRATEGIES)
