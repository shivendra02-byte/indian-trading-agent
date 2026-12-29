"""Auto-Tune versions of the "Strategy from Books" strategies (28 Dec 2026). Own page and own dates
(``book_strategies`` in config/autotune.yaml); never part of the main Auto-Tune run."""

from __future__ import annotations

from backend.autotune.spec import _EXIT_KNOBS, _REGIMES, _skip

_STOCK_EXITS = [
    {"key": "target_3r", "label": "Target 3R instead of 2R", "set": {"target_r": 3.0}},
    {"key": "trail_200", "label": "From +1R: stop to breakeven, then trail 2 ATR", "neighbour": "trail_300",
     "set": {"exit.breakeven_at_r": 1.0, "exit.trail_atr": 2.0}},
    {"key": "trail_300", "label": "From +1R: stop to breakeven, then trail 3 ATR", "neighbour": "trail_200",
     "set": {"exit.breakeven_at_r": 1.0, "exit.trail_atr": 3.0}},
    {"key": "hold_10", "label": "Out after 10 trading days", "set": {"max_hold_days": 10}},
    {"key": "hold_40", "label": "Out after 40 trading days", "set": {"max_hold_days": 40}},
    _skip("no_down", "No buys while NIFTY trends down", {"regime": "STRONG_DOWN"}, {"regime": "MODERATE_DOWN"}),
]
# Read off the books' chart pictures (28 Dec 2026), before any backtest result was seen; off in the live rules.
_BUY_STOP = {"key": "buy_stop", "label": "Buy only when the next day trades above the signal day's high (Brooks's charts)", "set": {"buy_stop": True}}
_OLD_HIGH = {"key": "old_high", "label": "Take profit at the high before the dip, at least 1R away (Brooks's charts)", "set": {"target_top_min_r": 1.0}}
_STRONG = {"key": "strong_close", "label": "Signal day closes in the top quarter of its range (Brooks's charts)", "set": {"min_close_pos": 0.75}}
# Spotted in the first backtest (28 Dec 2026, all years), so a pass is weaker evidence than usual.
_STRONG_UP = _skip("strong_up", "Only while NIFTY trends strongly up (seen in the first backtest)",
                   *({"regime": r} for r in (*_REGIMES, "UNSTABLE") if r != "STRONG_UP"))
# 29 Dec 2026 (asked: more trades from the strategies that give few). Looser rules added trades but removed the profit, so
# these keep the rules strict and look at more stocks. "Strong panic, quiet retest" was read off the first backtest's trades.
_WIDE = {"universe": "wide", "min_turnover_cr": 20}
_PURE = {"panic_volume": 3.0, "max_retest_volume": 0.7}
_TIGHT = {"max_range_atr": 6.0, "min_body": 0.7}
_STOCK_KNOBS = {**_EXIT_KNOBS, "target_r": (1.0, 5.0), "max_hold_days": (5, 60), "stop_buffer_atr": (0.0, 1.0),
                "min_stop_atr": (0.5, 3.0), "max_stop_pct": (4.0, 12.0)}
_STOCK_RULES = (
    " Daily bars of NIFTY 200 stocks, buys only, at the next session's open. Stop stop_buffer_atr ATR below the low of the dip, at least "
    "min_stop_atr ATR away, skipped above max_stop_pct %; target target_r R; out after max_hold_days trading days. At most 10 open trades and 3 new ones "
    "an evening, best-ranked first. The regime is NIFTY's daily one.")
_UPTREND = "Uptrend (20-day average above a rising 50-day average, price above the 50-day). "
_OPTION_RULES = (
    " NIFTY and SENSEX, one open position each, entered at the close of a day whose daily regime, known before the day, is sideways. Weekly "
    "expiry min_days to max_days days away, India VIX at most max_vix, no RBI or Budget before the expiry. Checked at every hourly close and on closing prices; "
    "out at a gain of take_profit_pct % or a loss of stop_pct % of the credit or cost, or the day before the expiry. 1R = the loss at the stop.")
_OPTION_KNOBS = {"take_profit_pct": (10.0, 60.0), "stop_pct": (15.0, 80.0), "max_vix": (12.0, 30.0), "min_days": (3, 8), "max_days": (6, 12),
                 "min_iv_pct": (0.0, 80.0), "max_iv_pct": (20.0, 100.0)}
