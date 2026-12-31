"""The liquidity sweep on older prices, with five exits / filters (asked 31 Dec 2026; backtest only, no live rule reads this).

The sweep's live rules were chosen on trades from December 2025 on, so those trades can't show whether they work. This
replays the same stock-futures rules on 1H prices from before that, which no sweep rule was chosen on:

  now       the live rules
  no_div    skips sweeps with RSI divergence
  shallow   skips deep sweeps (``deep_atr`` 1H ATR or more through the level)
  later     breakeven and trailing start at ``later_r`` R instead of 1R
  steps     breakeven at ``steps.start_r`` R, then the stop moves up ``steps.step_r`` R for every further ``step_r`` R
            (instead of the ATR trail). With the 2R target that is two moves: the entry at 1R, +0.5R at 1.5R

Signals come from the live ``liquidity_sweep.build()``. Every version keeps its own book (one open trade per stock).
All R are after stock-futures costs. The stop moves only once a bar has closed beyond the new level, as live.

Prices: 1H bars are a separate download (interval ``60minute_long``; "Download older 1H prices" on the Rule Backtest
page), read by nothing live. The daily bars are the ``day_long`` series of the book strategies.

Settings, dates, versions and the pass bar: ``sweep_older`` in config/research.yaml, fixed before the first run.
"""

from __future__ import annotations

import bisect
import copy
from datetime import date, datetime, timedelta
from typing import Callable, Sequence

HOURLY, DAILY = "60minute_long", "day_long"      # their own keys in the candles table
MAIN = "now"


def settings() -> dict:
    from backend.research.config import load
    return copy.deepcopy(load()["sweep_older"])


def names(x: dict) -> dict[str, str]:
    st = x["steps"]
    return {MAIN: "Today's rules", "no_div": "Skip RSI divergence",
            "shallow": f"Skip deep sweeps ({x['deep_atr']:g} ATR or more)",
            "later": f"Breakeven and trail from {x['later_r']:g}R",
            "steps": f"Breakeven at {st['start_r']:g}R, then a step every {st['step_r']:g}R"}


def setup_of(version: str) -> str:
    return f"sweep_{version}"


def check_dates(start: date, end: date, x: dict) -> None:
    if start.isoformat() != x["start"] or end.isoformat() != x["end"]:
        raise ValueError(f"this test has fixed dates: set From to {x['start']} and To to {x['end']}")


def step_exit(c: dict, path: Sequence[dict], base: dict, time_stop: str, start_r: float, step_r: float) -> dict:
    """Follows a filled trade (``base``: ``simulate``'s fill) with a stop that locks 0R at ``start_r`` and ``step_r``
    more for every further ``step_r``. Same conventions as ``journal.simulate``: stop first, gaps at the open."""
    from backend.journal.simulate import _exit, _touch
    s = 1 if c["direction"] == "long" else -1
    fill, risk, target, level = base["fill_price"], base["risk_per_unit"], c["target"], c["stop"]
    first = next(i for i, b in enumerate(path) if b["ts"] == base["fill_ts"])
    best = worst = 0.0

    def reason(gap: bool) -> str:
        if level == c["stop"]:
            return "gap_stop" if gap else "stop"
        return "breakeven_stop" if abs(level - fill) < 1e-9 else "trail_stop"
    for i in range(first, len(path)):
        b = path[i]
        if i > first:
            if s * (b["open"] - level) <= 0:
                return _exit(b, b["open"], reason(True), fill, risk, s, best, max(worst, s * (fill - b["open"])), i)
            if s * (b["open"] - target) >= 0:
                return _exit(b, b["open"], "target", fill, risk, s, max(best, s * (b["open"] - fill)), worst, i)
        if _touch(b, level, s, "adverse"):
            return _exit(b, level, reason(False), fill, risk, s, best, max(worst, s * (fill - level)), i)
        if _touch(b, target, s, "favour"):
            return _exit(b, target, "target", fill, risk, s, max(best, s * (target - fill)), worst, i)
        best = max(best, s * ((b["high"] if s > 0 else b["low"]) - fill))
        worst = max(worst, s * (fill - (b["low"] if s > 0 else b["high"])))
        if best >= start_r * risk - 1e-9:
            for n in range(int((best / risk - start_r) / step_r + 1e-9), -1, -1):    # the highest level the bar closed beyond
                new = fill + s * n * step_r * risk
                if s * (b["close"] - new) > 0:
                    if s * (new - level) > 0:
                        level = new
                    break
        if b["ts"][:10] >= time_stop and b.get("eod", True):
            return _exit(b, b["close"], "time_stop", fill, risk, s, best, worst, i)
    return {"status": "open", "mfe_r": round(best / risk, 3), "mae_r": round(worst / risk, 3)}


