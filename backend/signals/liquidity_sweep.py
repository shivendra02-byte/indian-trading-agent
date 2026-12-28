"""Liquidity sweep + reclaim + volume (asked 14 Dec 2026). **Shadow** until its backtest shows an
edge: journal-tracked, never sent to the AI, never alerted.

Stock futures and MCX minis only (no index futures), on 1H bars. A sweep is price trading a
little through a level many traders watch (where their stops sit) and closing back inside it.

1. **Levels.** Confirmed 1H swing lows / highs (``swing_bars`` each side) of the last
   ``level_lookback`` bars, and the previous session's low / high (``prev_day_levels``). A level
   counts only while intact: no bar has traded through it since it formed.
2. **Sweep.** A bar trades through the level by ``min_depth_atr``–``max_depth_atr`` 1H ATR. Less
   is noise; more is a real break, not a stop run (the depth is measured to the lowest low /
   highest high from the sweep bar to the reclaim).
3. **Reclaim.** A 1H close back beyond the level on the sweep bar or within the next
   ``reclaim_bars`` − 1 bars; only the first reclaim counts.
4. **Volume** (``volume``): ``none``, ``sweep`` (the sweep bar's same-slot volume ≥
   ``volume_mult``×) or ``reclaim`` (the reclaim bar's). Compared by backtest. For a stock future it is
   the **stock's own** volume (``volume_bars``): right after a contract switch the new contract's earlier
   volume is tiny, so its ratio reads 10-100x (28 Dec 2026). ``max_volume_mult``: a sweep bar above it
   is more like a real break (tracked only).
5. **Entry** (``entry``): ``reclaim`` = at the reclaim close; ``confirm`` = the next 1H bar must
   close beyond the reclaim bar's high (low for shorts), entry at that close.
6. **Two setups**, each its own book:
   * ``sweep_trend`` — trend pullback: the sweep runs against the instrument's daily trend
     (EMA20 beyond EMA50, close beyond EMA50) and the reclaim turns back with it.
   * ``sweep_range`` — range fade: only while the instrument's own regime is in
     ``range_regimes`` (SIDEWAYS).
7. **Levels of the trade.** Stop beyond the sweep extreme ± ``stop_buffer_atr`` 1H ATR (at least
   ``min_stop_atr``, rejected wider than ``max_stop_atr``); target ``target_r`` R; then the
   book's own exit (breakeven at 1R, trail) — MCX keeps its 3-day time stop. ``early_exit: false``
   leaves the book's early exit out. A stop closer than ``min_stop_pct`` % of the entry is not a trade
   but stays trackable (28 Dec 2026: charges and ordinary moves eat such trades); ``same_bar_reclaim``
   does the same with a reclaim on a later bar than the sweep.
8. **News.** NSE: no signal on an RBI / Budget day (``skip_event_days``); MCX: the hourly scan's
   US data windows already block entries (CPI / FOMC / EIA).

Pure: no database, no clock. ``candidates()`` returns rows shaped like ``setups.evaluate()``.
"""

from __future__ import annotations

from datetime import date
from typing import Sequence

from backend.decision.config import get_config
from backend.signals.indicators import atr as atr_series
from backend.signals.indicators import ema, swing_points
from backend.signals.setups import stage, volume_ratio

SETUPS = ("sweep_trend", "sweep_range")
DEFAULTS = {
    "setups": list(SETUPS),
    "swing_bars": 2, "level_lookback": 60, "prev_day_levels": True,
    "min_depth_atr": 0.1, "max_depth_atr": 0.5, "reclaim_bars": 3,
    "volume": "sweep", "volume_mult": 1.5, "volume_lookback": 20,
    "max_volume_mult": 0.0, "same_bar_reclaim": False,
    "entry": "reclaim",
    "trend_ema_fast": 20, "trend_ema_slow": 50, "range_regimes": ["SIDEWAYS"],
    "atr_period": 14, "stop_buffer_atr": 0.25, "min_stop_atr": 0.5, "max_stop_atr": 3.0,
    "min_stop_pct": 0.0, "early_exit": True,
    "target_r": 2.0, "max_hold_trading_days": 5, "min_daily_bars": 60, "skip_event_days": True,
}
VOLUME_MODES = ("none", "sweep", "reclaim")
ENTRY_MODES = ("reclaim", "confirm")


