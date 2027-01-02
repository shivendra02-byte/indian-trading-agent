"""The stock-specific daily sweep, 2016 - 2025 (asked 1 Jan 2027: "I want to improve it"; backtest only, nothing live reads this).

The live 1H sweep lost after costs on every older period. Published research finds the reversal elsewhere: in a move a
stock makes *alone*, without its sector and without news, held for days rather than hours. So, on daily bars:

  level    the lowest low (highest high) of the previous ``level_days`` days, at least ``level_min_age`` days old
  sweep    the day trades through it and closes back inside
  alone    the stock's sector did not break its own ``level_days``-day low (high) that day. Sector = the average of the
           other F&O stocks of the same NIFTY 500 industry, at least ``min_peers``
  no news  skipped when the stock opened ``max_gap_pct`` or more away from the previous close, or traded
           ``max_volume_mult``x its ``volume_days``-day average or more (there is no history of results dates or news)
  trade    the next day's open; stop ``stop_buffer_atr`` ATR beyond the sweep, ``min_stop_atr``-``max_stop_atr`` ATR from
           the entry; no target; out at the close of the ``hold_days``-th day

Buys are costed as shares, sells as stock futures, and each side is judged on its own against two comparisons with the
same exit: the same sweeps on days the sector broke down (up) too, and ordinary days of the same stocks.

Prices: ``day_long`` ("Download older daily prices"). Settings and pass bar: ``daily_sweep`` in config/research.yaml.
"""

from __future__ import annotations

import bisect
import copy
import zlib
from datetime import date
from statistics import median
from typing import Callable

from backend.backtest import turning_points as tp

INTERVAL = "day_long"
NO_TARGET_R = 1000.0
SIDES = {"long": "Buys", "short": "Sells"}
KINDS = {"alone": "the stock alone", "sector": "the sector broke too", "ordinary": "ordinary days"}
JUMP = 0.25                              # a larger day (split, demerger) never enters a sector average


def settings() -> dict:
    from backend.research.config import load
    return copy.deepcopy(load()["daily_sweep"])


def setup_of(kind: str, side: str) -> str:
    return f"ds_{kind}_{'buy' if side == 'long' else 'sell'}"


def industries() -> dict[str, str]:
    """symbol -> industry, from the stored NIFTY 500 list."""
    from backend.db import get_db
    from backend.marketdata.cash_universe import INDEX, ensure_tables
    ensure_tables()
    with get_db() as conn:
        return {r["symbol"]: r["industry"] for r in conn.execute(
            "SELECT symbol, industry FROM index_constituents WHERE index_name = ?", (INDEX,)) if r["industry"]}


def moves(bars: list[dict]) -> dict[str, tuple[float, float, float]]:
    """day -> (close, low, high) as a change from the previous close."""
    out = {}
    for a, b in zip(bars, bars[1:]):
        m = tuple(b[k] / a["close"] - 1 for k in ("close", "low", "high"))
        if max(abs(v) for v in m) < JUMP:
            out[b["ts"][:10]] = m
    return out


def add_moves(total: dict[str, list[float]], own: dict[str, tuple]) -> None:
    for day, m in own.items():
        row = total.setdefault(day, [0.0, 0.0, 0.0, 0])
        for i, v in enumerate((*m, 1)):
            row[i] += v


def sector_breaks(bars: list[dict], own: dict[str, tuple], total: dict[str, list[float]], x: dict) -> list[tuple | None]:
    """Per bar: did the rest of the sector trade below / above its previous ``level_days`` days? None = too few stocks."""
    n, level, lows, highs, out = x["level_days"], 1.0, [], [], []
    for b in bars:
        day = b["ts"][:10]
        t, m = total.get(day, (0.0, 0.0, 0.0, 0)), own.get(day)
        c, lo, hi = (t[i] - (m[i] if m else 0.0) for i in range(3))
        peers = t[3] - (1 if m else 0)
        if peers < x["min_peers"]:
            level, lows, highs = 1.0, [], []
            out.append(None)
            continue
        low, high = level * (1 + lo / peers), level * (1 + hi / peers)
        out.append((low < min(lows[-n:]), high > max(highs[-n:])) if len(lows) >= n else None)
        lows.append(low)
        highs.append(high)
        level *= 1 + c / peers
    return out


