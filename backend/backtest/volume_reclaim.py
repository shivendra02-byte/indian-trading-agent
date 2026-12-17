"""High-volume candle reclaim on daily cash bars (asked 17 Dec 2026; backtest only, nothing live reads this).

The idea, from "The Golden Nuggets" (Mitesh Patel's posts: Tata Global, Bharat Forge, UPL, BEL): someone
sold heavily, price did not follow through, and it then closes back above that candle. The author never
backtested it and gives no numbers; every number here is ours, fixed before the first run.

  candle    a red daily bar (close below open) on at least ``volume_mult`` x its previous
            ``volume_avg_days``-day average volume, at most ``lookback`` sessions before the signal
  trigger   the first close above that candle's high (the latest such candle when several qualify)
  entry     the next session's open
  stop      ``stop_buffer_atr`` ATR below the lowest low from the candle to the signal, at least
            ``min_stop_atr`` ATR from the entry; skipped when wider than ``max_stop_pct``
  exit      the cash books' exit: breakeven at 1R, then 2 ATR behind the best close; target ``target_r`` R

Control (``any_reclaim``): exactly the same on red candles with *less* volume than that. It answers the
only question that matters here: does the heavy volume add anything? A bar that signals for the
high-volume version is never also a control signal, so no trade is in both.

Long only (delivery). Results are after costs. Settings: ``volume_reclaim`` in config/research.yaml.
"""

from __future__ import annotations

import bisect
import math
from datetime import date
from typing import Callable

VOLUME, CONTROL = "vol_reclaim", "any_reclaim"
NO_TIME_STOP = "9999-12-31"


def settings() -> dict:
    from backend.research.config import load
    x = load().get("volume_reclaim") or {}
    bar = x.get("pass_bar") or {}
    return {
        "volume_mult": float(x.get("volume_mult", 2.0)),
        "volume_avg_days": int(x.get("volume_avg_days", 50)),
        "lookback": int(x.get("lookback", 10)),
        "atr_period": int(x.get("atr_period", 14)),
        "stop_buffer_atr": float(x.get("stop_buffer_atr", 0.25)),
        "min_stop_atr": float(x.get("min_stop_atr", 1.0)),
        "max_stop_pct": float(x.get("max_stop_pct", 8.0)),
        "target_r": float(x.get("target_r", 2.5)),
        "exit": dict(x.get("exit") or {"mode": "breakeven_trail", "breakeven_at_r": 1.0, "breakeven_lock_r": 0.0,
                                       "trail_start_r": 1.0, "trail_atr": 2.0}),
        "max_hold_bars": int(x.get("max_hold_bars", 60)),
        "max_entry_gap_days": int(x.get("max_entry_gap_days", 7)),
        "min_turnover_cr": float(x.get("min_turnover_cr", 50)),
        "min_trades": int(bar.get("min_trades", 100)),
        "min_profit_factor": float(bar.get("min_profit_factor", 1.2)),
    }


def volume_ratios(bars: list[dict], n: int) -> list[float | None]:
    """Each bar's volume against the average of the ``n`` bars before it; None without a full history."""
    out: list[float | None] = []
    total = 0.0
    vols = [float(b.get("volume") or 0) for b in bars]
    for i, v in enumerate(vols):
        out.append(v / (total / n) if i >= n and total > 0 else None)
        total += v - (vols[i - n] if i >= n else 0.0)
    return out


def find_signals(bars: list[dict], cfg: dict, start: int = 0) -> list[dict]:
    """Every reclaim whose signal bar is at or after ``start``: at most one per bar, using only bars up
    to it. ``t``: signal bar, ``k``: the red candle, ``low``: the lowest low from ``k`` to ``t``."""
    ratios = volume_ratios(bars, cfg["volume_avg_days"])
    out = []
    for t in range(max(start, 1), len(bars)):
        close = bars[t]["close"]
        best_close = -math.inf              # highest close between the candle and the signal bar
        low = bars[t]["low"]
        hits: dict[str, dict] = {}
        for k in range(t - 1, max(-1, t - 1 - cfg["lookback"]), -1):
            c = bars[k]
            low = min(low, c["low"])
            if ratios[k] is not None and c["close"] < c["open"] and close > c["high"] >= best_close:
                setup = VOLUME if ratios[k] >= cfg["volume_mult"] else CONTROL
                hits.setdefault(setup, {"setup": setup, "t": t, "k": k, "level": c["high"], "low": low,
                                        "candle_volume": round(ratios[k], 2)})
            best_close = max(best_close, c["close"])
        hit = hits.get(VOLUME) or hits.get(CONTROL)
        if hit:
            out.append(hit)
    return out


