"""Two classic published trend rules on 1H bars of the MCX minis (asked 15 Dec 2026; research, shadow).
Rules only: no AI, no regime filter, no scoring, no Telegram.

``ma_cross_1h`` — Donchian's 5/20-day moving-average rule: long while the simple average of the last
  ``fast_days`` of closes is above that of the last ``slow_days``, short while below; a change fills at
  the next bar's open, closing one side and opening the other. No stop and no target.
``donchian_1h`` — Donchian channel / Turtle System 1 without its skip filter: a close beyond the high
  (low) of the previous ``entry_days`` completed sessions enters at the next open; fixed stop
  ``stop_atr`` × N from the entry, checked inside every bar; a close beyond the opposite extreme of the
  previous ``exit_days`` sessions exits at the next open. No target, no trail, no pyramiding.

N = Wilder ATR(``atr_period``) of daily sessions, known before the signal's session. 1R = ``stop_atr``
× N for both (for the crossover that is a size unit only: it has no stop, so a loss can exceed 1R).

The same code runs on two bar sizes (``timeframe``):
* ``1h``  — the stored, completed 1H bars (15 a day on MCX); the journal uses this.
* ``day`` — daily bars, the same look-backs in days; the only version with years of history.
Channels and averages are in days on both, so 20 days is 300 hourly bars, never 20.
"""

from __future__ import annotations

from datetime import date
from itertools import pairwise
from typing import Callable

from backend.research import config as rcfg
from backend.research.data import daily_bars, group_of, segments
from backend.research.rolls import Rolls
from backend.research.trend import _close_trade, _ctx, _excursion, _mark_open, _open_trade, sizing_table
from backend.signals.indicators import atr as wilder_atr

KEYS = ("ma_cross_1h", "donchian_1h")
BARS_PER_DAY = {"1h": 15, "day": 1}       # MCX 09:00–23:30/23:55 → 15 hourly bars, the last one short
GRID_KEYS = {"ma_cross_1h": ("fast_days", "slow_days"),
             "donchian_1h": ("entry_days", "exit_days", "stop_atr")}


# --- bars -----------------------------------------------------------------------------------------

def hourly_series(symbol: str, limit: int = 6000) -> list[dict]:
    """1H bars across contract rolls, back-adjusted to the active contract (``stitch``). Where the
    stitched series starts later than the recorded research series, the recorded bars go in front as
    they are, so a missing overlap can never shorten the history the journal is built from."""
    from backend.marketdata.instruments import active_future
    from backend.marketdata.stitch import stitched_hourly
    from backend.research.intraday import hourly_bars
    recorded = hourly_bars(symbol, limit=limit)
    fut = active_future(symbol, segment="MCX-FUT")
    stitched = stitched_hourly(symbol, fut, limit=limit, max_contracts=24) if fut else []
    if not stitched:
        return recorded
    return [b for b in recorded if b["ts"] < stitched[0]["ts"]] + stitched


def bars_for(symbol: str, timeframe: str) -> list[dict]:
    return daily_bars(symbol) if timeframe == "day" else hourly_series(symbol)


def sessions(bars: list[dict]) -> tuple[list[dict], list[int]]:
    """(one high/low/close bar per date, the session number of each bar)."""
    out: list[dict] = []
    idx = []
    for b in bars:
        d = b["ts"][:10]
        if not out or out[-1]["ts"] != d:
            out.append({"ts": d, "open": b["open"], "high": b["high"], "low": b["low"], "close": b["close"]})
        else:
            s = out[-1]
            s.update(high=max(s["high"], b["high"]), low=min(s["low"], b["low"]), close=b["close"])
        idx.append(len(out) - 1)
    return out, idx


def sma(values: list[float], n: int) -> list[float | None]:
    return [sum(values[i - n + 1:i + 1]) / n if i >= n - 1 else None for i in range(len(values))]


# --- rules ----------------------------------------------------------------------------------------
# A rule is fn(i, side) → (exit?, new side or 0, detail), decided on bar i's close; ``side`` is the
# position held (1 / -1 / 0). It may only look at bars[: i + 1].

Rule = Callable[[int, int], tuple[bool, int, dict]]