def sessions_of(hourly: list[dict]) -> list[str]:
    """Real sessions, from the prices: there is no holiday list before 2025."""
    return sorted({b["ts"][:10] for b in hourly if b["ts"][11:16] == "09:15"})


def find_sweeps(hourly: list[dict], daily: list[dict], p: dict, x: dict, nifty: tuple[list[str], list],
                note: Callable[[str], None] = lambda k: None) -> list[dict]:
    """Every sweep of one stock that today's rules take, best score first within an hour: ``{j (its bar), c (the live
    signal), path (the bars after it, up to the last holding day), last, market (NIFTY's regime before the day)}``."""
    from backend.backtest.engine import mark_eod
    from backend.backtest.turning_points import split_bars
    from backend.signals import liquidity_sweep
    from backend.signals.regime import label_series, regime_at
    days = [b["ts"][:10] for b in daily]
    labels, sessions = label_series(daily), sessions_of(hourly)
    splits = split_bars(hourly)
    news = set(x["event_days"])
    reach = 0 if p["same_bar_reclaim"] else int(p["reclaim_bars"]) - 1
    checks = sorted({(w + k, d) for d in ("long", "short") for w in liquidity_sweep.sweep_bars(hourly, d, p)
                     for k in range(reach + 1) if w + k < len(hourly)})
    found = []
    for j, direction in checks:
        bar = hourly[j]
        day = bar["ts"][:10]
        if not x["start"] <= day <= x["end"] or bar["ts"][11:16] >= "14:15":      # entry would start in the last 30 minutes
            continue
        k = bisect.bisect_left(days, day)                    # completed daily bars are [0, k)
        own = regime_at(labels, k - 1) if k else None
        if own not in p["range_regimes"]:
            continue
        if day in news:
            note("skipped: RBI / Budget day")
            continue
        c = liquidity_sweep.build(hourly[max(0, j - 399):j + 1], daily[max(0, k - 300):k], "sweep_range", direction, p,
                                  own_regime=own, nse=True)
        if not c["valid"]:
            continue
        at = bisect.bisect_left(sessions, day)
        last = sessions[at:at + int(p["max_hold_trading_days"])][-1]
        n = bisect.bisect_right([b["ts"][:10] for b in hourly[j + 1:j + 80]], last)
        if any(j - int(p["level_lookback"]) < i <= j + n for i in splits):
            note("skipped: a split or bonus in the prices")
            continue
        path = mark_eod(hourly[j + 1:j + 1 + n])
        if not path:
            continue
        before = bisect.bisect_left(nifty[0], day)
        found.append({"j": j, "c": c, "path": path, "last": last, "market": regime_at(nifty[1], before - 1) if before else None})
    return sorted(found, key=lambda f: (f["j"], -f["c"]["score"]))


def entry_until(ts: str, entry_bars: int) -> str:
    return (datetime.fromisoformat(ts) + timedelta(hours=1 + entry_bars)).isoformat(timespec="seconds")


