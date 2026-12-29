"""Parameter shift table (17 Dec 2026): which settings walk-forward chose in each round, next to the live rules.
Display only. Only settings that moved in at least one round become a row."""

from __future__ import annotations

from backend.autotune import spec as S

# setting → (name, unit). A setting missing here shows its own key (a test keeps the list complete).
NAMES = {
    "skip": ("Left out", ""), "step": ("Stop shifts in steps", ""),
    "exit.trail_atr": ("Trailing distance", " ATR"), "exit.breakeven_at_r": ("Stop to breakeven at", "R"),
    "trail_atr": ("Trailing distance", " ATR"), "trail": ("2H trailing stop", ""), "stop_atr": ("Stop distance", " ATR"),
    "target_r": ("Target", "R"), "entry_threshold": ("Signal needed to enter", ""),
    "lookback_blend": ("Blended lookbacks", " blocks"), "slow": ("Slow average", " days"),
    "entry_buffer_atr": ("Entry buffer", " ATR"), "pullback_touch_atr": ("Pullback comes within", " ATR of the 20 EMA"),
    "structure_bars": ("Enter beyond the last", " bars"), "top_n": ("Strongest stocks used", ""),
    "lookbacks_days": ("Ranked on the return over", " days"), "short_enabled": ("Sells too", ""), "instruments": ("Markets", ""),
    "step_trail_r": ("Stop shifts in steps of", "R"), "take_profit_pct": ("Take profit at", "% of the credit"),
    "stop_multiple": ("Stop at", "× the credit"), "short_delta": ("Short leg delta", ""),
    "min_credit_ratio_single": ("Minimum credit (share of the width)", ""),
    "intraday.h4_structure": ("4H higher lows needed", ""), "intraday.h4_check": ("4H trend check", ""),
    "intraday.h1_trend_check": ("1H trend check", ""), "add_after_breakeven": ("Add-on after breakeven", ""),
    "second_trade.enabled": ("Second trade at half size", ""), "min_stop_daily_atr": ("Stop no closer than", " daily ATR"),
    "strategies.breakout.volume_multiplier": ("Breakout volume at least", "× normal"),
    "exit.early_exit_bars": ("Early exit after", " bars"), "exit.early_exit_min_r": ("Early exit unless at least", "R"),
    "expansion_breakout.volume_mult": ("Expansion breakout volume at least", "× the same hour"),
    # liquidity sweep, Donchian books (29 Dec 2026)
    "liquidity_sweep.target_r": ("Target", "R"), "liquidity_sweep.min_stop_pct": ("Stop at least", "% away"),
    "liquidity_sweep.volume_mult": ("Sweep volume at least", "× normal"),
    "squeeze_pct": ("Quiet market: ATR in its lowest", "% of 60 days"), "channel_days": ("Breakout of the last", " days"),
    "entry_days": ("Breakout of the last", " days"), "exit_days": ("Out beyond the last", " days"),
    # Strategy from Books (28 Dec 2026)
    "gap_bars": ("Days above the average before the touch", ""), "max_climax_atr": ("Not after a rise steeper than", " ATR"),
    "entry_number": ("Buy the pullback's entry number", ""), "touch_atr": ("The dip comes within", " ATR of the average"),
    "panic_volume": ("Panic volume at least", "× normal"), "max_retest_volume": ("Retest volume at most", "× normal"),
    "retest_atr": ("Retest within", " ATR of the low"), "max_range_atr": ("Range no higher than", " ATR"),
    "range_bars": ("Range before the breakout", " days"), "breakout_volume": ("Breakout volume at least", "× normal"),
    "max_hold_days": ("Out after", " trading days"), "stop_pct": ("Stop at a loss of", "%"), "wing_pct": ("Bought legs", "% away"),
    "max_vix": ("India VIX at most", ""), "min_iv_pct": ("Volatility percentile at least", ""), "max_iv_pct": ("Volatility percentile at most", ""),
    "min_days": ("Days to expiry at least", ""), "max_days": ("Days to expiry at most", ""), "far_min_days": ("Bought expiry at least", " days later"),
    "buy_stop": ("Buy only above the signal day's high", ""), "target_top_min_r": ("Target the high before the dip, at least", "R away"),
    "min_close_pos": ("Signal day closes this far up its range", ""), "max_red_run": ("Red days in a row in the dip at most", ""),
    "climax_days": ("Heavy volume within the last", " panic days"), "test_candle": ("Retest shaped as the book draws it", ""),
    # Dip in a winner (28 Dec 2026)
    "nifty_filter": ("NIFTY has to be", ""), "shortlist_per_scan": ("Stocks bought a day at most", ""),
    "ema_rise_bars": ("20-day average measured over", " days"), "min_ema_rise_atr": ("20-day average rose at least", " ATR"),
    "min_depth_atr": ("Dip at least", " ATR deep"), "max_dip_volume_ratio": ("Volume in the dip at most", "× normal"),
    "min_momentum_pct": ("Up over 12 months at least", "%"), "min_rs_pct": ("Stronger than NIFTY by", " points"),
    "min_stop_atr": ("Stop no closer than", " ATR"),
    "symbols": ("Indices", ""), "regimes": ("Trades on days that are", ""), "universe": ("Stocks looked at", ""),
    "min_turnover_cr": ("Traded a day at least Rs", " crore"), "min_body": ("Breakout candle body at least", " of its range"),
    "clear_atr": ("Breakout closes above the range by", " ATR"), "max_dip_volume": ("Volume in the dip at most", "× normal"),
    "entry": ("Enter on", ""), "min_volume_ratio": ("Breakout volume at least", "× normal"),
    "min_touches": ("Touches of the line at least", ""), "max_last_gap": ("Last low within (share of the height)", ""),
    "min_bars": ("Pattern at least", " days long"), "stop_line_atr": ("Stop inside the line by", " ATR"),
    "max_hold_trading_days": ("Out after", " trading days"), "short_max_hold_days": ("Shorts out after", " trading days"),
    "relative_strength_filter.enabled": ("Relative-strength filter", ""),
    "relative_strength_filter.top_n": ("Longs only in the strongest", ""),
    "relative_strength_filter.bottom_n": ("Shorts only in the weakest", ""),
    "relative_strength_filter.lookback_days": ("Strength measured over", " days"),
}
_WORDS = {"none": "no check", "reclaim": "the reclaim", "sweep": "the sweep bar", "confirm": "the next bar confirms",
          "swing": "the last swing", "pullback_low": "the pullback's low",
          "limit_close": "the next session", "buy_stop": "a move above the signal day's high", "breakout": "the breakout", "retest": "the return to the line"}