def find_sweeps(bars: list[dict], sector: list[tuple | None], x: dict, note: Callable[[str], None] = lambda k: None) -> list[dict]:
    """``t`` is the sweep day, known at its close; nothing after it is used."""
    from backend.signals.indicators import atr
    n, a, out = x["level_days"], atr(bars, 14), []
    for t in range(max(n, x["volume_days"]) + 1, len(bars)):
        b, prior = bars[t], bars[t - n:t]
        for s, side, edge in ((1, "long", "low"), (-1, "short", "high")):
            level = s * min(s * p[edge] for p in prior)
            first = next(i for i, p in enumerate(prior) if p[edge] == level) + t - n
            last = next(i for i in range(t - 1, first - 1, -1) if bars[i][edge] == level)
            if not (s * (level - b[edge]) > 0 and s * (b["close"] - level) > 0) or t - last < x["level_min_age"] or not a[t]:
                continue
            note(f"{side}: sweeps")
            volume = sum(p["volume"] or 0 for p in bars[t - x["volume_days"]:t]) / x["volume_days"]
            if abs(b["open"] / bars[t - 1]["close"] - 1) * 100 >= x["max_gap_pct"]:
                note(f"{side}: skipped, large gap")
                continue
            if not volume or b["volume"] >= x["max_volume_mult"] * volume:
                note(f"{side}: skipped, very heavy volume")
                continue
            if sector[t] is None:
                note(f"{side}: skipped, too few stocks in its sector")
                continue
            out.append({"kind": "sector" if sector[t][0 if s > 0 else 1] else "alone", "direction": side, "t": t, "first": t - n,
                        "atr": a[t], "stop": b[edge] - s * x["stop_buffer_atr"] * a[t], "vol_ratio": round(b["volume"] / volume, 2)})
    return out


def ordinary(bars: list[dict], symbol: str, first: int, x: dict) -> list[dict]:
    from backend.signals.indicators import atr
    a, step = atr(bars, 14), x["ordinary_every"]
    return [{"kind": "ordinary", "direction": side, "t": t, "first": t, "atr": a[t], "stop": None}
            for t in range(first + zlib.crc32(symbol.encode()) % step, len(bars), step) if a[t] for side in SIDES]


def make_trade(symbol: str, sig: dict, bars: list[dict], x: dict, costs: dict, usual: dict, splits: list[int]) -> tuple[dict | None, str]:
    side = sig["direction"]
    cfg = {"day": {"max_hold_bars": x["hold_days"]}, "max_entry_gap_days": x["max_entry_gap_days"], "control_stop_atr": usual.get(side),
           "min_stop_atr": x["min_stop_atr"], "max_stop_atr": x["max_stop_atr"], "target_r": NO_TARGET_R, "exit": {"mode": "fixed"}}
    cost, roll = (costs["cash"], 0.0) if side == "long" else (costs["futures"], costs["roll"])
    trade, why = tp.make_trade(symbol, {**sig, "version": sig["kind"]}, bars, "day", cost, roll, cfg, splits)
    if trade is None:
        return None, why
    setup, main = setup_of(sig["kind"], side), sig["kind"] == "alone"
    trade.update(setup=setup, book=f"{setup}:{symbol}", rr=None, target=None, vol_ratio=sig.get("vol_ratio"),
                 stop_type="usual stop (comparison)" if sig["stop"] is None else "beyond the sweep",
                 stop_atr=round(abs(trade["entry"] - trade["stop"]) / sig["atr"], 2), shadow_setup=not main, eligible=main, shortlisted=main)
    return trade, ""


def run(start: date, end: date, symbols: list[dict], nifty: list[dict], progress: Callable[[str], None] = lambda m: None,
        daily_only: bool = False, funnel=None) -> list[dict]:
    """Runner for backtest segment ``daily_sweep``. One stock's prices are in memory at a time."""
    from backend.backtest.sweep_older import check_dates
    from backend.marketdata.candles import get_candles
    from backend.marketdata.instruments import spot_instrument
    from backend.research.config import cost_bps
    from backend.signals.cash_swing import avg_turnover
    from backend.signals.regime import label_series, regime_at
    x = settings()
    check_dates(start, end, x)
    inst = spot_instrument("NIFTY")
    nifty = get_candles(inst["instrument_token"], INTERVAL) if inst else []
    if len(nifty) < 300 or nifty[0]["ts"][:10] >= x["start"]:
        raise RuntimeError("older daily prices are missing: press 'Download older daily prices' first")
    sector_of = industries()
    if not sector_of:
        raise RuntimeError("the NIFTY 500 list with each stock's industry is missing: refresh the instruments first")
    note = (lambda k: funnel.add(k)) if funnel is not None else (lambda k: None)
    ndates, labels = [b["ts"][:10] for b in nifty], label_series(nifty)
    costs = {"cash": cost_bps("cash"), "futures": cost_bps("stock_futures"), "roll": cost_bps("roll")}
    tested = [s for s in symbols if sector_of.get(s["symbol"])]
    for _ in range(len(symbols) - len(tested)):
        note("stocks without a known industry")

    def load(s: dict) -> list[dict]:
        return [b for b in get_candles(s["spot_token"], INTERVAL) if b["ts"][:10] <= x["history_to"] and min(b["open"], b["low"], b["close"]) > 0]
    total: dict[str, dict] = {}
    for i, s in enumerate(tested, 1):
        add_moves(total.setdefault(sector_of[s["symbol"]], {}), moves(load(s)))
        if i % 20 == 0:
            progress(f"daily sweep: sector averages {i}/{len(tested)}")
    trades: list[dict] = []

    def trade_all(s: dict, bars: list[dict], signals: list[dict], usual: dict) -> None:
        days, splits, busy = [b["ts"][:10] for b in bars], tp.split_bars(bars), {}
        for sig in signals:
            t, name = sig["t"], setup_of(sig["kind"], sig["direction"])
            if not x["start"] <= days[t] <= x["end"]:
                continue
            if avg_turnover(bars[max(0, t - 19):t + 1]) < x["min_turnover_cr"] * 1e7:
                note(f"{name}: dropped, turnover")
                continue
            if busy.get(name, "") > bars[t]["ts"]:
                note(f"{name}: skipped, already in a trade")
                continue
            trade, why = make_trade(s["symbol"], sig, bars, x, costs, usual, splits)
            if trade is None:
                note(f"{name}: dropped, {why}")
                continue
            busy[name] = trade["exit_ts"] or tp.NO_TIME_STOP
            i = bisect.bisect_left(ndates, days[t])
            trade["regime"] = regime_at(labels, i - 1) if i else None
            trades.append(trade)
    for i, s in enumerate(tested, 1):
        bars = load(s)
        if len(bars) > x["volume_days"] + 20:
            trade_all(s, bars, find_sweeps(bars, sector_breaks(bars, moves(bars), total[sector_of[s["symbol"]]], x), x, note), {})
        else:
            note("stocks without enough older history")
        if i % 10 == 0:
            progress(f"daily sweep: {i}/{len(tested)} stocks")
    usual = {side: median(rows) for side in SIDES if (rows := [t["stop_atr"] for t in trades if t["setup"] == setup_of("alone", side)])}
    for i, s in enumerate(tested, 1):
        bars = load(s)
        first = bisect.bisect_left([b["ts"][:10] for b in bars], x["start"])
        trade_all(s, bars, [g for g in ordinary(bars, s["symbol"], max(first, 20), x) if g["direction"] in usual], usual)
        if i % 20 == 0:
            progress(f"daily sweep: ordinary days {i}/{len(tested)}")
    trades.sort(key=lambda t: (t["signal_ts"], t["setup"], t["symbol"]))
    return trades


