"""Tops and bottoms: RSI divergence, with and without ADX (asked 23 Dec 2026; backtest only, nothing live reads this).

Three versions, each long (a possible bottom) and short (a possible top), on daily and on 1H spot bars of
the F&O stocks:

  div         regular RSI divergence (``signals.divergence.find_divergences``): price makes a lower swing low
              while RSI makes a higher one, first RSI low <= 40 (mirror for tops, >= 60). A swing is only known
              two bars after it, so the signal is always two bars late.
  div_adx     the same signal, only when ADX is at least ``adx_min`` and has fallen for two bars in a row
  div_adx_di  div_adx plus a turn in price, within ``confirm_bars`` bars: ADX still falling, a close beyond the
              previous two bars' highs (lows) and +DI crossing -DI or the two moving the trade's way

Daily signals also need the longer trend against them: bottoms below the 200-day average (the group that held
up in the Nov 2026 divergence study), tops above it. 1H signals have no such filter.

  entry   the next bar's open; skipped when it opens beyond the stop
  stop    ``stop_buffer_atr`` ATR beyond the second swing, ``min_stop_atr``-``max_stop_atr`` ATR from the entry
  exit    fixed: 2R target, the stop (a gap through it fills at the open), or ``max_hold_bars``

Control: the same stocks, side and trend filter, entered every ``control_every`` bars with a
``control_stop_atr`` stop and the same exit. A signal that can't beat ordinary days isn't finding turns.

Results are after stock-futures costs. Settings: ``turning_points`` in config/research.yaml.
"""

from __future__ import annotations

import bisect
import math
import zlib
from datetime import date
from types import SimpleNamespace
from typing import Callable

VERSIONS = {"div": "RSI divergence", "div_adx": "RSI divergence + ADX falling",
            "div_adx_di": "RSI divergence + ADX falling + price turn"}
CONTROL = "ordinary"
TIMEFRAMES = {"day": "Daily", "1h": "1H"}
SIDES = {"long": "bottoms", "short": "tops"}
MAIN = "tp_day_div"                      # the headline book, long only: the daily bottom finder
NO_TIME_STOP = "9999-12-31"


def settings() -> dict:
    from backend.research.config import load
    x = load()["turning_points"]
    return {**x, "exit": {"mode": "fixed"}}


def name_of(tf: str, version: str) -> str:
    return f"tp_{tf}_{version}"


def directional(bars: list[dict], n: int) -> tuple[list, list]:
    """+DI and -DI (Wilder), the two lines ``indicators.adx`` is built from."""
    from backend.signals.indicators import _wilder, true_ranges
    up, down = [0.0], [0.0]
    for a, b in zip(bars, bars[1:]):
        u, d = b["high"] - a["high"], a["low"] - b["low"]
        up.append(u if u > d and u > 0 else 0.0)
        down.append(d if d > u and d > 0 else 0.0)
    tr, p, m = (_wilder(v, n, start=1) for v in (true_ranges(bars), up, down))
    return ([100 * x / t if t and x is not None else None for x, t in zip(p, tr)],
            [100 * x / t if t and x is not None else None for x, t in zip(m, tr)])


def split_bars(bars: list[dict]) -> list[int]:
    """Bars that open at a usual split / bonus ratio of the previous close: stored prices aren't
    re-adjusted after a corporate action, so such a bar is not a real move."""
    from backend.research.pairs import SPLIT_MIN_MOVE, SPLIT_RATIOS, SPLIT_TOLERANCE
    out = []
    for i in range(1, len(bars)):
        a, b = bars[i - 1]["close"], bars[i]["open"]
        if a > 0 and b > 0 and abs(math.log(b / a)) >= SPLIT_MIN_MOVE and any(
                abs(b / a / q - 1) <= SPLIT_TOLERANCE for r in SPLIT_RATIOS for q in (r, 1 / r)):
            out.append(i)
    return out


