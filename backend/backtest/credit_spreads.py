"""Bull put and bear call credit spreads on real closing option prices, stocks and indices, Jun 2024 - Dec 2026 (asked
2 and 3 Jan 2027: "another strategy with similar win rate but in options index and stock both"; backtest only).

  stocks   the 40 with the most option turnover. Close above the 200-day average and RSI(2) < 10 -> bull put;
           below the average and RSI(2) > 90 -> bear call
  indices  NIFTY, BANKNIFTY: bull put whenever the close is above the 200-day average, bear call whenever it is below
  spread   monthly expiry about 20 trading days away; sell ~0.25 delta, buy ~0.08 delta
  exit     at a day's close: half the credit earned, or 15 trading days, or 5 trading days left to expiry

The signal is a day's close; the strikes are chosen and sold at the **next** day's closing prices, and both legs must have
traded that day. Later values use the close of a leg that traded, else the exchange's settlement price. 1R = the most the
spread can lose (width - credit), so R never falls below -1 before costs.

Prices: ``backend/options/spread_files.py`` ("Download option prices") and ``day_long``. Settings and pass bar:
``credit_spreads`` in config/research.yaml.
"""

from __future__ import annotations

import bisect
import copy
import zlib
from collections import defaultdict
from datetime import date
from functools import lru_cache
from typing import Callable

from backend.backtest import turning_points as tp
from backend.backtest.dip_buying import days_and_trend, largest_drop

INTERVAL = "day_long"
SIDES = {"long": ("bull_put", "PE", "bull put"), "short": ("bear_call", "CE", "bear call")}
BOOKS = {("stock", "long"): "Stocks, bull put", ("stock", "short"): "Stocks, bear call",
         ("index", "long"): "Index, bull put", ("index", "short"): "Index, bear call"}
RATIO_JUMP = 0.08      # option file price against the split-adjusted share price: more = split, bonus or demerger


def settings() -> dict:
    from backend.research.config import load
    return copy.deepcopy(load()["credit_spreads"])


def setup_of(kind: str, side: str) -> str:
    return f"cs_{kind}_{SIDES[side][0]}"


@lru_cache(maxsize=20000)
def days_left(day: str, expiry: str) -> int:
    from backend.options.jobs import trading_days
    return len(trading_days(date.fromisoformat(day), date.fromisoformat(expiry))) - 1


def mark(row: list) -> float | None:
    """[expiry, strike, type, close, settle, volume]: the close if it traded that day, else the settlement price."""
    p = row[3] if row[5] > 0 else row[4]
    return p if p and p > 0 else None


def build(ch: dict, day: str, symbol: str, side: str, x: dict) -> tuple[dict | None, str]:
    """The spread sold at ``day``'s closing prices."""
    from backend.options.bhavcopy import enrich
    expiries = [(abs(days_left(day, e) - x["days_to_expiry"]), e) for e in {r[0] for r in ch["rows"]}
                if days_left(day, e) >= x["min_days_to_expiry"]]
    if not expiries:
        return None, "no monthly expiry far enough away"
    expiry, kind = min(expiries)[1], SIDES[side][1]
    rows = [{"symbol": symbol, "expiry": expiry, "strike": r[1], "opt_type": r[2], "close": mark(r), "settle": None,
             "volume": r[5], "underlying": ch["price"]} for r in ch["rows"] if r[0] == expiry]
    enrich(rows, date.fromisoformat(day), x["risk_free_rate"])
    legs = [r for r in rows if r["opt_type"] == kind and r["volume"] > 0 and r.get("delta") is not None]

    def pick(band: list[float], among: list[dict]) -> dict | None:
        ok = [r for r in among if band[0] <= abs(r["delta"]) <= band[2]]
        return min(ok, key=lambda r: abs(abs(r["delta"]) - band[1])) if ok else None
    short = pick(x["short_delta"], legs)
    if not short:
        return None, "no traded strike to sell"
    long = pick(x["long_delta"], [r for r in legs if (r["strike"] < short["strike"]) == (kind == "PE") and r["strike"] != short["strike"]])
    if not long:
        return None, "no traded strike to buy"
    credit, width = short["close"] - long["close"], abs(short["strike"] - long["strike"])
    if not 0 < credit < width or not ch["lot"]:
        return None, "prices don't fit together"
    return {"expiry": expiry, "type": kind, "credit": credit, "width": width, "lot": ch["lot"],
            "legs": [{"side": "short", "strike": short["strike"], "type": kind, "price": short["close"], "delta": round(short["delta"], 3)},
                     {"side": "long", "strike": long["strike"], "type": kind, "price": long["close"], "delta": round(long["delta"], 3)}]}, ""