_INDEX = {"symbol": ["NIFTY", "SENSEX"]}
_REGIME = {"regime": [*_REGIMES, "UNSTABLE"]}
_ONE_INDEX = [_skip("nifty_only", "NIFTY only", {"symbol": "SENSEX"}), _skip("sensex_only", "SENSEX only", {"symbol": "NIFTY"})]


def _book(label: str, rules: str, variants: list[dict], knobs: dict, skip: dict) -> dict:
    return {"label": label, "kind": "books", "group": "books", "can_go_live": True, "rules": rules, "variants": variants, "knobs": knobs,
            "skip": skip}


STRATEGIES = {
    "iron_butterfly": _book(
        "Iron butterfly (NIFTY, SENSEX)",
        "Sell the at-the-money call and put of the weekly expiry and buy one of each about wing_pct % further out." + _OPTION_RULES,
        [{"key": "wing_150", "label": "Bought legs 1.5% away instead of 2%", "set": {"wing_pct": 1.5}, "neighbour": "wing_300"},
         {"key": "wing_300", "label": "Bought legs 3% away instead of 2%", "set": {"wing_pct": 3.0}, "neighbour": "wing_150"},
         {"key": "take_40", "label": "Take profit at 40% of the credit instead of 25%", "set": {"take_profit_pct": 40}},
         {"key": "stop_20", "label": "Stop at a loss of 20% of the credit instead of 25%", "set": {"stop_pct": 20}, "neighbour": "stop_40"},
         {"key": "stop_40", "label": "Stop at a loss of 40% of the credit instead of 25% (as before 28 Dec 2026)", "set": {"stop_pct": 40}, "neighbour": "stop_20"},
         {"key": "rich", "label": "Only when options are dearer than usual (volatility percentile 50 or more)", "set": {"min_iv_pct": 50}},
         # 29 Dec 2026 (asked: more trades)
         {"key": "banknifty", "label": "BANKNIFTY too (monthly expiry only)", "set": {"symbols": ["NIFTY", "SENSEX", "BANKNIFTY"]}},
         {"key": "moderate", "label": "Moderate trends too, not only sideways days", "set": {"regimes": ["SIDEWAYS", "MODERATE_UP", "MODERATE_DOWN"]}},
         {"key": "unstable", "label": "Days without a clear label (UNSTABLE) too", "set": {"regimes": ["SIDEWAYS", "UNSTABLE"]}},
         {"key": "days_3_12", "label": "Weekly expiry 3 to 12 days away instead of 5 to 9", "set": {"min_days": 3, "max_days": 12}},
         *_ONE_INDEX],
        {**_OPTION_KNOBS, "wing_pct": (1.0, 4.0)}, _INDEX),
    "calendar_spread": _book(
        "Calendar spread (NIFTY, SENSEX)",
        "Sell the at-the-money weekly call and buy the same strike in a monthly expiry at least far_min_days days later, only when volatility is "
        "in the lowest max_iv_pct % of the past year." + _OPTION_RULES,
        [{"key": "take_40", "label": "Take profit at 40% of the cost instead of 25%", "set": {"take_profit_pct": 40}},
         {"key": "stop_20", "label": "Stop at a loss of 20% of the cost instead of 30%", "set": {"stop_pct": 20}, "neighbour": "stop_50"},
         {"key": "stop_50", "label": "Stop at a loss of 50% of the cost instead of 30%", "set": {"stop_pct": 50}, "neighbour": "stop_20"},
         {"key": "cheap", "label": "Only when options are very cheap (volatility percentile up to 30)", "set": {"max_iv_pct": 30}},
         {"key": "any_iv", "label": "Whatever options cost (no volatility limit)", "set": {"max_iv_pct": 100}},
         {"key": "far_30", "label": "Bought expiry at least 30 days later instead of 14", "set": {"far_min_days": 30}}, *_ONE_INDEX],
        {**_OPTION_KNOBS, "far_min_days": (10, 45)}, _INDEX),
    "first_touch": _book(
        "First touch of the 20-day average (NIFTY 200)",
        _UPTREND + "The whole bar stayed above the 20-day average for gap_bars days, then one touches it; not when a close had been more than "
        "max_climax_atr ATR above it. Buy after the first close above the previous high within confirm_days days." + _STOCK_RULES,
        [{"key": "gap_15", "label": "15 days above the average instead of 20", "set": {"gap_bars": 15}, "neighbour": "gap_30"},
         {"key": "gap_30", "label": "30 days above the average instead of 20", "set": {"gap_bars": 30}, "neighbour": "gap_15"},
         {"key": "climax_3", "label": "Stricter on steep rises (3 ATR instead of 5)", "set": {"max_climax_atr": 3.0}},
         _BUY_STOP, _OLD_HIGH, _STRONG, *_STOCK_EXITS],
        {**_STOCK_KNOBS, "gap_bars": (10, 40), "max_climax_atr": (2.0, 10.0), "confirm_days": (0, 6)}, _REGIME),
    "second_entry": _book(
        "Second-entry pullback, High 2 (NIFTY 200)",
        _UPTREND + "A dip of up to max_pullback_bars days from a swing_bars-day high that comes within touch_atr ATR of the 20-day average. "
        "Count each bar above the previous high after a leg down; buy at count entry_number." + _STOCK_RULES,
        [{"key": "first_entry", "label": "Buy the first bounce instead of the second", "set": {"entry_number": 1}},
         {"key": "touch_0", "label": "The dip must reach the 20-day average", "set": {"touch_atr": 0.0}, "neighbour": "touch_1"},
         {"key": "touch_1", "label": "The dip comes within 1 ATR of the average instead of 0.5", "set": {"touch_atr": 1.0},
          "neighbour": "touch_0"},
         {"key": "no_red_run", "label": "Not after four or more red days in a row in the dip (Brooks's charts)", "set": {"max_red_run": 3}},
         _STRONG_UP, _BUY_STOP, _OLD_HIGH, _STRONG, *_STOCK_EXITS],
        {**_STOCK_KNOBS, "entry_number": [1, 2, 3], "touch_atr": (0.0, 2.0), "swing_bars": (10, 60), "max_pullback_bars": (8, 25)}, _REGIME),
    "panic_retest": _book(
        "Panic low, then a quiet retest (NIFTY 200)",
        "A new 20-day low at least fall_atr ATR below the 20-day high, on panic_volume x normal volume, with a long lower wick; then within "
        "retest_bars days a bar near that low on at most max_retest_volume x normal volume that closes up." + _STOCK_RULES,
        [{"key": "panic_2", "label": "Panic volume 2x instead of 2.5x", "set": {"panic_volume": 2.0}, "neighbour": "panic_3"},
         {"key": "panic_3", "label": "Panic volume 3x instead of 2.5x", "set": {"panic_volume": 3.0}, "neighbour": "panic_2"},
         {"key": "quiet_070", "label": "Retest on at most 0.7x normal volume", "set": {"max_retest_volume": 0.7}},
         {"key": "near_1", "label": "Retest within 1 ATR of the low instead of 0.5", "set": {"retest_atr": 1.0}},
         {"key": "test_candle", "label": "Retest as drawn: small body, deep lower wick, any colour, up to 2 ATR above the low (Coulling's charts)",
          "set": {"test_candle": True, "retest_atr": 2.0}},
         {"key": "climax_3", "label": "Heavy volume on any of the last 3 panic days (Coulling's charts)", "set": {"climax_days": 3}},
         {"key": "wide", "label": "NIFTY 500 and F&O stocks instead of NIFTY 200 (Rs 20 cr a day traded)", "set": _WIDE},
         {"key": "pure", "label": "Panic volume 3x and retest on at most 0.7x (seen in the first backtest)", "set": _PURE},
         {"key": "quiet_wide", "label": "Retest on at most 0.7x, NIFTY 500 and F&O stocks", "set": {**_WIDE, "max_retest_volume": 0.7}},
         {"key": "pure_wide", "label": "Panic volume 3x, retest on at most 0.7x, NIFTY 500 and F&O stocks", "set": {**_WIDE, **_PURE}},
         *_STOCK_EXITS],
        {**_STOCK_KNOBS, "fall_atr": (2.0, 8.0), "panic_volume": (1.5, 5.0), "min_wick": (0.3, 0.7), "retest_bars": (5, 30),
         "retest_atr": (0.2, 2.0), "max_retest_volume": (0.4, 1.5)}, _REGIME),
    "breakout_dip": _book(
        "Breakout, then a small pullback (NIFTY 200)",
        "A strong candle closes above a range_bars-day range (at most max_range_atr ATR high) on breakout_volume x normal volume; within "
        "dip_bars days price dips, holds the old range top and closes above the previous high." + _STOCK_RULES,
        [{"key": "volume_2", "label": "Breakout volume 2x instead of 1.5x", "set": {"breakout_volume": 2.0}, "neighbour": "volume_1"},
         {"key": "volume_1", "label": "Breakout on normal volume is enough", "set": {"breakout_volume": 1.0}, "neighbour": "volume_2"},
         {"key": "range_60", "label": "60-day range instead of 30", "set": {"range_bars": 60}},
         {"key": "tight", "label": "Tighter range (6 ATR instead of 8)", "set": {"max_range_atr": 6.0}},
         {"key": "quiet_dip", "label": "The dip on no more than normal volume (Coulling's charts)", "set": {"max_dip_volume": 1.0}},
         {"key": "clear_water", "label": "Breakout closes at least 0.5 ATR above the range (Coulling's charts)", "set": {"clear_atr": 0.5}},
         {"key": "tight_strong", "label": "Range 6 ATR and breakout candle body 70% (the test copy)", "set": _TIGHT},
         {"key": "tight_wide", "label": "The test copy on NIFTY 500 and F&O stocks (Rs 20 cr a day traded)", "set": {**_WIDE, **_TIGHT}},
         _STRONG_UP, _BUY_STOP, *_STOCK_EXITS],
        {**_STOCK_KNOBS, "range_bars": (15, 90), "max_range_atr": (3.0, 15.0), "breakout_volume": (0.5, 4.0), "min_body": (0.2, 0.9),
         "dip_bars": (3, 10), "hold_atr": (0.0, 1.0)}, _REGIME),
}