def find_signals(bars: list[dict], tf: str, cfg: dict) -> list[dict]:
    """Every signal of the three versions. ``t`` is the bar whose close decides; nothing after it is used."""
    from backend.signals.divergence import find_divergences
    from backend.signals.indicators import adx, atr, sma
    d = cfg["divergence"]
    if len(bars) < 60:
        return []
    rule = SimpleNamespace(**d, stop_atr=cfg["stop_buffer_atr"], uptrend_sma=cfg["trend_sma"], bullish_context="any",
                           require_trend=False)
    a, x = atr(bars, 14), adx(bars, cfg["adx_period"])
    pdi, mdi = directional(bars, cfg["adx_period"])
    trend = sma([b["close"] for b in bars], cfg["trend_sma"])

    def fading(t: int) -> bool:
        v = x[t - 2:t + 1]
        return len(v) == 3 and None not in v and v[2] >= cfg["adx_min"] and v[0] > v[1] > v[2]

    def turned(t: int, s: int) -> bool:
        close, prev = bars[t]["close"], bars[t - 2:t]
        beyond = close > max(b["high"] for b in prev) if s > 0 else close < min(b["low"] for b in prev)
        w, o = (pdi, mdi) if s > 0 else (mdi, pdi)      # the trade's own line and the other one
        if None in (w[t], w[t - 1], o[t], o[t - 1]):
            return False
        crossed = w[t] > o[t] and w[t - 1] <= o[t - 1]
        return beyond and (crossed or (w[t] > w[t - 1] and o[t] < o[t - 1]))

    out = []
    for g in find_divergences(bars, rule, require_trend=False, apply_context=False):
        s = 1 if g["kind"] == "bullish" else -1
        t0, pivot = g["s"], g["pivot2_price"]

        def allowed(t: int) -> bool:
            return tf != "day" or (trend[t] is not None and s * (trend[t] - bars[t]["close"]) > 0)

        def add(version: str, t: int) -> None:
            if a[t] and allowed(t):
                out.append({"version": version, "direction": "long" if s > 0 else "short", "t": t, "first": g["i1"],
                            "pivot": pivot, "atr": a[t], "stop": pivot - s * cfg["stop_buffer_atr"] * a[t],
                            "adx": round(x[t], 1) if x[t] is not None else None,
                            "rsi": [g["pivot1_rsi"], g["pivot2_rsi"]], "bars_after_turn": t - g["i2"]})
        add("div", t0)
        if fading(t0):
            add("div_adx", t0)
        for t in range(t0, min(len(bars), t0 + cfg["confirm_bars"] + 1)):
            if (bars[t]["low"] < pivot) if s > 0 else (bars[t]["high"] > pivot):
                break                                   # a new extreme: this turn failed
            if fading(t) and turned(t, s):
                add("div_adx_di", t)
                break
    return out


def control_signals(bars: list[dict], tf: str, symbol: str, first: int, cfg: dict) -> list[dict]:
    """Ordinary entries: every ``control_every`` bars, the same trend filter, no other condition."""
    from backend.signals.indicators import atr, sma
    a, trend = atr(bars, 14), sma([b["close"] for b in bars], cfg["trend_sma"])
    step = cfg[tf]["control_every"]
    out = []
    for t in range(first + zlib.crc32(symbol.encode()) % step, len(bars), step):
        for s, side in ((1, "long"), (-1, "short")):
            if not a[t] or (tf == "day" and (trend[t] is None or s * (trend[t] - bars[t]["close"]) <= 0)):
                continue
            out.append({"version": CONTROL, "direction": side, "t": t, "first": t, "atr": a[t], "stop": None})
    return out