def stock_trades(symbol: str, hourly: list[dict], daily: list[dict], p: dict, x: dict, rule: dict, entry_bars: int,
                 cost_bps: float, nifty: tuple[list[str], list], note: Callable[[str], None] = lambda k: None) -> list[dict]:
    """Every version's trades of one stock, in time order, one open trade per version."""
    from backend.backtest.batch import cost_r
    from backend.backtest.engine import _record, _simulate
    from backend.backtest.sweep_momentum import Momentum
    momentum = Momentum(hourly)
    later = {**rule, "breakeven_at_r": x["later_r"], "trail_start_r": x["later_r"]}
    found = [(f["c"], ts, f["path"], entry_until(ts, entry_bars), f["last"],
              momentum.tags(f["j"], f["c"]["pattern"], f["c"]["direction"])["rsi_divergence"], f["market"])
             for f in find_sweeps(hourly, daily, p, x, nifty, note) for ts in [hourly[f["j"]]["ts"]]]
    out = []
    label = names(x)
    for version in label:
        busy = ""
        for c, ts, path, until, last, divergence, market in found:
            if busy > ts or (version == "no_div" and divergence) or (
                    version == "shallow" and c["pattern"]["depth_atr"] >= x["deep_atr"]):
                continue
            o = _simulate({**c, "exit_rule": later if version == "later" else rule}, path, until, date.fromisoformat(last),
                          "stock_futures")
            if version == "steps" and o.get("fill_ts"):
                o = {**o, "status": "open", "exit_ts": None, "exit_reason": None, "pnl_r": None, "trail": None, "fixed": None,
                     **step_exit(c, path, o, last, x["steps"]["start_r"], x["steps"]["step_r"])}
            if o["status"] == "closed":
                busy = o["exit_ts"]
            elif o["status"] == "open":
                busy = "9999"
            cost = cost_r(c["entry"], c["stop"], cost_bps) or 0.0
            r = _record({**c, "regime": market}, symbol, ts, "passed", o)
            gross, main = r["pnl_r"], version == MAIN
            r.update(setup=setup_of(version), book=f"{setup_of(version)}:{symbol}", pnl_r_gross=gross, cost_r=round(cost, 3),
                     pnl_r=round(gross - cost, 3) if gross is not None else None, trail_pnl_r=None, fixed_pnl_r=None,
                     depth_atr=c["pattern"]["depth_atr"], volume_sweep=c["pattern"]["volume_sweep"],
                     level_kind=c["pattern"]["level_kind"], rsi_divergence=divergence, stop_type="beyond the sweep extreme",
                     shadow_setup=not main, eligible=main, shortlisted=main)
            out.append(r)
    return out


def run(start: date, end: date, symbols: list[dict], nifty: list[dict], progress: Callable[[str], None] = lambda m: None,
        daily_only: bool = False, funnel=None) -> list[dict]:
    """Runner for backtest segment ``sweep_older``. ``nifty`` (the short stored series) is replaced by the long one."""
    from backend.backtest.batch import COST_KIND
    from backend.backtest.engine import _sweep_settings
    from backend.decision.config import instrument_or_live
    from backend.marketdata.candles import get_candles, last_stored
    from backend.marketdata.instruments import spot_instrument
    from backend.research.config import cost_bps
    from backend.signals import liquidity_sweep
    from backend.signals.regime import label_series
    x, p = settings(), _sweep_settings()
    check_dates(start, end, x)
    if not p or "sweep_range" not in p["setups"]:
        raise RuntimeError("the liquidity sweep is not enabled in this rule set")
    note = (lambda k: funnel.add(k)) if funnel is not None else (lambda k: None)
    inst = spot_instrument("NIFTY")
    long_nifty = get_candles(inst["instrument_token"], DAILY) if inst else []
    market = ([b["ts"][:10] for b in long_nifty], label_series(long_nifty))
    entry_bars = int((instrument_or_live("stock_futures").model_extra or {}).get("entry_valid_bars", 2))
    rule = liquidity_sweep.exit_rule("stock_futures", p)
    ready = sum(1 for s in symbols if last_stored(s["spot_token"], HOURLY) and last_stored(s["spot_token"], DAILY))
    if ready < len(symbols) * x["min_ready_share"]:
        raise RuntimeError(f"older prices are ready for only {ready} of {len(symbols)} stocks: press 'Download older 1H prices' first")
    trades = []
    for n, stock in enumerate(symbols, 1):
        hourly = get_candles(stock["spot_token"], HOURLY)
        daily = [b for b in get_candles(stock["spot_token"], DAILY) if min(b["open"], b["low"], b["close"]) > 0]
        if not hourly or not daily:
            note(f"stocks without older {'1H' if not hourly else 'daily'} prices")
        else:
            if hourly[0]["ts"][:10] < x["start"]:
                note(f"stocks with prices from {x['start']}")
            trades += stock_trades(stock["symbol"], hourly, daily, p, x, rule, entry_bars,
                                   cost_bps(COST_KIND["sweep_proxy"]), market, note)
        if n % 5 == 0 or n == len(symbols):
            progress(f"liquidity sweep on older prices: {n}/{len(symbols)} stocks")
    trades.sort(key=lambda t: (t["signal_ts"], t["setup"], t["symbol"]))
    return trades