def make_trade(symbol: str, sig: dict, bars: list[dict], atr: float, cost_bps_side: float,
               cfg: dict) -> tuple[dict | None, str]:
    """Enter at the open after the signal. Returns (trade, "") or (None, why not)."""
    from backend.journal.simulate import simulate
    t = sig["t"]
    path = bars[t + 1:t + 1 + cfg["max_hold_bars"]]
    if not path:
        return None, "no_next_session"
    gap = date.fromisoformat(path[0]["ts"][:10]) - date.fromisoformat(bars[t]["ts"][:10])
    if gap.days > cfg["max_entry_gap_days"]:
        return None, "hole_in_the_price_history"
    entry = path[0]["open"]
    stop = sig["low"] - cfg["stop_buffer_atr"] * atr
    if entry <= stop:
        return None, "opened_below_the_stop"
    floored = entry - stop < cfg["min_stop_atr"] * atr
    if floored:
        stop = entry - cfg["min_stop_atr"] * atr
    risk = entry - stop
    if stop <= 0 or 100 * risk / entry > cfg["max_stop_pct"]:
        return None, "stop_too_wide"
    target = entry + cfg["target_r"] * risk
    full = len(path) == cfg["max_hold_bars"]
    out = simulate(direction="long", entry=entry, stop=stop, target=target, atr=atr, bars=path,
                   fill_until=f"{path[0]['ts'][:10]}T23:59:59",
                   time_stop_date=path[-1]["ts"][:10] if full else NO_TIME_STOP, exit_rule=cfg["exit"])
    cost = round(2 * cost_bps_side / 1e4 * entry / risk, 4)
    closed = out["status"] == "closed"

    def net(r: float | None) -> float | None:
        return None if r is None else round(r - cost, 4)
    return {"symbol": symbol, "signal_ts": bars[t]["ts"], "setup": sig["setup"], "direction": "long",
            "score": None, "decision": "passed", "soft_checks": None, "vol_ratio": sig["candle_volume"],
            "entry": round(entry, 4), "stop": round(stop, 4), "target": round(target, 4), "rr": cfg["target_r"],
            "status": out["status"], "exit_reason": out.get("exit_reason"), "exit_ts": out.get("exit_ts"),
            "mfe_r": out.get("mfe_r"), "mae_r": out.get("mae_r"), "pnl_r_gross": out.get("pnl_r"), "cost_r": cost,
            "pnl_r": net(out.get("pnl_r")) if closed else None,
            "fixed_pnl_r": net((out.get("fixed") or {}).get("pnl_r")), "trail_pnl_r": None,
            "data": "daily_only", "untested": None, "book": f"{sig['setup']}:{symbol}",
            "candle_day": bars[sig["k"]]["ts"][:10], "bars_after_candle": t - sig["k"],
            "stop_type": "1 ATR minimum" if floored else "below the low since the candle"}, ""


def run(start: date, end: date, symbols: list[dict], nifty: list[dict],
        progress: Callable[[str], None] = lambda m: None, daily_only: bool = False, funnel=None) -> list[dict]:
    """Runner for backtest segment ``volume_reclaim`` (same signature as the engine's other runners)."""
    from backend.marketdata.candles import get_candles
    from backend.marketdata.cash_universe import min_turnover_for
    from backend.research.config import cost_bps
    from backend.signals.cash_swing import avg_turnover
    from backend.signals.indicators import atr as atr_series
    from backend.signals.regime import label_series, regime_at

    cfg = settings()
    lo_day, hi_day = start.isoformat(), end.isoformat()
    note = (lambda k: funnel.add(k)) if funnel is not None else (lambda k: None)
    ndates = [b["ts"][:10] for b in nifty]
    labels = label_series(nifty)
    cost = cost_bps("cash")
    trades: list[dict] = []
    for n, stock in enumerate(symbols, 1):
        bars = get_candles(stock["spot_token"], "day", limit=5000)
        first = bisect.bisect_left([b["ts"][:10] for b in bars], lo_day)
        if len(bars) <= cfg["volume_avg_days"]:
            note("stocks_without_enough_history")
            continue
        # A stock whose stored bars begin inside the period is tested from the day its averages are ready.
        note("stocks_tested_from_the_start" if first >= cfg["volume_avg_days"] else "stocks_tested_from_a_later_date")
        atr = atr_series(bars, cfg["atr_period"])
        floor = min_turnover_for(stock, cfg["min_turnover_cr"] * 1e7)
        control_busy_until = ""
        for sig in find_signals(bars, cfg, first):
            t = sig["t"]
            day = bars[t]["ts"][:10]
            if day > hi_day:
                break
            name = sig["setup"]
            note(f"{name}_signals")
            if avg_turnover(bars[:t + 1][-20:]) < floor:
                note(f"{name}_dropped_turnover")
                continue
            if not atr[t]:
                note(f"{name}_dropped_no_atr")
                continue
            # One open trade per stock and version: the engine applies it to every run, but ordinary reclaims
            # are so common that storing the overlapping ones would make the run many times larger.
            if name == CONTROL and control_busy_until > bars[t]["ts"]:
                note(f"{name}_skipped_already_in_a_trade")
                continue
            trade, why = make_trade(stock["symbol"], sig, bars, atr[t], cost, cfg)
            if trade is None:
                note(f"{name}_dropped_{why}")
                continue
            if name == CONTROL:
                control_busy_until = trade["exit_ts"] or NO_TIME_STOP
            i = bisect.bisect_right(ndates, day)       # NIFTY's regime at the same close
            main = name == VOLUME
            trade.update(regime=regime_at(labels, i - 1) if i else None, shadow_setup=not main, eligible=main,
                         shortlisted=main)
            trades.append(trade)
        if n % 20 == 0 or n == len(symbols):
            progress(f"volume reclaim: {n}/{len(symbols)} stocks")
    trades.sort(key=lambda x: (x["signal_ts"], x["setup"], x["symbol"]))
    return trades


