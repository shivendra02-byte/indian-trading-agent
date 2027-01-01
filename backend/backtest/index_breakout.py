"""The 1H index breakout with a closer stop, 2016 - November 2025 (asked 1 Jan 2027; backtest only, no live rule reads this).

The live 20-bar breakout on NIFTY and BANKNIFTY makes a handful of trades a year: most breakouts fail "stop too wide"
(the last swing is more than 3 ATR away) or "no room for 2R", and one lot of what passes usually risks more than the 1%
limit. Three stops, each with the live exit and with a fixed stop and target:

  now     the live rules: stop beyond the last swing, target the next level (2R to 4R)
  candle  stop beyond the breakout candle, target 2R
  cap     the live stop, placed at 3 ATR when the swing is further away, target 2R

Everything else is the live rule set through ``setups.evaluate()``: NIFTY's daily regime and its permissions, the trend
checks as score points, the minimum score, no buys in a sideways market. One open trade per index and version. Different
from the normal index futures backtest: RBI / Budget days are traded, as live; costs are ``cost_bps``; and every trade
carries the rupees one lot would risk today (today's lot size and price, the trade's stop in %).

Each version is compared with ordinary entries: the close of the ``control_bar`` hour on every day in a direction the
rules allow, with the version's own usual stop (median, in ATR), target and exit.

The index has no volume, so the live 1.5x volume check can't be tested. Settings and the pass bar: ``index_breakout`` in
config/research.yaml, fixed before the first run.
"""

from __future__ import annotations

import bisect
import copy
from datetime import date, datetime, timedelta
from statistics import median
from typing import Callable

HOURLY, DAILY = "60minute_index", "day_long"
INDICES = ("NIFTY", "BANKNIFTY")
_2R = {"strategies.breakout.target": "fixed_r", "strategies.breakout.target_r": 2.0}
STOPS: dict[str, tuple[str, dict]] = {
    "now": ("Today's rules", {}),
    "candle": ("Stop behind the breakout candle, 2R", {"strategies.breakout.stop": "breakout_bar", **_2R}),
    "cap": ("Stop at most 3 ATR, 2R", {"strategies.breakout.cap_stop_atr": 3.0, **_2R})}
EXITS = {"trail": ("trailing stop", None), "fixed": ("no trailing stop", {"mode": "fixed"})}
VERSIONS = {f"{s}_{e}": f"{STOPS[s][0]}, {EXITS[e][0]}" for s in STOPS for e in EXITS}
MAIN = "now_trail"                     # live


def settings() -> dict:
    from backend.research.config import load
    return copy.deepcopy(load()["index_breakout"])


def setup_of(version: str) -> str:
    return f"ixb_{version}"


def control_of(version: str) -> str:
    return f"ixb_any_{version}"


def allowed(regime: str | None, direction: str) -> bool:
    """May the live rules take a breakout this way on a day like this?"""
    from backend.decision.config import get_config
    from backend.signals.setups import block_matches
    rule = get_config().global_.permissions.get(regime, {}).get("breakout")
    blocks = (get_config().instrument("index_futures").model_extra or {}).get("blocked_setups") or ()
    return bool(rule and direction in rule.directions
                and not any(block_matches(b, "breakout", "breakout", direction, regime, None) for b in blocks))