def summary(trades: list[dict], x: dict | None = None) -> dict:
    """``{groups, checks, verdicts, notes}`` like the other fixed tests, buys and sells judged apart (R after costs)."""
    x = x or settings()
    bar, split = x["pass_bar"], x["split"]
    years = (date.fromisoformat(x["end"]) - date.fromisoformat(x["start"])).days / 365.25
    groups, checks, verdicts = {}, [], {}

    def pair(g: dict) -> str:
        return " / ".join(f"{g[h]['avg_r']:+.3f}R" if g[h]["trades"] else "no trades" for h in ("before", "from"))
    for side, name in SIDES.items():
        got = {}
        for kind, label in KINDS.items():
            mine = [t for t in trades if t["setup"] == setup_of(kind, side)]
            one = lambda rows: tp._block(rows, 7, bar["luck_z"])      # noqa: E731 - a month of signals counts as one bet
            got[kind] = {"all": one(mine), "before": one([t for t in mine if t["signal_ts"][:10] < split]),
                         "from": one([t for t in mine if t["signal_ts"][:10] >= split])}
            groups.update({f"{name}, {label} · {when}": got[kind][h] for h, when in (
                ("all", "whole period"), ("before", f"before {split}"), ("from", f"from {split}"))})
        g = got["alone"]
        avg, margin = g["all"].get("avg_r"), g["all"].get("margin_r")
        mine = [{"check": f"{name}: at least {bar['min_trades']} trades in each period",
                 "result": f"{g['before']['trades']} / {g['from']['trades']} ({g['all']['trades'] / years:.0f} a year)",
                 "ok": min(g["before"]["trades"], g["from"]["trades"]) >= bar["min_trades"]},
                {"check": f"{name}: profit after costs before and from {split}", "result": pair(g),
                 "ok": all((g[h].get("avg_r") or 0) > 0 for h in ("before", "from"))},
                {"check": f"{name}: average bigger than luck", "result": f"{avg:+.3f}R against ±{margin:.3f}R" if margin is not None else "too few trades",
                 "ok": margin is not None and avg > margin}]
        for kind, label in (("sector", "sweeps where the sector broke too"), ("ordinary", "ordinary days")):
            c = got[kind]
            mine.append({"check": f"{name}: better a trade than {label} in both periods", "result": f"{pair(g)} (they made {pair(c)})",
                         "ok": all(g[h]["trades"] and c[h]["trades"] and g[h]["avg_r"] > c[h]["avg_r"] for h in ("before", "from"))})
        checks += mine
        verdicts[f"{name}, {KINDS['alone']}"] = all(c["ok"] for c in mine)
    return {"groups": groups, "checks": checks, "verdicts": verdicts,
            "notes": ["Only today's F&O stocks are tested, which flatters buys: compare them with ordinary days, which have the same advantage.",
                      "Sweeps come in clusters. With a limit on open trades you could not take them all.",
                      "A pass means paper trading next, not a live change. If nothing passes, this idea is dropped."]}