def value(ch: dict, sp: dict) -> tuple[float | None, tuple, str]:
    """(what closing costs, the two leg prices, how priced). Outside the stored strikes only the intrinsic value is known."""
    from backend.options.spread_files import BAND
    at = {r[1]: mark(r) for r in ch["rows"] if r[0] == sp["expiry"] and r[2] == sp["type"]}
    how, prices = "market", []
    for leg in sp["legs"]:
        p = at.get(leg["strike"])
        if p is None:
            if abs(leg["strike"] / ch["price"] - 1) < BAND and leg["strike"] not in at:
                return None, (), "not listed"
            p = max(0.0, (leg["strike"] - ch["price"]) * (1 if sp["type"] == "PE" else -1))
            how = "intrinsic"
        prices.append(p)
    return min(sp["width"], max(0.0, prices[0] - prices[1])), tuple(prices), how


def costs(sp: dict, symbol: str, day: str, exit_prices: tuple, price: float, index: bool, x: dict, model: dict) -> float:
    """Points per unit: the option research cost model (brokerage, STT, charges) for one lot, with its own slippage."""
    from backend.options.spread_research import cost_points
    s = x["slippage"]
    trade = {"symbol": symbol, "signal_date": day, "lot_size": sp["lot"], "lots": 1, "legs": sp["legs"]}
    base = cost_points(trade, {(leg["strike"], leg["type"]): p for leg, p in zip(sp["legs"], exit_prices)},
                       {**model, "slippage_points_per_leg": {symbol: 0.0}})
    least = model["slippage_points_per_leg"].get(symbol, 1.0) if index else s["stock_min_pct_of_price"] / 100 * price
    pct = s["index_pct" if index else "stock_pct"] / 100
    return base + sum(max(pct * p, least) for p in [leg["price"] for leg in sp["legs"]] + list(exit_prices))


def trade_of(symbol: str, kind: str, side: str, signal_day: str, days: list[str], get: Callable[[str, str], dict | None],
             closes: dict[str, float], x: dict, model: dict, extreme: float = 0.0) -> tuple[dict | None, str]:
    """One spread from the signal to its exit. ``days``: the stored option files, in order."""
    i = bisect.bisect_right(days, signal_day)
    if i >= len(days) or (date.fromisoformat(days[i]) - date.fromisoformat(signal_day)).days > 7:
        return None, "no option file for the next day"
    first = days[i]
    ch = get(first, symbol)
    if not ch:
        return None, "no options that day"
    sp, why = build(ch, first, symbol, side, x)
    if not sp:
        return None, why
    index, risk = symbol in x["indices"], sp["width"] - sp["credit"]
    ratio = lambda d, c: c["price"] / closes[d] if closes.get(d) else None      # noqa: E731
    r0, done, worst, best = ratio(first, ch), None, 0.0, 0.0
    for j in range(i + 1, len(days)):
        d = days[j]
        if d >= sp["expiry"]:
            return None, "no price before expiry"
        c = get(d, symbol)
        if not c:
            continue
        r1 = ratio(d, c)
        if r0 and r1 and abs(r1 / r0 - 1) > RATIO_JUMP:
            return None, "split, bonus or demerger"
        cost, prices, how = value(c, sp)
        if cost is None:
            continue
        made = (sp["credit"] - cost) / risk
        best, worst = max(best, made), min(worst, made)
        reason = "take_profit" if sp["credit"] - cost >= x["take_profit"] * sp["credit"] else \
            "before_expiry" if days_left(d, sp["expiry"]) <= x["exit_days_left"] else "time_stop" if days_left(first, d) >= x["hold_days"] else None
        if reason:
            fee = costs(sp, symbol, first, prices, ch["price"], index, x, model)
            done = (d, reason, made, fee / risk, how)
            break
    setup, main = setup_of(kind, side), kind in ("account", "index")
    gross, fee = (round(done[2], 4), round(done[3], 4)) if done else (None, None)
    lot_loss = round(risk * sp["lot"])
    return {"symbol": symbol, "signal_ts": f"{signal_day}T00:00:00", "entry_ts": f"{first}T15:30:00", "setup": setup, "direction": side,
            "score": None, "decision": "passed", "soft_checks": None, "vol_ratio": None, "entry": round(ch["price"], 2), "stop": None,
            "target": None, "rr": None, "status": "closed" if done else "open", "exit_reason": done and done[1],
            "exit_ts": done and f"{done[0]}T15:30:00", "mfe_r": round(best, 3), "mae_r": round(-worst, 3), "pnl_r_gross": gross,
            "cost_r": fee, "pnl_r": round(gross - fee, 4) if done else None, "fixed_pnl_r": None, "trail_pnl_r": None, "data": "daily_only",
            "untested": None, "book": f"{setup}:{symbol}", "stop_type": "most the spread can lose", "extreme": extreme,
            "expiry": sp["expiry"], "strikes": [leg["strike"] for leg in sp["legs"]], "deltas": [leg["delta"] for leg in sp["legs"]],
            "credit": round(sp["credit"], 2), "width": sp["width"], "lot": sp["lot"], "lot_loss": lot_loss, "lot_fits": lot_loss <= x["max_lot_loss"],
            "priced_by": done and done[4], "shadow_setup": not main, "eligible": main, "shortlisted": main}, ""