class Market:
    """One index, point in time: bar ``j`` sees daily bars before its day and its own hour's close."""

    def __init__(self, hourly: list[dict], daily: list[dict], nifty: list[dict], x: dict):
        from backend.backtest.engine import hours_view, mark_eod
        from backend.signals.indicators import atr
        sessions = {b["ts"][:10] for b in hourly if b["ts"][11:16] == "09:15"}       # drops the evening Muhurat sessions
        self.bars = mark_eod([b for b in hourly if b["ts"][:10] in sessions])
        self.daily, self.nifty, self.x = daily, nifty, x
        self.days, self.nifty_days = [b["ts"][:10] for b in daily], [b["ts"][:10] for b in nifty]
        self.sessions = sorted(sessions)
        self.views = {tf: hours_view(self.bars, int(tf[0])) for tf in ("2h", "4h")}
        self.atr = atr(self.bars, 14)
        self._regime: dict[str, str | None] = {}

    def regime(self, day: str) -> str | None:
        from backend.signals.regime import current_regime
        if day not in self._regime:
            k = bisect.bisect_left(self.nifty_days, day)
            self._regime[day] = current_regime(self.nifty[max(0, k - 300):k])["regime"] if k >= 200 else None
        return self._regime[day]

    def order(self, j: int, hold: int, entry_bars: int) -> tuple[list[dict], str, date]:
        """(the bars after ``j``, when the entry order ends, the last holding day)."""
        day = self.bars[j]["ts"][:10]
        end = datetime.fromisoformat(self.bars[j]["ts"]) + timedelta(hours=1)
        until = min(end + timedelta(hours=entry_bars), datetime.fromisoformat(f"{day}T15:00:00"))
        last = self.sessions[bisect.bisect_left(self.sessions, day):][:hold + 1][-1]
        path = []
        for b in self.bars[j + 1:j + 8 * (hold + 2)]:
            if b["ts"][:10] > last:
                break
            path.append(b)
        return path, until.isoformat(timespec="seconds"), date.fromisoformat(last)

    def signal_bars(self):
        """Bars that may signal: inside the test's dates, closing before the last 30 minutes are reached."""
        return (j for j, b in enumerate(self.bars) if j >= 60 and self.x["start"] <= b["ts"][:10] <= self.x["end"]
                and b["ts"][11:16] <= "13:15")


def breakouts(m: Market, note: Callable[[str], None] = lambda k: None) -> list[tuple[int, dict]]:
    """Every breakout the rule set in force takes, whatever is open: (bar, the live ``evaluate()`` candidate)."""
    from backend.backtest.engine import _reason_key
    from backend.decision.config import get_config
    from backend.signals.setups import apply_blocked_setups, evaluate
    cfg = get_config()
    extra = cfg.instrument("index_futures").model_extra or {}
    n, least = cfg.strategy("breakout").lookback, cfg.global_.scoring.min_shortlist_score
    out = []
    for j in m.signal_bars():
        bar, prior = m.bars[j], m.bars[j - n:j]
        side = ("long" if bar["close"] > max(b["high"] for b in prior) else
                "short" if bar["close"] < min(b["low"] for b in prior) else None)
        regime = m.regime(bar["ts"][:10])
        if side is None or regime is None:
            continue
        note("breakouts")
        k = bisect.bisect_left(m.days, bar["ts"][:10])
        cands = [c for c in evaluate(m.bars[max(0, j - 399):j + 1], m.views["4h"].upto(j), regime, directions=(side,),
                                     is_stock=False, confirmations={"2h": m.views["2h"].upto(j)},
                                     context={"day": m.daily[max(0, k - 300):k]}, volume_available=False,
                                     selection_mode=extra.get("selection_mode"),
                                     require_permission=bool(extra.get("shortlist_requires_permission")),
                                     book="index_futures") if c["setup"] == "breakout"]
        apply_blocked_setups(cands, extra.get("blocked_setups"), regime, None)
        c = cands[0] if cands else {"reject_reason": "not enough bars"}
        if c.get("valid") and c["score"] >= least:
            out.append((j, c))
        else:
            note(_reason_key(c.get("reject_reason") or "score below the minimum"))
    return out


def ordinary(m: Market, stop_atr: float, rr: float) -> list[tuple[int, dict]]:
    out = []
    for j in m.signal_bars():
        bar, a = m.bars[j], m.atr[j]
        if bar["ts"][11:16] != m.x["control_bar"] or not a:
            continue
        regime = m.regime(bar["ts"][:10])
        for s, side in ((1, "long"), (-1, "short")):
            if allowed(regime, side):
                out.append((j, {"setup": "breakout", "direction": side, "entry": bar["close"], "stop": bar["close"] - s * stop_atr * a,
                                "target": bar["close"] + s * rr * stop_atr * a, "atr": a, "score": 0, "regime": regime, "valid": True}))
    return out