def params(block: dict | None) -> dict:
    p = {**DEFAULTS, **{k: v for k, v in (block or {}).items() if k in DEFAULTS}}
    bad = [s for s in p["setups"] if s not in SETUPS]
    if bad:
        raise ValueError(f"unknown liquidity sweep setup(s) {bad} (have: {', '.join(SETUPS)})")
    if p["volume"] not in VOLUME_MODES:
        raise ValueError(f"liquidity_sweep.volume must be one of {VOLUME_MODES}")
    if p["entry"] not in ENTRY_MODES:
        raise ValueError(f"liquidity_sweep.entry must be one of {ENTRY_MODES}")
    if not 0 <= p["min_depth_atr"] < p["max_depth_atr"]:
        raise ValueError("liquidity_sweep: min_depth_atr must be below max_depth_atr")
    if int(p["reclaim_bars"]) < 1:
        raise ValueError("liquidity_sweep.reclaim_bars must be at least 1")
    if p["max_volume_mult"] and p["max_volume_mult"] <= p["volume_mult"]:
        raise ValueError("liquidity_sweep.max_volume_mult must be above volume_mult (0 = no limit)")
    return p


def config_for(instrument_extra: dict | None) -> dict | None:
    """``instruments.<stock_futures|mcx>.liquidity_sweep`` when enabled, else None."""
    block = (instrument_extra or {}).get("liquidity_sweep")
    return params(block) if block and block.get("enabled") else None


def exit_rule(segment: str, p: dict) -> dict:
    """The book's exit rule, without its early exit when ``early_exit`` is off."""
    from backend.decision.config import exit_rule_for, without_early_exit
    rule = exit_rule_for(segment)
    return rule if p["early_exit"] else without_early_exit(rule)


def _levels(hourly: Sequence[dict], before: int, s: int, p: dict) -> list[dict]:
    """Intact levels below (longs, s=1) / above (shorts) price just before bar ``before``:
    swings confirmed by bar ``before`` − 1, and the previous session's low / high (from the 1H bars)."""
    k = int(p["swing_bars"])
    first = max(0, before - int(p["level_lookback"]))
    window = hourly[first:before]
    highs, lows = swing_points(window, k)
    out = []
    for i, price in (lows if s > 0 else highs):
        idx = first + i
        after = hourly[idx + 1:before]
        if all((b["low"] > price) if s > 0 else (b["high"] < price) for b in after):
            out.append({"price": price, "kind": "swing", "formed": hourly[idx]["ts"][:16]})
    if p["prev_day_levels"]:
        # from the traded bars themselves (an NSE future's daily context is the spot, which has a basis)
        day = hourly[before]["ts"][:10]
        j = before - 1
        while j >= 0 and hourly[j]["ts"][:10] == day:
            j -= 1
        if j >= 0:
            prev_day = hourly[j]["ts"][:10]
            prev = []
            while j >= 0 and hourly[j]["ts"][:10] == prev_day:
                prev.append(hourly[j])
                j -= 1
            price = min(b["low"] for b in prev) if s > 0 else max(b["high"] for b in prev)
            today = [b for b in hourly[j + 1 + len(prev):before]]
            if all((b["low"] > price) if s > 0 else (b["high"] < price) for b in today):
                out.append({"price": price, "kind": "prev_day", "formed": prev_day})
    return out


def find_sweep(hourly: Sequence[dict], reclaim: int, direction: str, p: dict,
               atr_1h: float) -> dict | None:
    """The sweep reclaimed at bar ``reclaim`` (its close back beyond an intact level), or None.
    Several levels swept at once: the previous session's level first, then the furthest swing."""
    s = 1 if direction == "long" else -1
    c = hourly[reclaim]["close"]
    found = []
    for w in range(reclaim, max(-1, reclaim - int(p["reclaim_bars"])), -1):
        if w < int(p["swing_bars"]) * 2 + 1:
            break
        for lvl in _levels(hourly, w, s, p):
            price = lvl["price"]
            bar = hourly[w]
            if not ((bar["low"] < price) if s > 0 else (bar["high"] > price)):
                continue                                   # bar w did not trade through it
            if s * (c - price) <= 0:
                continue                                   # no close back beyond it at the reclaim bar
            if any(s * (hourly[j]["close"] - price) > 0 for j in range(w, reclaim)):
                continue                                   # reclaimed earlier: that was the signal
            span = hourly[w:reclaim + 1]
            extreme = min(b["low"] for b in span) if s > 0 else max(b["high"] for b in span)
            depth = s * (price - extreme) / atr_1h
            found.append({**lvl, "sweep_index": w, "extreme": extreme, "depth_atr": depth})
    if not found:
        return None
    found.sort(key=lambda f: (f["kind"] != "prev_day", s * f["price"]))
    return found[0]