def most_traded(rows: list[tuple[str, str, float]], x: dict, leave_out: set[str]) -> dict[str, set[str]]:
    """{day: the stocks with the most option turnover over the last ``turnover_days`` files, that day included}."""
    by_day: dict[str, dict[str, float]] = defaultdict(dict)
    for day, symbol, amount in rows:
        if symbol not in leave_out:
            by_day[day][symbol] = amount or 0.0
    days, out, total = sorted(by_day), {}, defaultdict(float)
    for i, day in enumerate(days):
        for s, v in by_day[day].items():
            total[s] += v
        if i >= x["turnover_days"]:
            for s, v in by_day[days[i - x["turnover_days"]]].items():
                total[s] -= v
        out[day] = set(sorted(by_day[day], key=lambda s: (-total[s], s))[:x["top_stocks"]])
    return out


def account(trades: list[dict], max_open: int) -> list[dict]:
    """At most ``max_open`` at once, same-day signals by extreme RSI. Entries and exits are both at the close, so a slot
    is free again the same day."""
    taken, busy = [], []
    for t in sorted(trades, key=lambda t: (t["entry_ts"], t["extreme"], t["symbol"])):
        busy = [e for e in busy if e > t["entry_ts"]]
        if len(busy) < max_open:
            busy.append(t["exit_ts"] or tp.NO_TIME_STOP)
            setup = setup_of("account", t["direction"])
            taken.append({**t, "setup": setup, "book": f"{setup}:{t['symbol']}", "shadow_setup": False, "eligible": True, "shortlisted": True})
    return taken