def ma_rule(bars: list[dict], p: dict, per_day: int) -> Rule:
    closes = [b["close"] for b in bars]
    fast, slow = sma(closes, int(p["fast_days"]) * per_day), sma(closes, int(p["slow_days"]) * per_day)

    def fn(i: int, side: int) -> tuple[bool, int, dict]:
        if fast[i] is None or slow[i] is None or fast[i] == slow[i]:
            return False, 0, {}
        want = 1 if fast[i] > slow[i] else -1
        if want == side:
            return False, 0, {}
        return side != 0, want, {"fast": round(fast[i], 2), "slow": round(slow[i], 2)}
    return fn


def channel(days: list[dict], d: int, n: int) -> tuple[float, float] | None:
    """(high, low) of the ``n`` sessions before session ``d``."""
    if d < n:
        return None
    win = days[d - n:d]
    return max(x["high"] for x in win), min(x["low"] for x in win)


def donchian_rule(bars: list[dict], p: dict, days: list[dict], idx: list[int]) -> Rule:
    n_in, n_out = int(p["entry_days"]), int(p["exit_days"])

    def fn(i: int, side: int) -> tuple[bool, int, dict]:
        c = bars[i]["close"]
        entry, out = channel(days, idx[i], n_in), channel(days, idx[i], n_out)
        if entry is None or out is None:
            return False, 0, {}
        leave = (side > 0 and c < out[1]) or (side < 0 and c > out[0])
        if side and not leave:
            return False, 0, {}
        want = 1 if c > entry[0] else -1 if c < entry[1] else 0
        return leave, want, {"channel_high": round(entry[0], 2), "channel_low": round(entry[1], 2)} if want else {}
    return fn


# --- engine ---------------------------------------------------------------------------------------

def simulate(key: str, bars: list[dict], p: dict, symbol: str, ctx: dict, timeframe: str,
             start: str | None = None, end: str | None = None) -> list[dict]:
    """``_simulate`` on each unbroken stretch of history: a position is closed at the last close before a
    hole in the data (``data_gap``), and the averages, channels and ATR start afresh after it."""
    parts = segments(bars, int(p.get("max_gap_days") or 0))
    trades = []
    for n, part in enumerate(parts):
        trades += _simulate(key, part, p, symbol, ctx, timeframe, start, end, final=n == len(parts) - 1)
    return trades


def _simulate(key: str, bars: list[dict], p: dict, symbol: str, ctx: dict, timeframe: str,
              start: str | None = None, end: str | None = None, final: bool = True) -> list[dict]:
    """Bar by bar. Orders decided on a close fill at the next bar's open. The position is followed from
    the first usable bar; only trades entered within ``start``–``end`` are returned, so a crossover
    already running at ``start`` is not reported as a new trade."""
    days, idx = sessions(bars)
    atrs = wilder_atr(days, int(p["atr_period"]))
    rule = ma_rule(bars, p, BARS_PER_DAY[timeframe]) if key == "ma_cross_1h" else donchian_rule(bars, p, days, idx)
    has_stop = key == "donchian_1h"
    k = float(p["stop_atr"])
    allowed = {1: p.get("long_enabled", True), -1: p.get("short_enabled", True)}
    trades: list[dict] = []
    pos: dict | None = None
    order: tuple[bool, int, dict] | None = None        # decided on the previous close

    def close(price: float, ts: str, reason: str) -> None:
        nonlocal pos
        t = _close_trade(pos, price, ts, reason, ctx)
        t["exit_ts"] = ts
        trades.append(_finish(t, has_stop))
        pos = None

    for i, bar in enumerate(bars):
        if order:
            leave, want, detail = order
            if pos is not None and leave:
                close(bar["open"], bar["ts"], "channel_exit" if has_stop else "signal_change")
            if pos is None and want and not (end and bar["ts"][:10] > end):
                direction = "long" if want > 0 else "short"
                pos = _open_trade(symbol, direction, bar["ts"], bar["open"], k * detail["atr"], ctx,
                                  {**detail, "contract": ctx.get("contract")})
                pos.update(key=f"{symbol}|{direction}|{bar['ts']}", entry_ts=bar["ts"], timeframe=timeframe, target=None)
            order = None
        if pos is not None and has_stop:
            s, stop = (1 if pos["direction"] == "long" else -1), pos["stop"]
            if (bar["open"] - stop) * s <= 0:
                close(bar["open"], bar["ts"], "stop")           # gapped through the stop
            elif ((bar["low"] if s > 0 else bar["high"]) - stop) * s <= 0:
                close(stop, bar["ts"], "stop")
        if pos is not None:
            _excursion(pos, bar["close"])
        side = 0 if pos is None else 1 if pos["direction"] == "long" else -1
        leave, want, detail = rule(i, side)
        a = atrs[idx[i] - 1] if idx[i] > 0 else None
        if want and (not allowed[want] or not a):
            want = 0
        if leave or want:
            order = (leave, want, {**detail, "atr": round(a, 4) if a else None, "signal_ts": bar["ts"]})
    if pos is not None and not final:
        close(bars[-1]["close"], bars[-1]["ts"], "data_gap")
    if pos is not None:
        t = _mark_open(pos, bars[-1]["close"], bars[-1]["ts"], pos["stop"], ctx)
        t["extra"]["last_ts"] = bars[-1]["ts"]
        trades.append(_finish(t, has_stop))
    return [t for t in trades if (not start or t["entry_date"] >= start) and (not end or t["entry_date"] <= end)]