def follow(m: Market, symbol: str, signals: list[tuple[int, dict]], version: str, lot: dict, x: dict, control: bool = False) -> list[dict]:
    """One open trade at a time (per side for the ordinary entries, which are for comparison only)."""
    from backend.backtest.batch import cost_r
    from backend.backtest.engine import _record, _simulate
    from backend.decision.config import get_config, lots_within_risk
    inst = get_config().instrument("index_futures")
    rule = EXITS[version.split("_")[1]][1] or get_config().exit_rule("index_futures")
    out, busy, setup = [], {}, control_of(version) if control else setup_of(version)
    for j, c in signals:
        ts, side = m.bars[j]["ts"], c["direction"] if control else "any"
        if busy.get(side, "") > ts:
            continue
        path, until, last = m.order(j, inst.max_hold_trading_days, int((inst.model_extra or {}).get("entry_valid_bars", 2)))
        if not path:
            continue
        o = _simulate({**c, "exit_rule": rule}, path, until, last, "index_futures")
        busy[side] = o["exit_ts"] if o["status"] == "closed" else "9999" if o["status"] == "open" else ""
        cost, main = cost_r(c["entry"], c["stop"], x["cost_bps"]) or 0.0, version == MAIN and not control
        r = _record(c, symbol, ts, "passed", o)
        gross, risk = r["pnl_r"], None
        if lot.get("size") and lot.get("price"):
            risk = round(abs(c["entry"] - c["stop"]) / c["entry"] * lot["price"] * lot["size"])
        r.update(setup=setup, book=f"{setup}:{side}:{symbol}", pnl_r_gross=gross, cost_r=round(cost, 3),
                 pnl_r=round(gross - cost, 3) if gross is not None else None, trail_pnl_r=None, fixed_pnl_r=None, stop_type=None,
                 lot_risk_today=risk, lot_fits=lots_within_risk("index_futures", risk, symbol)[0] >= 1 if risk else None,
                 stop_atr=round(abs(c["entry"] - c["stop"]) / c["atr"], 2), shadow_setup=not main, eligible=main, shortlisted=main)
        out.append(r)
    return out


def check_prices(symbols: list[dict], x: dict) -> None:
    from backend.marketdata.candles import first_stored, last_stored
    for s in symbols:
        t = s["spot_token"]
        first, last, d = first_stored(t, HOURLY), last_stored(t, HOURLY), first_stored(t, DAILY)
        if not (first and last and d) or str(last)[:10] < x["end"][:8] + "01":
            raise RuntimeError(f"{s['symbol']}'s older prices are missing: press 'Download index 1H prices' first")
        if str(first)[:10] > (date.fromisoformat(x["start"]) + timedelta(days=31)).isoformat():
            raise RuntimeError(f"Zerodha's 1H prices of {s['symbol']} only reach back to {str(first)[:10]}, so the first half can't be judged")


def run(start: date, end: date, symbols: list[dict], nifty: list[dict], progress: Callable[[str], None] = lambda m: None,
        daily_only: bool = False, funnel=None) -> list[dict]:
    """Runner for backtest segment ``index_breakout``. ``nifty`` (the short stored series) is replaced by the long one."""
    from backend.autotune.runner import rules
    from backend.backtest.sweep_older import check_dates
    from backend.marketdata.candles import get_candles
    from backend.marketdata.instruments import active_future
    x = settings()
    check_dates(start, end, x)
    check_prices(symbols, x)
    daily = {s["symbol"]: get_candles(s["spot_token"], DAILY) for s in symbols}
    markets = {s["symbol"]: Market(get_candles(s["spot_token"], HOURLY), daily[s["symbol"]], daily["NIFTY"], x) for s in symbols}
    lots = {s["symbol"]: {"size": (active_future(s["symbol"]) or {}).get("lot_size"),
                          "price": (get_candles(s["spot_token"], "day", limit=1) or daily[s["symbol"]][-1:])[0]["close"]} for s in symbols}
    trades = []
    for n, (key, (label, changes)) in enumerate(STOPS.items(), 1):
        progress(f"index breakouts: {label.lower()} ({n}/{len(STOPS)})")
        with rules(changes):
            found = {name: breakouts(m, (lambda k, _l=label: funnel.add(f"{_l}: {k}")) if funnel is not None else lambda k: None)
                     for name, m in markets.items()}
            every = [c for rows in found.values() for _, c in rows]
            usual = (median(abs(c["entry"] - c["stop"]) / c["atr"] for c in every), median(c["rr"] for c in every)) if every else None
            for e in EXITS:
                for name, m in markets.items():
                    trades += follow(m, name, found[name], f"{key}_{e}", lots[name], x)
                    if usual:
                        trades += follow(m, name, ordinary(m, *usual), f"{key}_{e}", lots[name], x, control=True)
    trades.sort(key=lambda t: (t["signal_ts"], t["setup"], t["symbol"]))
    return trades