def run(start: date, end: date, symbols: list[dict], nifty: list[dict], progress: Callable[[str], None] = lambda m: None,
        daily_only: bool = False, funnel=None) -> list[dict]:
    """Runner for backtest segment ``credit_spreads``."""
    from backend.backtest.sweep_older import check_dates
    from backend.decision.config import get_config
    from backend.marketdata.candles import get_candles
    from backend.marketdata.instruments import spot_instrument
    from backend.options import spread_files
    from backend.options.jobs import trading_days
    from backend.options.spreads import settings as spread_settings
    from backend.signals.regime import label_series, regime_at
    x = settings()
    check_dates(start, end, x)
    get_config()
    model = spread_settings()["research"]["costs"]
    days = [d for d in spread_files.stored_days() if d <= x["end"]]
    want = [d.isoformat() for d in trading_days(start, end)]
    have = len(set(want) & set(days)) / len(want)
    if have < x["min_coverage"]:
        raise RuntimeError(f"option prices are stored for only {have:.0%} of the days: press 'Download option prices' first")

    def bars_of(token: int | None) -> list[dict]:
        bars = get_candles(token, INTERVAL) if token else []
        return [b for b in bars if min(b["open"], b["low"], b["close"]) > 0]
    index_bars = {}
    for name in x["indices"]:
        inst = spot_instrument(name)
        bars = bars_of(inst["instrument_token"] if inst else None)
        if not bars or bars[0]["ts"][:10] >= x["history_by"] or bars[-1]["ts"][:10] < x["history_until"]:
            raise RuntimeError(f"{name}: daily prices are missing or end too early: press 'Download older daily prices' first")
        index_bars[name] = bars
    note = (lambda k: funnel.add(k)) if funnel is not None else (lambda k: None)
    ndates, labels = [b["ts"][:10] for b in index_bars["NIFTY"]], label_series(index_bars["NIFTY"])
    top = most_traded(spread_files.turnover(), x, set(x["indices"]) | {"FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50"})
    ever = set().union(*(top[d] for d in top if x["start"] <= d <= x["end"])) if top else set()
    get = lru_cache(maxsize=400)(spread_files.chain)

    def one(symbol: str, kind: str, side: str, day: str, closes: dict, extreme: float, name: str) -> dict | None:
        trade, why = trade_of(symbol, kind, side, day, days, get, closes, x, model, extreme)
        if trade is None:
            note(f"{name}: dropped, {why}")
            return None
        i = bisect.bisect_left(ndates, day)
        trade["regime"] = regime_at(labels, i - 1) if i else None
        return trade
    trades: list[dict] = []
    for name, bars in index_bars.items():
        closes, free = {b["ts"][:10]: b["close"] for b in bars}, {"long": "", "short": ""}
        for b, state in zip(bars, days_and_trend(bars, x)):
            day = b["ts"][:10]
            if state is None or not x["start"] <= day <= x["end"]:
                continue
            side = "long" if state[0] > 0 else "short"
            if day < free[side]:
                continue
            t = one(name, "index", side, day, closes, 0.0, f"index {SIDES[side][2]}")
            if t:
                free[side] = (t["exit_ts"] or tp.NO_TIME_STOP)[:10]
                trades.append(t)
    every: list[dict] = []
    stocks = [s for s in symbols if s["symbol"] in ever and s.get("spot_token")]
    for _ in range(len(ever) - len(stocks)):
        note("most traded stocks without share prices (no longer in the F&O list)")
    for n, s in enumerate(stocks, 1):
        bars, symbol, free = bars_of(s["spot_token"]), s["symbol"], {"long": "", "short": ""}
        if len(bars) <= x["trend_days"]:
            note("stocks without enough history")
            continue
        closes, splits = {b["ts"][:10]: b["close"] for b in bars}, set(tp.split_bars(bars))
        offset, step, held_back = zlib.crc32(symbol.encode()) % x["ordinary_every"], x["ordinary_every"], x["trend_days"]
        for t, state in enumerate(days_and_trend(bars, x)):
            day = bars[t]["ts"][:10]
            if state is None or not x["start"] <= day <= x["end"] or symbol not in top.get(day, ()):
                continue
            if any(t - held_back < i <= t for i in splits):
                note("dropped, split or bonus in the share prices")
                continue
            side = "long" if state[0] > 0 else "short"
            extreme = round(state[1] if side == "long" else 100 - state[1], 4)
            label = f"stocks {SIDES[side][2]}"
            if extreme < x["rsi_level"]:
                note(f"{label}: signals")
                if day < free[side]:
                    note(f"{label}: skipped, already in a trade")
                    continue
                got = one(symbol, "every", side, day, closes, extreme, label)
                if got:
                    free[side] = (got["exit_ts"] or tp.NO_TIME_STOP)[:10]
                    every.append(got)
            elif (t + offset) % step == 0:
                got = one(symbol, "ordinary", side, day, closes, extreme, "ordinary days")
                if got:
                    trades.append(got)
        get.cache_clear()
        if n % 5 == 0:
            progress(f"spreads: {n}/{len(stocks)} stocks")
    trades += every
    for side in SIDES:
        mine = [t for t in every if t["direction"] == side]
        took = account(mine, x["max_open"])
        for _ in range(len(mine) - len(took)):
            note(f"stocks {SIDES[side][2]}: skipped, {x['max_open']} spreads already open")
        trades += took
    trades.sort(key=lambda t: (t["signal_ts"], t["setup"], t["symbol"]))
    return trades