def _finish(t: dict, has_stop: bool) -> dict:
    if not has_stop:                      # 1R is a size unit for the crossover: show no stop level
        t["stop"] = None
        t["extra"].pop("stop_now", None)
        t["extra"]["note"] = "no stop by rule; 1R = the ATR size unit"
    return t


def state(key: str, bars: list[dict], p: dict, timeframe: str) -> dict:
    """The numbers on the last bar, for the page."""
    parts = segments(bars, int(p.get("max_gap_days") or 0))
    bars = parts[-1] if parts else []
    need = int(p["slow_days"] if key == "ma_cross_1h" else p["entry_days"]) + 1
    days, idx = sessions(bars)
    if len(days) <= need:
        return {"signal": None, "sessions": len(days), "note": f"needs {need + 1}+ sessions of {timeframe} bars"}
    out: dict = {"bar": bars[-1]["ts"], "close": round(bars[-1]["close"], 2), "sessions": len(days)}
    if key == "ma_cross_1h":
        closes, per = [b["close"] for b in bars], BARS_PER_DAY[timeframe]
        f, s = sma(closes, int(p["fast_days"]) * per)[-1], sma(closes, int(p["slow_days"]) * per)[-1]
        if s is None:
            return {**out, "signal": None, "note": "averages not ready"}
        return {**out, "signal": "long" if f > s else "short" if f < s else "flat",
                "fast": round(f, 2), "slow": round(s, 2)}
    ent, ext = channel(days, idx[-1], int(p["entry_days"])), channel(days, idx[-1], int(p["exit_days"]))
    c = bars[-1]["close"]
    return {**out, "signal": "long" if c > ent[0] else "short" if c < ent[1] else "flat",
            "entry_high": round(ent[0], 2), "entry_low": round(ent[1], 2),
            "exit_high": round(ext[0], 2), "exit_low": round(ext[1], 2)}


# --- strategy entry points ------------------------------------------------------------------------

def run(key: str, p: dict, timeframe: str, start: str | None = None, end: str | None = None,
        cost_mult: float = 1.0, symbols: list[str] | None = None, cache: dict | None = None) -> list[dict]:
    trades = []
    for sym in symbols if symbols is not None else p["instruments"]:
        if cache is not None and (sym, timeframe) in cache:
            bars = cache[(sym, timeframe)]
        else:
            bars = bars_for(sym, timeframe)
            if cache is not None:
                cache[(sym, timeframe)] = bars
        if not bars:
            continue
        ctx = _ctx(sym)
        ctx.update(cost_bps=ctx["cost_bps"] * cost_mult, roll_bps=ctx["roll_bps"] * cost_mult)
        if timeframe == "day":           # the 1H series is already adjusted for contract changes
            ctx["rolls"] = Rolls(sym)
        trades += simulate(key, bars, p, sym, ctx, timeframe, start, end)
    return trades


def live(key: str, today: date | None = None, group: str | None = None) -> dict:
    """After each completed MCX hour: replay the 1H rules and write this book's journal rows."""
    from backend.research import journal
    from backend.research.intraday import record_mcx_hourly
    p = rcfg.strategy(key)
    symbols = [s for s in p["instruments"] if group is None or group_of(s) == group]
    if not symbols:
        return {"status": "ok", "trades": 0, "open": 0, "new": 0, "symbols": 0}
    record_mcx_hourly()
    since = str(p.get("journal_from") or rcfg.live_start())
    cache: dict = {}
    trades = run(key, p, "1h", symbols=symbols, cache=cache)
    synced = journal.sync(key, trades, since, symbols=[s for s in symbols if cache[(s, "1h")]])
    out = {"status": "ok", **synced, "symbols": len(symbols),
           "states": {s: state(key, cache[(s, "1h")], p, "1h") for s in symbols}}
    if (p.get("alerts") or {}).get("enabled"):       # live since 30 Dec 2026: signals, fills and exits (its stop never moves)
        from backend.research import alerts
        try:
            old = {t["symbol"]: t["direction"] for t in trades if t["status"] == "open" and t["entry_date"] < since}
            out["alerts"] = alerts.notify(key, p, today=today, carried=old,
                                          bars_for=lambda s: cache.get((s, "1h")) or [])
        except Exception as exc:                     # an alert problem never stops the run
            out["alerts"] = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:200]}
    return out