def summary(trades: list[dict], x: dict | None = None) -> dict:
    """``{groups, checks, verdicts, notes}`` like the other sweep comparisons (R already after costs)."""
    from backend.backtest.engine import max_drawdown_r
    from backend.backtest.turning_points import _block
    x = x or settings()
    bar, split = x["pass_bar"], x["split"]
    groups, got = {}, {}
    for v, name in names(x).items():
        mine = [t for t in trades if t["setup"] == setup_of(v)]
        done = [t for t in mine if t["status"] == "closed"]

        def one(part: list[dict]) -> dict:
            return {**_block(part, 10), "still_open": sum(1 for t in part if t["status"] == "open")}
        g = got[v] = {"all": one(mine), "before": one([t for t in mine if t["signal_ts"][:10] < split]),
                      "after": one([t for t in mine if t["signal_ts"][:10] >= split]),
                      "drop": max_drawdown_r(done), "days": len({t["signal_ts"][:10] for t in done}),
                      "rest": sum(sorted(t["pnl_r"] for t in done)[:-5])}
        groups[f"{name} · whole period"] = g["all"]
        groups[f"{name} · before {split}"], groups[f"{name} · from {split}"] = g["before"], g["after"]
    checks, verdicts, base = [], {}, got[MAIN]

    def pair(g: dict) -> str:
        return " / ".join(f"{g[k]['avg_r']:+.3f}R" if g[k]["trades"] else "no trades" for k in ("before", "after"))
    for v, name in names(x).items():
        g = got[v]
        mine = [{"check": f"{name}: at least {bar['min_trades']} trades on {bar['min_days']} days",
                 "result": f"{g['all']['trades']} on {g['days']}",
                 "ok": g["all"]["trades"] >= bar["min_trades"] and g["days"] >= bar["min_days"]},
                {"check": f"{name}: profit after costs before and after {split}", "result": pair(g),
                 "ok": all((g[k].get("avg_r") or 0) > 0 for k in ("before", "after"))},
                {"check": f"{name}: still a profit without its five best trades", "result": f"{g['rest']:+.1f}R", "ok": g["rest"] > 0}]
        if v == MAIN:
            mine.append({"check": f"{name}: largest drop (for comparison)", "result": f"{g['drop']:.1f}R", "ok": True})
        else:
            most = base["drop"] * (1 + bar["max_drop_worse_pct"] / 100)
            mine += [{"check": f"{name}: better a trade than today's rules, before and after {split}",
                      "result": f"{pair(g)} (today's rules {pair(base)})",
                      "ok": all(g[k]["trades"] and base[k]["trades"] and g[k]["avg_r"] > base[k]["avg_r"] for k in ("before", "after"))},
                     {"check": f"{name}: largest drop at most {bar['max_drop_worse_pct']:g}% worse than today's rules",
                      "result": f"{g['drop']:.1f}R against {base['drop']:.1f}R", "ok": g["drop"] <= most + 1e-9}]
        checks += mine
        verdicts[name] = all(c["ok"] for c in mine)
    return {"groups": groups, "checks": checks, "verdicts": verdicts,
            "notes": ["All results are after costs. Four changes are tested at once, so one can pass by luck; a pass is a reason to "
                      "propose a change, not proof.",
                      "Today's F&O stocks only: companies that did badly and left the list are missing, which can flatter old results."]}