def _block(rows: list[dict]) -> dict:
    """``margin_r``: two standard errors of the average, with the trades of one signal month treated as one
    bet (stocks reclaim together after a market dip, so counting each trade would look too certain)."""
    done = [t for t in rows if t.get("status") == "closed" and t.get("pnl_r") is not None]
    out: dict = {"trades": len(done), "still_open": sum(1 for t in rows if t.get("status") == "open")}
    if not done:
        return out
    rs = [t["pnl_r"] for t in done]
    n, avg = len(rs), sum(rs) / len(rs)
    won, lost = sum(r for r in rs if r > 0), -sum(r for r in rs if r < 0)
    months: dict[str, float] = {}
    for t in done:
        m = t["signal_ts"][:7]
        months[m] = months.get(m, 0.0) + t["pnl_r"] - avg
    g = len(months)
    margin = 2 * math.sqrt(g / (g - 1) * sum(x * x for x in months.values())) / n if g > 1 else None
    return {**out, "months": g, "win_rate": round(100 * sum(1 for r in rs if r > 0) / n, 1),
            "avg_r": round(avg, 3), "margin_r": round(margin, 3) if margin is not None else None,
            "profit_factor": round(won / lost, 2) if lost > 0 else None, "total_r": round(sum(rs), 2),
            "avg_cost_r": round(sum(t["cost_r"] for t in done) / n, 3)}


def reclaim_summary(trades: list[dict], split_date: str | None = None, cfg: dict | None = None) -> dict:
    """High-volume reclaims next to the control, before and after the split, and the pass bar that was set
    before the first run. ``passed`` is None without a split date: the bar is only for unseen data."""
    cfg = cfg or settings()
    groups: dict[str, dict] = {}
    for setup, name in ((VOLUME, "High-volume candle"), (CONTROL, "Control: normal volume")):
        mine = [t for t in trades if t["setup"] == setup]
        groups[f"{name}, whole period"] = _block(mine)
        if split_date:
            groups[f"{name}, before the split"] = _block([t for t in mine if t["signal_ts"][:10] < split_date])
            groups[f"{name}, after the split"] = _block([t for t in mine if t["signal_ts"][:10] >= split_date])
    if not split_date:
        return {"groups": groups, "checks": [], "passed": None}
    main, control = (groups[f"{n}, after the split"] for n in ("High-volume candle", "Control: normal volume"))
    avg, base, pf = main.get("avg_r"), control.get("avg_r"), main.get("profit_factor")
    no_losses = main["trades"] > 0 and pf is None
    checks = [
        {"check": f"At least {cfg['min_trades']} trades", "result": str(main["trades"]),
         "ok": main["trades"] >= cfg["min_trades"]},
        {"check": "Positive after costs", "result": "no trades" if avg is None else f"{avg:+.3f}R a trade",
         "ok": avg is not None and avg > 0},
        {"check": f"Profit factor above {cfg['min_profit_factor']:g}",
         "result": "no losing trades" if no_losses else "no trades" if pf is None else f"{pf:.2f}",
         "ok": no_losses or (pf is not None and pf > cfg["min_profit_factor"])},
        {"check": "Better than the control",
         "result": "not comparable" if avg is None or base is None else f"{avg:+.3f}R vs {base:+.3f}R",
         "ok": avg is not None and base is not None and avg > base},
    ]
    return {"groups": groups, "checks": checks, "passed": all(c["ok"] for c in checks)}