def status(key: str) -> dict:
    p = rcfg.strategy(key)
    out = {"settings": p, "states": {s: state(key, bars_for(s, "1h"), p, "1h") for s in p["instruments"]}}
    if (p.get("alerts") or {}).get("enabled"):
        from backend.research import alerts
        out["alerts"] = alerts.recent(key)
    return out


def backtest(key: str, params: dict, progress: Callable[[str], None] | None = None) -> dict:
    """Trades = the daily-bar version (years of history). The comparison table always adds the same
    rules with doubled costs and on the stored 1H bars; ``grid`` adds neighbouring look-backs."""
    from itertools import product
    from backend.research.stats import stats
    base = {**rcfg.strategy(key), **(params.get("overrides") or {})}
    main_tf = str(base.get("backtest_timeframe", "day"))
    start, end = params.get("start_date"), params.get("end_date")
    cache: dict = {}
    trades = run(key, base, main_tf, start, end, cache=cache)
    rows = []
    for tf in ("day", "1h"):
        for mult in (1, 2):
            if progress:
                progress(f"{tf} bars, costs ×{mult}")
            rows.append({"params": {"bars": tf, "costs": f"×{mult}"},
                         **stats(run(key, base, tf, start, end, mult, cache=cache))})
    grid = {k: v for k, v in (params.get("grid") or {}).items() if k in GRID_KEYS[key] and v}
    for combo in product(*grid.values()) if grid else []:
        change = dict(zip(grid.keys(), combo))
        p = {**base, **change}
        fast, slow = ("fast_days", "slow_days") if key == "ma_cross_1h" else ("exit_days", "entry_days")
        if int(p[fast]) < 1 or int(p[fast]) >= int(p[slow]) or float(p["stop_atr"]) <= 0:
            continue
        if progress:
            progress(f"grid {change}")
        rows.append({"params": {"bars": main_tf, **change}, **stats(run(key, p, main_tf, start, end, cache=cache))})
    coverage = {f"{s} {tf}": {"bars": len(b), "from": b[0]["ts"][:10] if b else None,
                              "to": b[-1]["ts"][:10] if b else None,
                              "gaps": [f"{x[-1]['ts'][:10]} → {y[0]['ts'][:10]}" for x, y in pairwise(
                                  segments(b, int(base.get("max_gap_days") or 0)))]}
                for (s, tf), b in cache.items()}
    return {"trades": trades, "grid": rows, "settings": base,
            "extra": {"sizing": sizing_table(trades), "coverage": coverage, "timeframe": main_tf}}


LIMITS = [
    "The main table is the DAILY-bar version of the rule: Kite gives years of continuous MCX history only on "
    "daily bars. The '1h' rows use the stored hourly bars (a few months), so treat them as a check, not evidence.",
    "Holes in the price history longer than max_gap_days (a contract that wasn't traded) are never traded "
    "across: the position closes at the last price before the hole (data_gap) and the rule warms up again.",
    "Daily history is the front contract joined at each expiry. The price jump between contracts is taken out of "
    "each result (28 Dec 2026; an estimate before Dec 2026, none for crude and zinc), but signals still read the "
    "joined prices. The 1H series is adjusted.",
    "Crossover: no stop, so losses can be larger than 1R; 1R is only the size unit (2 × the 20-day ATR).",
    "One lot may risk more than 1% of ₹10 lakh: R is the fair comparison, ₹ is shown for at least 1 lot.",
    "Costs are the research cost model plus one roll a month; fills at the next open, stops at the stop or the gap open.",
]


def entry(key: str) -> dict:
    return {"key": key, "page": "trend", "kind": "trades", "live_after": "mcx", "hourly": True,
            "live": lambda today=None, group=None: live(key, today, group),
            "backtest": lambda params, progress=None: backtest(key, params, progress),
            "status": lambda: status(key), "limitations": LIMITS}