def sweep_bars(hourly: Sequence[dict], direction: str, p: dict) -> set[int]:
    """Backtests: every bar that is the first to trade through an intact level (a confirmed swing
    within ``level_lookback`` bars, or the previous session's low / high). Each level has at most one
    such bar, so this is a cheap pre-filter; ``build()`` then checks the bar exactly."""
    s = 1 if direction == "long" else -1
    k, lookback = int(p["swing_bars"]), int(p["level_lookback"])
    highs, lows = swing_points(hourly, k)
    out: set[int] = set()
    for i, price in (lows if s > 0 else highs):
        for w in range(i + 1, min(len(hourly), i + lookback + 1)):
            b = hourly[w]
            if (b["low"] < price) if s > 0 else (b["high"] > price):
                if w >= i + k + 1:          # the swing was confirmed before it was swept
                    out.add(w)
                break
    if p["prev_day_levels"]:
        start, days = 0, []
        for j in range(1, len(hourly) + 1):
            if j == len(hourly) or hourly[j]["ts"][:10] != hourly[start]["ts"][:10]:
                days.append((start, j))
                start = j
        for (a, b), (c, d) in zip(days, days[1:]):
            price = min(x["low"] for x in hourly[a:b]) if s > 0 else max(x["high"] for x in hourly[a:b])
            for w in range(c, d):
                if (hourly[w]["low"] < price) if s > 0 else (hourly[w]["high"] > price):
                    out.add(w)
                    break
    return out


def _close_pos(bar: dict, s: int) -> float:
    rng = bar["high"] - bar["low"]
    if rng <= 0:
        return 0.5
    pos = (bar["close"] - bar["low"]) / rng
    return pos if s > 0 else 1 - pos


def _daily_trend(daily: Sequence[dict], p: dict) -> int:
    """+1 up, -1 down, 0 neither, on completed daily bars."""
    closes = [b["close"] for b in daily]
    fast = ema(closes, int(p["trend_ema_fast"]))[-1]
    slow = ema(closes, int(p["trend_ema_slow"]))[-1]
    if fast is None or slow is None:
        return 0
    if fast > slow and closes[-1] > slow:
        return 1
    if fast < slow and closes[-1] < slow:
        return -1
    return 0


def _event_day(day: str) -> str | None:
    from backend.signals import events
    d = date.fromisoformat(day)
    ev = events.market_events_between(d, d, kinds=("RBI", "BUDGET"))["events"]
    return ev[0]["event"] if ev else None


def _slot_volume(bars: Sequence[dict], ts: str, lookback: int) -> float | None:
    """Volume of the bar that starts at ``ts`` against the same hour on earlier days; None without that bar."""
    for i in range(len(bars) - 1, -1, -1):
        if bars[i]["ts"][:16] == ts[:16]:
            return volume_ratio(bars[:i + 1], lookback, True) if bars[i].get("volume") else None
        if bars[i]["ts"][:16] < ts[:16]:
            break
    return None