def make_trade(symbol: str, sig: dict, bars: list[dict], tf: str, cost_side: float, roll: float, cfg: dict,
               splits: list[int] = ()) -> tuple[dict | None, str]:
    from backend.journal.simulate import simulate
    t, s, atr = sig["t"], 1 if sig["direction"] == "long" else -1, sig["atr"]
    hold = cfg[tf]["max_hold_bars"]
    path = bars[t + 1:t + 1 + hold]
    if not path:
        return None, "no_next_bar"
    if (date.fromisoformat(path[0]["ts"][:10]) - date.fromisoformat(bars[t]["ts"][:10])).days > cfg["max_entry_gap_days"]:
        return None, "hole_in_the_price_history"
    if any(sig["first"] < i <= t + len(path) for i in splits):
        return None, "split_or_bonus"
    entry = path[0]["open"]
    stop = sig["stop"] if sig["stop"] is not None else entry - s * cfg["control_stop_atr"] * atr
    if s * (entry - stop) <= 0:
        return None, "opened_beyond_the_stop"
    if abs(entry - stop) < cfg["min_stop_atr"] * atr:
        stop = entry - s * cfg["min_stop_atr"] * atr
    risk = abs(entry - stop)
    if risk > cfg["max_stop_atr"] * atr or stop <= 0:
        return None, "stop_too_wide"
    full = len(path) == hold
    if tf != "day":
        path = [dict(b) for b in path]
        path[-1]["eod"] = full                          # the time stop closes at this bar
    out = simulate(direction=sig["direction"], entry=entry, stop=stop, target=entry + s * cfg["target_r"] * risk, atr=atr,
                   bars=path, fill_until=f"{path[0]['ts'][:10]}T23:59:59",
                   time_stop_date=path[-1]["ts"][:10] if full else NO_TIME_STOP, exit_rule=cfg["exit"])
    if out["status"] == "no_fill":
        return None, "no_fill"
    rolled = (out.get("exit_ts") or path[0]["ts"])[:7] != path[0]["ts"][:7]   # held into the next month's contract
    cost = round((2 * cost_side + (roll if rolled else 0)) / 1e4 * entry / risk, 4)
    closed = out["status"] == "closed"
    setup = name_of(tf, sig["version"])
    return {"symbol": symbol, "signal_ts": bars[t]["ts"], "setup": setup, "direction": sig["direction"], "score": None,
            "decision": "passed", "soft_checks": None, "vol_ratio": None, "entry": round(entry, 4),
            "stop": round(stop, 4), "target": round(entry + s * cfg["target_r"] * risk, 4), "rr": cfg["target_r"],
            "status": out["status"], "exit_reason": out.get("exit_reason"), "exit_ts": out.get("exit_ts"),
            "mfe_r": out.get("mfe_r"), "mae_r": out.get("mae_r"), "pnl_r_gross": out.get("pnl_r"), "cost_r": cost,
            "pnl_r": round(out["pnl_r"] - cost, 4) if closed else None, "fixed_pnl_r": None, "trail_pnl_r": None,
            "data": "daily_only" if tf == "day" else "hourly", "untested": None, "book": f"{setup}:{sig['direction']}:{symbol}",
            "adx": sig.get("adx"), "bars_after_turn": sig.get("bars_after_turn"),
            "stop_type": "2 ATR (control)" if sig["stop"] is None else "beyond the second swing"}, ""


def run(start: date, end: date, symbols: list[dict], nifty: list[dict],
        progress: Callable[[str], None] = lambda m: None, daily_only: bool = False, funnel=None) -> list[dict]:
    """Runner for backtest segment ``turning_points`` (same signature as the engine's other runners).
    ``daily_only`` leaves the 1H half out."""
    from backend.marketdata.candles import get_candles
    from backend.research.config import cost_bps
    from backend.signals.cash_swing import avg_turnover
    from backend.signals.regime import label_series, regime_at

    cfg = settings()
    lo_day, hi_day = start.isoformat(), end.isoformat()
    note = (lambda k: funnel.add(k)) if funnel is not None else (lambda k: None)
    ndates = [b["ts"][:10] for b in nifty]
    labels = label_series(nifty)
    cost, roll = cost_bps("stock_futures"), cost_bps("roll")
    trades: list[dict] = []
    for n, stock in enumerate(symbols, 1):
        for tf in ("day",) if daily_only else ("day", "1h"):
            bars = get_candles(stock["spot_token"], "day" if tf == "day" else "60minute", limit=20000)
            if len(bars) < 60:
                note(f"{tf}: stocks_without_enough_history")
                continue
            splits = split_bars(bars)
            first = bisect.bisect_left([b["ts"][:10] for b in bars], lo_day)
            busy: dict[tuple, str] = {}
            for sig in find_signals(bars, tf, cfg) + control_signals(bars, tf, stock["symbol"], first, cfg):
                t, setup = sig["t"], name_of(tf, sig["version"])
                day = bars[t]["ts"][:10]
                if t < first or day > hi_day:
                    continue
                side = f"{setup} {sig['direction']}"
                note(f"{side}: signals")
                if tf == "day" and avg_turnover(bars[max(0, t - 19):t + 1]) < cfg["min_turnover_cr"] * 1e7:
                    note(f"{side}: dropped, turnover")
                    continue
                # One open trade per stock, version and side (the engine applies the same rule again).
                if busy.get((setup, sig["direction"]), "") > bars[t]["ts"]:
                    note(f"{side}: skipped, already in a trade")
                    continue
                trade, why = make_trade(stock["symbol"], sig, bars, tf, cost, roll, cfg, splits)
                if trade is None:
                    note(f"{side}: dropped, {why}")
                    continue
                busy[(setup, sig["direction"])] = trade["exit_ts"] or NO_TIME_STOP
                i = bisect.bisect_left(ndates, day)              # NIFTY's regime known before the day
                main = setup == MAIN and sig["direction"] == "long"
                trade.update(regime=regime_at(labels, i - 1) if i else None, shadow_setup=not main, eligible=main,
                             shortlisted=main)
                trades.append(trade)
        if n % 10 == 0 or n == len(symbols):
            progress(f"tops and bottoms: {n}/{len(symbols)} stocks")
    trades.sort(key=lambda x: (x["signal_ts"], x["setup"], x["symbol"], x["direction"]))
    return trades


