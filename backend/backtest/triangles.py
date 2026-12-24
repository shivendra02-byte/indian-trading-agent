"""Ascending / descending triangle breakouts on daily bars (asked 24 Dec 2026), after costs.

Signals, levels and exit come from ``backend/signals/triangles.py`` (``instruments.triangle``), so this tests
what the evening scan trades. Per side:

* ``asc_triangle`` / ``desc_triangle`` - buy (short) after the first close beyond the line. The trade given live.
* ``..._retest`` - wait up to ``retest_bars`` for price to come back to the line and close on the right side again.
* ``plain_breakout`` - the control: the first close beyond the last ``plain_lookback`` highs with no triangle, with
  the same measured target, stop, minimum R and exit. If it does as well, the shape adds nothing.

Pass bar, set before the first run, per side and version: at least 50 trades, a profit after costs before and
after the split, and better than ordinary breakouts in both. A share's price stands in for its future on the
short side; only today's F&O stocks are shorted.
"""

from __future__ import annotations

import bisect
from datetime import date
from typing import Callable

from backend.backtest.volume_reclaim import NO_TIME_STOP, _block
from backend.signals.triangles import ASC, DESC, Side, settings, sides

PLAIN = "plain_breakout"
MIN_TRADES = 50
SIDES = (("ascending", ASC, "long"), ("descending", DESC, "short"))


def plain_breakout(side: Side, t: int) -> dict | None:
    """An ordinary breakout on bar ``t``: the first close beyond the last ``plain_lookback`` highs."""
    n, a = side.cfg["plain_lookback"], side.atr[t - 1]
    if t < n + 1 or not a:
        return None
    line = max(side.high[t - n:t])
    if side.close[t] <= line or side.close[t - 1] > max(side.high[t - n - 1:t - 1]):
        return None
    height = line - min(side.low[t - n:t])
    if height < 2 * side.cfg["min_pullback_atr"] * a:
        return None
    return {"line": line, "height": height, "last_low": min(side.low[t - 10:t]), "first": t - n, "touches": 1,
            "lows": 1, "bars": n}


def find_signals(side: Side, start: int, end: int, controls: bool = True) -> list[dict]:
    """Every signal with ``start`` <= bar <= ``end``, each using only bars up to its own. ``controls`` False:
    without the ordinary breakouts (Auto-Tune compares versions with each other)."""
    cfg, out = side.cfg, []
    name = ASC if side.long else DESC
    n = cfg["min_bars"]
    for t in range(max(start - cfg["retest_bars"], n + 1), min(end, len(side.bars) - 1) + 1):
        if not side.close[t] > max(side.high[t - n:t]):
            continue
        tri = side.triangle(t)
        tri = tri if tri and side.close[t] > tri["line"] else None
        if tri is None:
            plain = plain_breakout(side, t) if controls else None
            if plain and t >= start:
                out.append({"setup": PLAIN, "t": t, "tri": plain})
            continue
        if t >= start:
            out.append({"setup": name, "t": t, "tri": tri})
        for u in range(t + 1, min(t + cfg["retest_bars"], end, len(side.bars) - 1) + 1):
            if side.close[u] <= tri["line"]:
                break                                     # back inside: the breakout failed
            if side.low[u] <= tri["line"] + 0.25 * (side.atr[u] or 0):
                if u >= start:
                    out.append({"setup": f"{name}_retest", "t": u, "tri": tri})
                break
    return sorted(out, key=lambda x: x["t"])