def build(hourly: Sequence[dict], daily: Sequence[dict], setup: str, direction: str, p: dict, *,
          own_regime: str | None = None, regime: str | None = None, nse: bool = True,
          volume_bars: Sequence[dict] | None = None) -> dict:
    """One setup × direction at the last 1H bar → a row like ``setups.evaluate()``.
    ``own_regime``: the instrument's own regime (range fade); ``regime``: the regime stored on the row.
    ``volume_bars``: 1H bars to read the volume from (the stock's own for a future); None = ``hourly``.
    Rows with no reclaim at this bar are marked ``quiet`` (the normal case)."""
    s = 1 if direction == "long" else -1
    row = {"setup": setup, "direction": direction, "valid": False, "trackable": False, "regime": regime,
           "stages": [], "rule_version": get_config().rule_version,
           "max_hold_trading_days": p["max_hold_trading_days"]}

    def fail(step: str, why: str, quiet: bool = False) -> dict:
        row["reject_reason"] = why
        row["stages"].append(stage(step, "fail", why))
        if quiet:
            row["quiet"] = True
        return row

    need = int(p["level_lookback"]) // 2 + int(p["atr_period"]) + 2
    if len(hourly) < need:
        return fail("setup", f"only {len(hourly)} 1H bars (need {need})", quiet=True)
    today = hourly[-1]["ts"][:10]
    daily = [b for b in daily if b["ts"][:10] < today]          # completed sessions only (point in time)
    if len(daily) < p["min_daily_bars"]:
        return fail("setup", f"only {len(daily)} daily bars (need {p['min_daily_bars']})", quiet=True)
    last = len(hourly) - 1
    reclaim = last - 1 if p["entry"] == "confirm" else last
    atrs = atr_series(hourly, int(p["atr_period"]))
    atr_1h = atrs[reclaim] if reclaim >= 0 else None
    if not atr_1h:
        return fail("setup", "ATR not ready", quiet=True)
    sw = find_sweep(hourly, reclaim, direction, p, atr_1h)
    if not sw:
        return fail("setup", "no sweep and reclaim", quiet=True)
    if p["entry"] == "confirm":
        ref = hourly[reclaim]["high"] if s > 0 else hourly[reclaim]["low"]
        if s * (hourly[last]["close"] - ref) <= 0:
            return fail("trigger", f"no confirmation: the next 1H close is not beyond the reclaim bar's "
                                   f"{'high' if s > 0 else 'low'}")
    side = "under" if s > 0 else "over"
    what = f"{'previous session' if sw['kind'] == 'prev_day' else 'swing'} {'low' if s > 0 else 'high'} {sw['price']:.2f}"
    if sw["depth_atr"] < p["min_depth_atr"]:
        return fail("setup", f"only {sw['depth_atr']:.2f} ATR {side} the {what} (minimum {p['min_depth_atr']:g})")
    if sw["depth_atr"] > p["max_depth_atr"]:
        return fail("setup", f"{sw['depth_atr']:.2f} ATR {side} the {what}: a real break, not a sweep "
                             f"(maximum {p['max_depth_atr']:g})")
    row["stages"].append(stage("setup", "pass", f"swept the {what} by {sw['depth_atr']:.2f} ATR and closed back",
                               level=round(sw["price"], 2), level_kind=sw["kind"]))

    if setup == "sweep_trend":
        trend = _daily_trend(daily, p)
        if trend != s:
            return fail("regime", f"daily trend not {'up' if s > 0 else 'down'} "
                                  f"(EMA{p['trend_ema_fast']} / EMA{p['trend_ema_slow']}): a trend sweep buys "
                                  f"{'dips' if s > 0 else 'rallies'} only with the trend")
        row["stages"].append(stage("regime", "pass", f"daily trend {'up' if s > 0 else 'down'}"))
    else:
        if own_regime not in p["range_regimes"]:
            return fail("regime", f"own regime {own_regime or 'unknown'}: range fades only in "
                                  f"{', '.join(p['range_regimes'])}")
        row["stages"].append(stage("regime", "pass", f"own regime {own_regime}"))

    source = hourly if volume_bars is None else volume_bars
    vol_sweep = _slot_volume(source, hourly[sw["sweep_index"]]["ts"], int(p["volume_lookback"]))
    vol_reclaim = _slot_volume(source, hourly[reclaim]["ts"], int(p["volume_lookback"]))
    if volume_bars is not None and p["volume"] != "none" and None in (vol_sweep, vol_reclaim):
        return fail("volume", "the stock's own 1H volume is missing for this bar")
    vol_sweep, vol_reclaim = vol_sweep or 0.0, vol_reclaim or 0.0
    if p["volume"] != "none":
        v = vol_sweep if p["volume"] == "sweep" else vol_reclaim
        if v < p["volume_mult"]:
            return fail("volume", f"{p['volume']} bar volume {v:.1f}x (need {p['volume_mult']:g}x)")
        row["stages"].append(stage("volume", "pass", f"{p['volume']} bar volume {v:.1f}x"))

    if nse and p["skip_event_days"]:
        ev = _event_day(hourly[last]["ts"][:10])
        if ev:
            return fail("events", f"{ev} today: news-driven moves keep going")

    entry = hourly[last]["close"]
    atr_now = atrs[last] or atr_1h
    stop = sw["extreme"] - s * p["stop_buffer_atr"] * atr_now
    if s * (entry - stop) < p["min_stop_atr"] * atr_now:
        stop = entry - s * p["min_stop_atr"] * atr_now
    risk = s * (entry - stop)
    if risk > p["max_stop_atr"] * atr_now + 1e-9:
        return fail("construction", f"stop too wide ({risk / atr_now:.1f} ATR > {p['max_stop_atr']:g})")
    target = entry + s * p["target_r"] * risk
    row["stages"].append(stage("construction", "pass", entry=round(entry, 2), stop=round(stop, 2),
                               target=round(target, 2), rr=p["target_r"]))

    # Score (ranking only; the book is shadow).
    mid = (p["min_depth_atr"] + p["max_depth_atr"]) / 2
    half = (p["max_depth_atr"] - p["min_depth_atr"]) / 2 or 1.0
    factors = {"level": 25.0 if sw["kind"] == "prev_day" else 15.0,
               "depth": round(20 * max(0.0, 1 - abs(sw["depth_atr"] - mid) / half), 1),
               "sweep_volume": round(20 * min(1.0, vol_sweep / 2.0), 1),
               "reclaim_close": round(20 * _close_pos(hourly[reclaim], s), 1),
               "reclaim_speed": round(15 * (1 - (reclaim - sw["sweep_index"]) / max(1, int(p["reclaim_bars"]))), 1)}
    score = round(sum(factors.values()))
    min_shortlist = get_config().global_.scoring.min_shortlist_score
    row["stages"].append(stage("scoring", "pass" if score >= min_shortlist else "below_threshold", score=score))
    row.update({
        "valid": True, "trackable": True, "reject_reason": None, "entry": round(entry, 2),
        "stop": round(stop, 2), "target": round(target, 2), "risk_per_unit": round(risk, 2),
        "rr": float(p["target_r"]), "atr": round(atr_now, 4), "stop_atr": round(risk / atr_now, 2),
        "score": score, "factors": factors, "signal_close": round(entry, 2), "next_level": None,
        "vol_ratio": round(vol_sweep, 2), "htf_trend": None, "risk_mult": 1.0, "soft_checks": {},
        "pattern": {"kind": "liquidity_sweep", "level": round(sw["price"], 2), "level_kind": sw["kind"],
                    "level_formed": sw["formed"], "sweep_ts": hourly[sw["sweep_index"]]["ts"][:16],
                    "reclaim_ts": hourly[reclaim]["ts"][:16], "extreme": round(sw["extreme"], 2),
                    "depth_atr": round(sw["depth_atr"], 2), "volume_sweep": round(vol_sweep, 2),
                    "volume_reclaim": round(vol_reclaim, 2), "volume_rule": p["volume"], "entry_rule": p["entry"]},
    })
    # Tracked for comparison, never shortlisted or alerted (28 Dec 2026).
    stop_pct, tracked = 100 * risk / entry, []
    if stop_pct < p["min_stop_pct"]:
        tracked.append(("construction", f"stop only {stop_pct:.2f}% away (minimum {p['min_stop_pct']:g}%)"))
    if p["max_volume_mult"] and vol_sweep > p["max_volume_mult"]:
        tracked.append(("volume", f"sweep bar volume {vol_sweep:.1f}x is more like a real break "
                                  f"(maximum {p['max_volume_mult']:g}x)"))
    if p["same_bar_reclaim"] and reclaim != sw["sweep_index"]:
        tracked.append(("trigger", f"closed back {reclaim - sw['sweep_index']} bar(s) after the sweep, not on the same bar"))
    if tracked:
        row.update(valid=False, reject_reason="; ".join(why for _, why in tracked))
        row["stages"] += [stage(step, "fail", why) for step, why in tracked]
    return row


def candidates(hourly: Sequence[dict], daily: Sequence[dict], p: dict, *, directions=("long", "short"),
               own_regime: str | None = None, regime: str | None = None, nse: bool = True,
               volume_bars: Sequence[dict] | None = None) -> list[dict]:
    """Every enabled setup × direction at the last 1H bar (hourly futures / MCX scan, MCX replay).
    Rows with no sweep reclaimed on this bar (most instruments, most bars) are left out."""
    rows = [build(hourly, daily, setup, d, p, own_regime=own_regime, regime=regime, nse=nse, volume_bars=volume_bars)
            for setup in p["setups"] for d in directions]
    return [r for r in rows if not r.get("quiet")]
