"""Two rules from the Forex Factory forum (asked 29 Dec 2026), on the MCX commodities' daily bars, next to the
live EWMA book. Backtest only: never run live, never journaled, no alerts.

* ``tst_2r`` / ``tst_trail`` — "TST and EMA" (thread 1298345): the Supertrends 10/3, 12/3.5 and 14/6 all on one side,
  the 10 EMA beyond the 25 EMA, the close beyond both and within ``near_ema_atr`` ATR of the 10 EMA. The first such
  close enters at the next open. Stop 2 ATR (1R). Out at 2R, or (``tst_trail``) no target and the stop follows the
  nearest Supertrend line.
* ``inside_bar`` — the same thread's daily oil rule: a day inside the day before it, with the trend (10 EMA beyond
  25 EMA, close beyond the 25). Stop order past the outer ("mother") bar for ``order_days`` sessions, dropped when a
  day closes beyond its other end; stop at the mother bar's other end (1R), target 3R.

The thread leaves some numbers open ("close to the 10 EMA", "1.5-2 ATR", "1:3 or 1:4", how long the order stays).
They were fixed in ``config/research.yaml`` before the first run, with the dates and the pass mark:
profit after costs before and after the split, enough later trades, profit factor, and more total R per R of largest
drop than the live EWMA book over the same dates. Three versions are tried, so one of them passing is not proof.
"""

from __future__ import annotations

from bisect import bisect_right
from typing import Callable

from backend.research import config as rcfg
from backend.research.breakout_study import _table, buy_and_hold
from backend.research.data import daily_bars, segments
from backend.research.rolls import Rolls
from backend.research.trend import _close_trade, _ctx, _excursion, _mark_open, _open_trade, ewma, intrabar_exit
from backend.signals.indicators import atr as wilder_atr

KEY = "forum_rules"
VERSIONS = ("tst_2r", "tst_trail", "inside_bar")
LABELS = {"tst_2r": "Triple Supertrend, out at 2R", "tst_trail": "Triple Supertrend, trailing stop",
          "inside_bar": "Inside bar breakout, out at 3R", "live": "Your live EWMA book"}


def supertrend(bars: list[dict], period: int, mult: float) -> list[tuple[int, float] | None]:
    """(side, line) per bar; the line is the stop side of the band: below price in an uptrend."""
    out: list[tuple[int, float] | None] = []
    upper = lower = side = None
    for i, (b, a) in enumerate(zip(bars, wilder_atr(bars, period))):
        if a is None:
            out.append(None)
            continue
        mid = (b["high"] + b["low"]) / 2
        up, low = mid + mult * a, mid - mult * a
        prev = bars[i - 1]["close"] if i else b["close"]
        upper = up if upper is None or up < upper or prev > upper else upper
        lower = low if lower is None or low > lower or prev < lower else lower
        if side is None:
            side = 1 if b["close"] >= mid else -1
        elif side > 0 and b["close"] < lower:
            side = -1
        elif side < 0 and b["close"] > upper:
            side = 1
        out.append((side, lower if side > 0 else upper))
    return out


def _pre(bars: list[dict], p: dict) -> dict:
    closes = [b["close"] for b in bars]
    return {"st": [supertrend(bars, int(n), float(m)) for n, m in p["supertrends"]],
            "fast": ewma(closes, int(p["ema_fast"])), "slow": ewma(closes, int(p["ema_slow"])),
            "atr": wilder_atr(bars, int(p["atr_period"]))}


def tst_side(bars: list[dict], i: int, p: dict, pre: dict) -> int:
    """+1 / -1 when every condition of the Supertrend rule holds on bar ``i``'s close, else 0."""
    lines = [s[i] for s in pre["st"]]
    a, close = pre["atr"][i], bars[i]["close"]
    if a is None or any(x is None for x in lines) or len({x[0] for x in lines}) != 1:
        return 0
    side, fast, slow = lines[0][0], pre["fast"][i], pre["slow"][i]
    ok = side * (fast - slow) > 0 and side * (close - fast) > 0 and side * (close - slow) > 0 \
        and abs(close - fast) <= float(p["near_ema_atr"]) * a
    return side if ok else 0


def inside_side(bars: list[dict], i: int, pre: dict) -> int:
    """+1 / -1 when bar ``i`` sits inside the bar before it and the averages show a trend, else 0."""
    b, m = bars[i], bars[i - 1]
    if not (b["high"] < m["high"] and b["low"] > m["low"]):
        return 0
    fast, slow = pre["fast"][i], pre["slow"][i]
    return 1 if fast > slow and b["close"] > slow else -1 if fast < slow and b["close"] < slow else 0