_REPLACED_BY_STEP = {"exit.trail_atr", "exit.breakeven_at_r", "trail_atr"}


def live_value(key: str, name: str):
    """The live rules' value of one setting, None when it is off or not set."""
    from backend.decision.config import exit_rule_for, get_config
    spec = S.STRATEGIES[key]
    if name == "skip":
        return None
    if name in (spec.get("base") or {}):
        return spec["base"][name]
    if spec["kind"] == "books":
        from backend.books.config import strategy
        at = strategy(key)
        if name.startswith("exit."):
            at, name = at["exit"], name[5:]
    elif spec["kind"] == "trend":
        from backend.research.config import strategy
        at = strategy(spec["research_key"])
    elif name.startswith("exit."):
        at, name = exit_rule_for(spec["block"].split(".")[1]), name[5:]
        if at.get("mode") == "fixed" and name in ("trail_atr", "breakeven_at_r"):
            return None                      # a fixed stop: the stored numbers are not used
    else:
        at = get_config().model_dump(mode="json")
        name = name if name.startswith("strategies.") else f"{spec['block']}.{name}"
    for part in name.split("."):
        at = at.get(part) if isinstance(at, dict) else getattr(at, part, None)
    return at


def _skip_text(blocks) -> str:
    return "; ".join(" ".join(str(b[f]).replace("_", " ") + ("s" if f == "direction" else "")
                              for f in ("regime", "symbol", "setup", "direction") if f in b) for b in blocks)


def show(name: str, value) -> str:
    if name == "skip":
        return _skip_text(value) if value else "nothing extra"
    if value is None or (name.endswith("early_exit_bars") and not value):
        return "none" if name == "target_r" else "off"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if name == "nifty_filter":
        return "above a rising 200-day average" if value.get("mode") == "sma200_rising" else "not falling or unsettled"
    if name == "trail":
        return f"{value['atr_mult']:g} ATR" if isinstance(value, dict) else str(value)
    if isinstance(value, (list, tuple)):
        text = "–".join(f"{v:.2f}" for v in value) if name == "short_delta" else ", ".join(v if isinstance(v, str) else f"{v:g}" for v in value)
    elif isinstance(value, (int, float)):
        text = f"{value:g}"
    else:
        text = _WORDS.get(str(value), str(value))
    return text + NAMES.get(name, ("", ""))[1]


def _step(change: dict, live: dict) -> str:
    for p in ("exit.", ""):
        size = change.get(f"{p}step_atr", live.get(f"{p}step_atr"))
        if size:
            move = change.get(f"{p}step_move_atr", live.get(f"{p}step_move_atr")) or size
            return f"{move:g} ATR for every {size:g} ATR"
    return "off"


def table(key: str, picks: list[dict]) -> list[dict]:
    """``picks``: the change chosen in each round ({} = the live rules). One row per setting that moved:
    its live value, and per round the value used and whether it differs from live."""
    names = list(dict.fromkeys("step" if n.split(".")[-1] in ("step_atr", "step_move_atr") else n for c in picks for n in c))
    live = {n: live_value(key, n) for c in picks for n in c}
    rows = []
    for n in names:
        now = _step({}, live) if n == "step" else show(n, live[n])
        cells = []
        for c in picks:
            stepped = any(k.split(".")[-1] == "step_atr" for k in c)
            text = (_step(c, live) if n == "step" else "not used" if stepped and n in _REPLACED_BY_STEP and n not in c
                    else show(n, c[n]) if n in c else now)
            cells.append({"value": text, "changed": text != now})
        rows.append({"setting": NAMES.get(n, (n, ""))[0], "live": now, "rounds": cells})
    return rows