def summary(trades: list[dict], x: dict | None = None) -> dict:
    """``{groups, checks, verdicts, notes}`` like the other fixed tests (R already after costs)."""
    from backend.backtest.turning_points import _block
    x = x or settings()
    bar, split = x["pass_bar"], x["split"]
    years = (date.fromisoformat(x["end"]) - date.fromisoformat(x["start"])).days / 365.25
    closed = [t for t in trades if t["status"] == "closed" and t.get("pnl_r") is not None]
    halves = {"before": lambda t: t["signal_ts"][:10] < split, "from": lambda t: t["signal_ts"][:10] >= split}

    def split_up(setup: str) -> dict:
        mine = [t for t in closed if t["setup"] == setup]
        one = lambda rows: _block(rows, 7, bar["luck_z"])      # noqa: E731 - a month of signals counts as one bet
        return {"rows": mine, "all": one(mine), **{h: one([t for t in mine if f(t)]) for h, f in halves.items()},
                "fits": one([t for t in mine if t.get("lot_fits")])}
    got = {v: split_up(setup_of(v)) for v in VERSIONS}
    other = {v: split_up(control_of(v)) for v in VERSIONS}
    groups, checks, verdicts = {}, [], {}

    def pair(g: dict) -> str:
        return " / ".join(f"{g[h]['avg_r']:+.3f}R" if g[h]["trades"] else "no trades" for h in halves)

    def beats(a: dict, b: dict) -> bool:
        return all(a[h]["trades"] and b[h]["trades"] and a[h]["avg_r"] > b[h]["avg_r"] for h in halves)
    for v, name in VERSIONS.items():
        g, o = got[v], other[v]
        groups.update({f"{name} · whole period": g["all"], f"{name} · before {split}": g["before"], f"{name} · from {split}": g["from"],
                       f"{name} · one lot fits your risk limit": g["fits"], f"{name} · ordinary entries": o["all"]})
        rest = sum(sorted(t["pnl_r"] for t in g["rows"])[:-bar["best_trades"]])
        fits = g["fits"]
        mine = [{"check": f"{name}: at least {bar['min_trades']} trades", "result": f"{g['all']['trades']} ({g['all']['trades'] / years:.0f} a year)",
                 "ok": g["all"]["trades"] >= bar["min_trades"]},
                {"check": f"{name}: profit after costs before and from {split}", "result": pair(g),
                 "ok": all((g[h].get("avg_r") or 0) > 0 for h in halves)},
                {"check": f"{name}: still a profit without its {bar['best_trades']} best trades", "result": f"{rest:+.1f}R", "ok": rest > 0},
                {"check": f"{name}: better a trade than ordinary entries in both periods", "result": f"{pair(g)} (ordinary {pair(o)})", "ok": beats(g, o)},
                {"check": f"{name}: at least {bar['min_fits']} trades where one lot fits your risk limit, and they make money",
                 "result": f"{fits['trades']}" + (f", {fits['avg_r']:+.3f}R" if fits["trades"] else ""),
                 "ok": fits["trades"] >= bar["min_fits"] and fits["avg_r"] > 0}]
        if v != MAIN:
            mine.append({"check": f"{name}: better a trade than today's rules in both periods",
                         "result": f"{pair(g)} (today's rules {pair(got[MAIN])})", "ok": beats(g, got[MAIN])})
        checks += mine
        verdicts[name] = all(c["ok"] for c in mine)
    lucky = [n for n, ok in verdicts.items() if ok and (groups[f"{n} · whole period"].get("margin_r") is None
                                                        or groups[f"{n} · whole period"]["avg_r"] <= groups[f"{n} · whole period"]["margin_r"])]
    return {"groups": groups, "checks": checks, "verdicts": verdicts,
            "notes": [*([f"Passed, but the average could still be luck: {'; '.join(lucky)}."] if lucky else []),
                      "The live volume check (1.5x, 2x in a sideways market) can't be tested: the index has no volume. Live takes fewer trades than this.",
                      "“One lot fits” uses today's lot sizes and prices with each trade's stop in percent: an estimate. NIFTY and BANKNIFTY "
                      "mostly move together, so two trades on one day are close to one bet.",
                      "A pass means paper trading next, not a live change. Six versions share one chance of a lucky pass, so “± luck” is wider than usual."]}