def simulate(version: str, bars: list[dict], p: dict, symbol: str, ctx: dict, start: str | None = None,
             end: str | None = None) -> list[dict]:
    pre, day = _pre(bars, p), [b["ts"][:10] for b in bars]
    trades: list[dict] = []
    pos: dict | None = None
    order: dict | None = None        # a waiting entry: at the next open, or a stop order past the mother bar
    stop = 0.0
    for i in range(int(p["warmup_bars"]), len(bars)):
        b = bars[i]
        if pos is None and order and not (start and day[i] < start) and not (end and day[i] > end):
            side = order["side"]
            if order["kind"] == "open":
                price = b["open"]
            else:                    # filled at the level, or at the open when the day opens past it
                hit = b["high"] >= order["level"] if side > 0 else b["low"] <= order["level"]
                price = (max if side > 0 else min)(b["open"], order["level"]) if hit else None
            if price is not None:
                risk = order["risk"] if order["kind"] == "open" else side * (price - order["stop"])
                pos = _open_trade(symbol, "long" if side > 0 else "short", day[i], price, risk, ctx,
                                  {"version": version, "signal": order["signal"]})
                target_r = {"tst_2r": p["target_r"], "inside_bar": p["inside_target_r"]}.get(version)
                pos["target"] = round(price + side * float(target_r) * risk, 2) if target_r else None
                stop, order = pos["stop"], None
        if pos is not None:
            side = 1 if pos["direction"] == "long" else -1
            # A gap past the stop only counts from the day after the fill; on the fill day the stop comes first.
            bar = b if day[i] != pos["entry_date"] else {**b, "open": pos["entry_price"]}
            hit = intrabar_exit(pos, bar, stop)
            if hit:
                trades.append(_close_trade(pos, hit[0], day[i], hit[1], ctx))
                pos = None
            else:
                _excursion(pos, b["close"])
                if version == "tst_trail":
                    same = [s[i][1] for s in pre["st"] if s[i] and s[i][0] == side]
                    # a first line that has flipped no longer trails: the stop stays where it was
                    if same:
                        near = max(same) if side > 0 else min(same)
                        stop = max(stop, near) if side > 0 else min(stop, near)
                continue
        if end and day[i] > end:
            break
        if version == "inside_bar":
            if order:
                order["left"] -= 1
                gone = b["close"] < order["stop"] if order["side"] > 0 else b["close"] > order["stop"]
                if gone or order["left"] <= 0:
                    order = None
            side = inside_side(bars, i, pre)
            if side:
                m = bars[i - 1]
                order = {"kind": "stop", "side": side, "level": m["high"] if side > 0 else m["low"],
                         "stop": m["low"] if side > 0 else m["high"], "left": int(p["order_days"]), "signal": day[i]}
        else:
            side = tst_side(bars, i, p, pre)
            order = None
            if side and tst_side(bars, i - 1, p, pre) != side:
                order = {"kind": "open", "side": side, "risk": float(p["stop_atr"]) * pre["atr"][i], "signal": day[i]}
    if pos is not None:
        trades.append(_mark_open(pos, bars[-1]["close"], day[-1], stop, ctx))
    return trades


def run_version(version: str, p: dict, start: str | None, end: str | None, cost_mult: float = 1.0,
                bars_for: Callable[[str], list[dict]] | None = None) -> list[dict]:
    out: list[dict] = []
    for symbol in p["instruments"]:
        ctx = {**_ctx(symbol), "rolls": Rolls(symbol)}
        ctx["cost_bps"] *= cost_mult
        ctx["roll_bps"] *= cost_mult
        parts = segments((bars_for or daily_bars)(symbol), int(p["max_gap_days"]))
        for n, part in enumerate(parts, 1):
            if len(part) > int(p["warmup_bars"]) + 5:
                out += simulate(version, part, p, symbol, {**ctx, "data_gap": n < len(parts)}, start, end)
    return out


def overlap_pct(trades: list[dict], live: list[dict]) -> float | None:
    """% of the days these trades were open on which the live book held the same market on the same side."""
    def spans(rows):
        out: dict[tuple, list[tuple[str, str]]] = {}
        for t in rows:
            out.setdefault((t["symbol"], t["direction"]), []).append((t["entry_date"], t.get("exit_date") or "9999"))
        return {k: sorted(v) for k, v in out.items()}
    from datetime import date, timedelta
    held, total, same = spans(live), 0, 0
    for t in trades:
        if not t.get("exit_date"):
            continue
        mine = held.get((t["symbol"], t["direction"]), [])
        starts, d = [a for a, _ in mine], date.fromisoformat(t["entry_date"])
        while d <= date.fromisoformat(t["exit_date"]):
            k = bisect_right(starts, d.isoformat()) - 1
            total += 1
            same += k >= 0 and mine[k][1] >= d.isoformat()
            d += timedelta(days=1)
    return round(100 * same / total, 0) if total else None


def _per_drop(z: dict) -> float | None:
    if not z.get("n"):
        return None
    return round(z["total_r"] / max(float(z["max_drawdown_r"] or 0), 1.0), 2)