def summary(trades: list[dict], x: dict | None = None) -> dict:
    """``{groups, checks, verdicts, notes}`` like the other fixed tests: four books, each judged on its own, after costs."""
    x = x or settings()
    bar, split = x["pass_bar"], x["split"]
    groups, checks, verdicts, notes = {}, [], {}, []
    block = lambda rows: tp._block(rows, 7, bar["luck_z"])        # noqa: E731 - a month of signals counts as one bet
    halves = lambda rows: {"all": block(rows), "before": block([t for t in rows if t["signal_ts"][:10] < split]),      # noqa: E731
                           "from": block([t for t in rows if t["signal_ts"][:10] >= split])}
    pair = lambda g: " / ".join(f"{g[h]['avg_r']:+.3f}R" if g[h]["trades"] else "no trades" for h in ("before", "from"))     # noqa: E731
    for (market, side), name in BOOKS.items():
        pick = lambda kind: [t for t in trades if t["setup"] == setup_of(kind, side)]       # noqa: E731, B023
        mine = pick("account" if market == "stock" else "index")
        closed = [t for t in mine if t["status"] == "closed"]
        fits = [t for t in closed if t["lot_fits"]]
        g, other = halves(mine), halves(pick("ordinary")) if market == "stock" else None
        shown = {"ten open at most" if market == "stock" else "one open an index": g, "only where one lot fits": halves(fits)}
        if market == "stock":
            shown |= {"every signal": halves(pick("every")), "ordinary days": other}
        for label, got in shown.items():
            groups.update({f"{name}, {label} · {when}": got[h] for h, when in (
                ("all", "whole period"), ("before", f"before {split}"), ("from", f"from {split}"))})
        need = bar["min_trades" if market == "stock" else "min_trades_index"]
        avg, margin, drop, total = g["all"].get("avg_r"), g["all"].get("margin_r"), largest_drop(closed), sum(t["pnl_r"] for t in closed)
        fit_avg = sum(t["pnl_r"] for t in fits) / len(fits) if fits else None
        rows = [("at least %d trades in each period" % need, f"{g['before']['trades']} / {g['from']['trades']}",
                 min(g["before"]["trades"], g["from"]["trades"]) >= need),
                (f"at least {bar['min_win_rate']}% winners", f"{g['all'].get('win_rate', 0)}%", g["all"].get("win_rate", 0) >= bar["min_win_rate"]),
                (f"profit after costs before and from {split}", pair(g), all((g[h].get("avg_r") or 0) > 0 for h in ("before", "from"))),
                ("average bigger than luck", f"{avg:+.3f}R against ±{margin:.3f}R" if margin is not None else "too few trades",
                 margin is not None and avg > margin)]
        if other:
            rows.append(("better a trade than ordinary days in both periods", f"{pair(g)} (they made {pair(other)})",
                         all(g[h]["trades"] and other[h]["trades"] and g[h]["avg_r"] > other[h]["avg_r"] for h in ("before", "from"))))
        rows += [("total profit bigger than the largest drop", f"{total:+.1f}R against {drop:.1f}R", total > drop),
                 (f"{bar['min_fit_trades']}+ trades where one lot fits, and they make money",
                  f"{len(fits)} trades, {fit_avg:+.3f}R" if fits else "none", len(fits) >= bar["min_fit_trades"] and fit_avg > 0)]
        mine_checks = [{"check": f"{name}: {c}", "result": r, "ok": bool(ok)} for c, r, ok in rows]
        checks += mine_checks
        verdicts[name] = all(c["ok"] for c in mine_checks)
        won, lost = [t["pnl_r"] for t in closed if t["pnl_r"] > 0], [-t["pnl_r"] for t in closed if t["pnl_r"] <= 0]
        if won and lost:
            w, lo = sum(won) / len(won), sum(lost) / len(lost)
            losses = sorted(t["lot_loss"] for t in closed)
            notes.append(f"{name}: average win {w:.2f}R, average loss {lo:.2f}R, so it needs {100 * lo / (w + lo):.0f}% winners just to break even. "
                         f"One lot can lose ₹{losses[len(losses) // 2]:,.0f} (the middle trade).")
    odd = sum(1 for t in trades if t["status"] == "closed" and t["priced_by"] == "intrinsic")
    return {"groups": groups, "checks": checks, "verdicts": verdicts,
            "notes": ["1R = the most the spread can lose (width minus credit). With ₹10,000 at risk in each, 0.01R is ₹100.", *notes,
                      *([f"{odd} exits had no option price and were valued at what the option was worth if exercised."] if odd else []),
                      "The index bull put overlaps with the live option spreads, which also sell index puts in strong uptrends.",
                      "A pass means paper trading next, not a live change. A book that does not pass is dropped."]}