# 29 Dec 2026: the two test copies that went live are tuned on their own; their originals are research and no longer run.
STRATEGIES["panic_quiet"] = _book(
    "Panic low, very quiet retest (NIFTY 200)", STRATEGIES["panic_retest"]["rules"],
    [{"key": "panic_2", "label": "Panic volume 2x instead of 2.5x", "set": {"panic_volume": 2.0}, "neighbour": "panic_3"},
     {"key": "panic_3", "label": "Panic volume 3x instead of 2.5x", "set": {"panic_volume": 3.0}, "neighbour": "panic_2"},
     {"key": "quiet_055", "label": "Retest on at most 0.55x normal volume instead of 0.7x", "set": {"max_retest_volume": 0.55}, "neighbour": "quiet_085"},
     {"key": "quiet_085", "label": "Retest on at most 0.85x normal volume instead of 0.7x", "set": {"max_retest_volume": 0.85}, "neighbour": "quiet_055"},
     {"key": "near_1", "label": "Retest within 1 ATR of the low instead of 0.5", "set": {"retest_atr": 1.0}},
     {"key": "wide", "label": "NIFTY 500 and F&O stocks instead of NIFTY 200 (Rs 20 cr a day traded)", "set": _WIDE},
     *_STOCK_EXITS],
    STRATEGIES["panic_retest"]["knobs"], _REGIME)
STRATEGIES["breakout_tight"] = _book(
    "Tight breakout, then a small pullback (NIFTY 200)", STRATEGIES["breakout_dip"]["rules"],
    [{"key": "volume_2", "label": "Breakout volume 2x instead of 1.5x", "set": {"breakout_volume": 2.0}, "neighbour": "volume_1"},
     {"key": "volume_1", "label": "Breakout on normal volume is enough", "set": {"breakout_volume": 1.0}, "neighbour": "volume_2"},
     {"key": "range_5", "label": "Range at most 5 ATR high instead of 6", "set": {"max_range_atr": 5.0}, "neighbour": "range_7"},
     {"key": "range_7", "label": "Range at most 7 ATR high instead of 6", "set": {"max_range_atr": 7.0}, "neighbour": "range_5"},
     {"key": "clear_water", "label": "Breakout closes at least 0.5 ATR above the range", "set": {"clear_atr": 0.5}},
     {"key": "wide", "label": "NIFTY 500 and F&O stocks instead of NIFTY 200 (Rs 20 cr a day traded)", "set": _WIDE},
     _STRONG_UP, _BUY_STOP, *_STOCK_EXITS],
    STRATEGIES["breakout_dip"]["knobs"], _REGIME)