def verdict(row: dict, live: dict, bar: dict) -> dict:
    """The pass mark of ``config/research.yaml`` (``pass_mark``), fixed before the first run."""
    before, after = row.get("train") or {}, row.get("test") or {}
    pf = after.get("profit_factor")
    mine, theirs = _per_drop(row["all"]), _per_drop(live["all"])
    checks = [
        {"check": f"At least {bar['min_later_trades']} trades after the split", "value": after.get("n", 0),
         "ok": after.get("n", 0) >= bar["min_later_trades"]},
        {"check": "Profit after costs before the split", "value": before.get("total_r"),
         "ok": (before.get("total_r") or 0) > 0},
        {"check": "Profit after costs after the split", "value": after.get("total_r"),
         "ok": (after.get("total_r") or 0) > 0},
        # no losing trade at all leaves the profit factor empty
        {"check": f"Profit factor above {bar['min_profit_factor']} after the split", "value": pf,
         "ok": bool(after.get("n")) and ((pf or 0) > bar["min_profit_factor"] or (pf is None and after["total_r"] > 0))},
        {"check": f"More profit per R of largest drop than your live EWMA ({theirs if theirs is not None else '—'})",
         "value": mine, "ok": mine is not None and theirs is not None and mine > theirs},
    ]
    return {"passed": all(c["ok"] for c in checks), "checks": checks}


def backtest(params: dict, progress: Callable[[str], None] | None = None,
             bars_for: Callable[[str], list[dict]] | None = None) -> dict:
    from backend.research import trend
    p = {**rcfg.strategy(KEY), **(params.get("overrides") or {})}
    start, end, split = params.get("start_date"), params.get("end_date"), params.get("split_date")
    bar = p["pass_mark"]
    official = start == bar["start"] and split == bar["split"]
    say = progress or (lambda _: None)
    say("live EWMA book")
    series = {s: (bars_for or daily_bars)(s) for s in p["instruments"]}
    need = int(rcfg.strategy("trend_ewma")["warmup_bars"]) + 5      # the live book's warm-up, so both are complete
    short = [s for s, b in series.items() if len(b) < need]
    live_trades, _ = trend.run_trades("trend_ewma", rcfg.strategy("trend_ewma"), start, end, bars_for)
    live = {"label": LABELS["live"], **_table(live_trades, split)}
    rows, verdicts, main = {}, {}, []
    for n, v in enumerate(VERSIONS, 1):
        say(f"rules {n}/{len(VERSIONS)}")
        trades = run_version(v, p, start, end, bars_for=bars_for)
        main = main or trades
        rows[v] = {"label": LABELS[v], **_table(trades, split)}
        double = _table(run_version(v, p, start, end, cost_mult=2.0, bars_for=bars_for), None)["all"]
        verdicts[v] = {"label": LABELS[v], "double_costs": double, "overlap_pct": overlap_pct(trades, live_trades),
                       "per_drop": _per_drop(rows[v]["all"]), **(verdict(rows[v], live, bar) if official else {})}
    return {"trades": main, "grid": [], "settings": p, "extra": {
        "variants": {**rows, "live": live},
        "buy_hold": buy_and_hold(list(p["instruments"]), start, end, split,
                                 (lambda s, _tf: bars_for(s)) if bars_for else None),
        "risk_pct": float(rcfg.load().get("risk_pct", 1.0)), "sizing": trend.sizing_table(main),
        "forum": {"official": official, "start": bar["start"], "split": bar["split"], "missing": short,
                  "history_from": {s: b[0]["ts"][:10] if b else None for s, b in series.items()},
                  "live_per_drop": _per_drop(live["all"]), "versions": verdicts}}}


LIMITS = [
    "Backtest only: nothing here runs live, sends an alert or is journaled.",
    "The forum posts leave some numbers open; ours were fixed before the first run. Three versions are tried, so one of "
    "them passing can still be luck: it would go on paper first.",
    "The live EWMA's own rules (buys only, no indices) were chosen after seeing these years, so it is a hard mark to beat.",
    "Daily bars of the joined MCX series: the price jump between contracts is taken out of each result, but signals, "
    "stops and targets still read the joined series. A hole of more than max_gap_days closes the trade.",
    "Inside bar: a day that touches the entry and the stop counts as a loss, as daily bars don't show which came first.",
    "Every trade is 1R. One lot can risk more than 1% of your capital: see the table of one-lot risk.",
    "The tables outside 'Rules compared' are the trades of the Triple Supertrend with the 2R target.",
]


def entry() -> dict:
    return {"key": KEY, "page": "trend", "kind": "trades", "live_after": "none", "hourly": False,
            "live": lambda today=None, group=None: {"status": "skipped", "reason": "backtest only"},
            "backtest": lambda params, progress=None: backtest(params, progress),
            "status": lambda: {"settings": rcfg.strategy(KEY), "note": "backtest only — nothing runs live"},
            "limitations": LIMITS}