def make_trade(symbol: str, side: Side, sig: dict, cost_bps_side: float, exit_rule: dict | None) -> tuple[dict | None, str]:
    from backend.journal.simulate import simulate
    cfg, t, bars = side.cfg, sig["t"], side.bars
    hold = cfg["max_hold"] if side.long else cfg["short_max_hold"]
    path = bars[t + 1:t + 1 + hold]
    if not path:
        return None, "no_next_session"
    if (date.fromisoformat(path[0]["ts"][:10]) - date.fromisoformat(bars[t]["ts"][:10])).days > 7:
        return None, "hole_in_the_price_history"
    lv = side.trade(t, sig["tri"])
    if lv.get("reject"):
        return None, {"stop": "stop_too_wide", "volu": "low_volume"}.get(lv["reject"][:4], "target_too_close")
    out = simulate(direction="long" if side.long else "short", entry=lv["entry"], stop=lv["stop"], target=lv["target"],
                   atr=lv["atr"], bars=path, fill_until=f"{path[0]['ts'][:10]}T23:59:59",
                   time_stop_date=path[-1]["ts"][:10] if len(path) == hold else NO_TIME_STOP, exit_rule=exit_rule)
    fill = out.get("fill_price") or lv["entry"]
    risk = out.get("risk_per_unit") or abs(lv["entry"] - lv["stop"])
    cost = round(2 * cost_bps_side / 1e4 * fill / risk, 4)
    closed = out["status"] == "closed"
    after = side.close[t + 1:t + 1 + cfg["false_breakout_bars"]]
    p = side.pattern(t, sig["tri"])
    return {"symbol": symbol, "signal_ts": bars[t]["ts"], "setup": sig["setup"],
            "direction": "long" if side.long else "short", "score": None, "decision": "passed", "soft_checks": None,
            "vol_ratio": p["volume_ratio"], "entry": lv["entry"], "stop": lv["stop"], "target": lv["target"],
            "rr": lv["rr"], "status": out["status"], "exit_reason": out.get("exit_reason"), "exit_ts": out.get("exit_ts"),
            "mfe_r": out.get("mfe_r"), "mae_r": out.get("mae_r"), "pnl_r_gross": out.get("pnl_r"), "cost_r": cost,
            "pnl_r": round(out["pnl_r"] - cost, 4) if closed else None, "fixed_pnl_r": None, "trail_pnl_r": None,
            "data": "daily_only", "untested": None, "book": f"{sig['setup']}:{side.long}:{symbol}",
            "false_breakout": any(c <= sig["tri"]["line"] for c in after), "touches": p["touches"],
            "pattern_bars": p["bars"], "line": p["line"], "stop_type": "beyond the last low"}, ""


def run(start: date, end: date, symbols: list[dict], nifty: list[dict],
        progress: Callable[[str], None] = lambda m: None, daily_only: bool = False, funnel=None,
        bars_for: Callable[[int], list[dict]] | None = None, only: str | None = None,
        keep: Callable[[str, str | None], bool] | None = None) -> list[dict]:
    """Runner for backtest segment ``triangles`` (same signature as the engine's other runners).

    Auto-Tune passes ``only`` (one entry, "breakout" or "retest", no control group) and ``keep`` (side and NIFTY
    regime of a signal → False leaves it out before it can hold the stock's place)."""
    from backend.marketdata.candles import get_candles
    from backend.marketdata.cash_universe import min_turnover_for, nifty500_symbols
    from backend.research.config import cost_bps
    from backend.signals.cash_swing import avg_turnover
    from backend.signals.regime import label_series, regime_at
    from backend.signals.triangles import exit_rule

    cfg, rule = settings(), exit_rule()
    note = (lambda k: funnel.add(k)) if funnel is not None else (lambda k: None)
    ndates, labels = [b["ts"][:10] for b in nifty], label_series(nifty)
    members = set(nifty500_symbols())
    symbols = [s for s in symbols if not members or s["symbol"] in members]
    trades: list[dict] = []
    for n, stock in enumerate(symbols, 1):
        bars = bars_for(stock["spot_token"]) if bars_for else get_candles(stock["spot_token"], "day", limit=5000)
        days = [b["ts"][:10] for b in bars]
        warm = cfg["max_bars"]
        lo, hi = bisect.bisect_left(days, start.isoformat()), bisect.bisect_right(days, end.isoformat()) - 1
        if len(bars) <= warm:
            note("stocks_without_enough_history")
            continue
        note("stocks_tested_from_the_start" if lo >= warm else "stocks_tested_from_a_later_date")
        floor = min_turnover_for(stock, cfg["min_turnover"])
        for side in sides(bars, cfg):
            if not side.long and not stock.get("fno", True):
                continue
            cost = cost_bps("cash" if side.long else "stock_futures")
            busy: dict[str, str] = {}
            for sig in find_signals(side, max(lo, warm), hi, controls=only is None):
                t, name = sig["t"], sig["setup"]
                if only and name.endswith("_retest") != (only == "retest"):
                    continue
                i = bisect.bisect_right(ndates, bars[t]["ts"][:10])
                regime = regime_at(labels, i - 1) if i else None
                if keep and not keep("long" if side.long else "short", regime):
                    continue
                label = f"{name}_{'long' if side.long else 'short'}" if name == PLAIN else name
                note(f"{label}_signals")
                if avg_turnover(bars[:t + 1][-20:]) < floor:
                    note(f"{label}_dropped_turnover")
                    continue
                if busy.get(name, "") > bars[t]["ts"]:
                    note(f"{label}_skipped_already_in_a_trade")
                    continue
                trade, why = make_trade(stock["symbol"], side, sig, cost, rule)
                if trade is None:
                    note(f"{label}_dropped_{why}")
                    continue
                if trade["status"] in ("closed", "open"):
                    busy[name] = trade["exit_ts"] or NO_TIME_STOP
                main = name in (ASC, DESC)
                trade.update(regime=regime, shadow_setup=not main, eligible=main,
                             shortlisted=main)
                trades.append(trade)
        if n % 20 == 0 or n == len(symbols):
            progress(f"triangles: {n}/{len(symbols)} stocks")
    trades.sort(key=lambda x: (x["signal_ts"], x["setup"], x["symbol"]))
    return trades