def _block(rows: list[dict], by: int, z: float = 2.0) -> dict:
    """``margin_r``: ``z`` (two) standard errors, with all trades of one period (month for daily, day for 1H:
    ``by`` characters of the timestamp) counted as one bet, because stocks turn together."""
    done = [t for t in rows if t.get("status") == "closed" and t.get("pnl_r") is not None]
    if not done:
        return {"trades": 0}
    rs = [t["pnl_r"] for t in done]
    n, avg = len(rs), sum(rs) / len(rs)
    won, lost = sum(r for r in rs if r > 0), -sum(r for r in rs if r < 0)
    bets: dict[str, float] = {}
    for t in done:
        k = t["signal_ts"][:by]
        bets[k] = bets.get(k, 0.0) + t["pnl_r"] - avg
    g = len(bets)
    margin = z * math.sqrt(g / (g - 1) * sum(x * x for x in bets.values())) / n if g > 1 else None
    return {"trades": n, "win_rate": round(100 * sum(1 for r in rs if r > 0) / n, 1), "avg_r": round(avg, 3),
            "margin_r": round(margin, 3) if margin is not None else None,
            "profit_factor": round(won / lost, 2) if lost > 0 else None, "total_r": round(sum(rs), 1),
            "avg_cost_r": round(sum(t["cost_r"] for t in done) / n, 3)}


def summary(trades: list[dict], split_date: str | None = None, cfg: dict | None = None) -> dict:
    """One row per timeframe, side and version (the control last), before / after the split, and the pass
    bar set before the first run. The 1H half has its own split: its history is only about a year."""
    cfg = cfg or settings()
    need = cfg["pass_bar"]["min_trades"]
    rows = []
    for tf, tf_name in TIMEFRAMES.items():
        split = split_date if tf == "day" else cfg["1h"]["split_date"]
        by = 7 if tf == "day" else 10
        for side, side_name in SIDES.items():
            blocks = {}
            for v in (*VERSIONS, CONTROL):
                mine = [t for t in trades if t["setup"] == name_of(tf, v) and t["direction"] == side]
                blocks[v] = {"all": _block(mine, by)}
                if split:
                    blocks[v]["before"] = _block([t for t in mine if t["signal_ts"][:10] < split], by)
                    blocks[v]["after"] = _block([t for t in mine if t["signal_ts"][:10] >= split], by)
            base = blocks[CONTROL]
            for v, b in blocks.items():
                row = {"name": f"{tf_name} {side_name}: {VERSIONS.get(v, 'ordinary days (control)')}", "split": split,
                       "control": v == CONTROL, "passed": None, "failed": [], **b}
                if v != CONTROL and split:
                    full, parts = b["all"], [(b["before"], base["before"]), (b["after"], base["after"])]
                    avg = full.get("avg_r")
                    checks = {
                        f"at least {need} trades in each period": all(p["trades"] >= need for p, _ in parts),
                        "positive after costs in both periods": all(p.get("avg_r", -1) > 0 for p, _ in parts),
                        "better than ordinary days in both periods": all(
                            c.get("avg_r") is not None and p.get("avg_r", -9) > c["avg_r"] for p, c in parts),
                        "average bigger than its luck margin": avg is not None and full["margin_r"] is not None
                        and avg > full["margin_r"],
                    }
                    row["failed"] = [k for k, ok in checks.items() if not ok]
                    row["passed"] = not row["failed"]
                rows.append(row)
    return {"rows": rows}