def summary(trades: list[dict], split_date: str | None = None) -> dict:
    """Per side: both entries next to ordinary breakouts, before / after the split, and the pass bar."""
    out = {}
    for key, setup, direction in SIDES:
        mine = [t for t in trades if t["direction"] == direction]
        groups, versions = {}, {}
        for name, label in ((setup, "Breakout"), (f"{setup}_retest", "Return to the line"), (PLAIN, "Ordinary breakout")):
            rows = [t for t in mine if t["setup"] == name]
            whole = groups[f"{label}, whole period"] = _block(rows)
            parts = []
            if split_date:
                parts = [_block([t for t in rows if t["signal_ts"][:10] < split_date]),
                         _block([t for t in rows if t["signal_ts"][:10] >= split_date])]
                groups[f"{label}, before the split"], groups[f"{label}, after the split"] = parts
            versions[label] = (whole, parts, rows)
        checks, verdicts = [], {}
        base = versions["Ordinary breakout"][1]
        for label in ("Breakout", "Return to the line"):
            whole, parts, rows = versions[label]
            if not split_date:
                continue
            avgs, ctrl = [p.get("avg_r") for p in parts], [p.get("avg_r") for p in base]
            show = lambda xs: " / ".join("no trades" if x is None else f"{x:+.3f}R" for x in xs)  # noqa: E731
            these = [
                {"check": f"{label}: at least {MIN_TRADES} trades", "result": str(whole["trades"]), "ok": whole["trades"] >= MIN_TRADES},
                {"check": f"{label}: profit after costs before and after the split", "result": show(avgs),
                 "ok": all(x is not None and x > 0 for x in avgs)},
                {"check": f"{label}: better than ordinary breakouts in both", "result": f"{show(avgs)} vs {show(ctrl)}",
                 "ok": all(x is not None and y is not None and x > y for x, y in zip(avgs, ctrl))}]
            checks += these
            verdicts[label] = all(c["ok"] for c in these)
        done = [t for t in versions["Breakout"][2] if t["status"] == "closed" and t.get("pnl_r") is not None]
        notes = []
        if done:
            false = [t for t in done if t["false_breakout"]]
            vol = [t for t in done if (t.get("vol_ratio") or 0) >= 1.5]
            avg = lambda xs: f"{sum(t['pnl_r'] for t in xs) / len(xs):+.3f}R" if xs else "none"  # noqa: E731
            rest = [t for t in done if t not in false]
            quiet = [t for t in done if t not in vol]
            notes = [f"False breakouts (a close back inside within {settings()['false_breakout_bars']} days): "
                     f"{len(false)} of {len(done)}, average {avg(false)}; the others {avg(rest)}.",
                     f"Volume at least 1.5x on the breakout: {len(vol)} trades, average {avg(vol)}; "
                     f"less volume: {len(quiet)} trades, {avg(quiet)}."]
        out[key] = {"groups": groups, "checks": checks, "notes": notes, "verdicts": verdicts,
                    "passed": any(verdicts.values()) if split_date else None}
    return out
