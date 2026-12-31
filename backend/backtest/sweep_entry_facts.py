"""What was visible before a sweep's entry, and did it separate winners from losers? (asked 31 Dec 2026 after the
IRFC / RVNL / SAGILITY sweeps of 29 Dec; backtest only, no live rule reads this).

**Four facts**, each read at the signal from completed bars only:

  level     the sweep's extreme is within ``level_atr`` daily ATR of an old daily swing low (high for sells) that
            no day has closed beyond since
  reaction  in the last ``reaction_days`` days a heavy-volume day moved at least ``reaction_atr`` daily ATR in the
            trade's direction, and the sweep has not gone back beyond where that move began
  break     the stock closed outside its previous ``break_range_days``-day range within the last ``break_days`` days
  nifty     NIFTY is at least ``nifty_atr`` 1H ATR below its 1H average for a buy (above it for a sell)

The trades with and without each fact are compared. Either side may be the better one.

**Which came first.** Trades are followed on 1H bars; when one bar touches the stop and the target, the stop is
assumed. RVNL (30 Dec 2026) had reached its target in the first five minutes. Where 10- or 15-minute bars are
stored they decide the order. The stop stays when they can't tell (both in one bar, bars missing or not matching).
The run's other tables keep the old assumption; only this comparison uses the corrected result.

Settings, definitions and the pass bar: ``sweep_entry_facts`` in config/research.yaml, fixed before the first run.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Callable, Sequence

FACTS = {"level": "Near an old daily support / resistance", "reaction": "Heavy-volume bounce from there, still holding",
         "break": "Fresh daily range break (last days)", "nifty": "NIFTY stretched against the trade"}
BASE = "All sweeps, as recorded (stop first)"
FIXED = "All sweeps, order corrected"
CLOSE = "Refused only for a stop under the minimum, as recorded"
CLOSE_FIXED = "Refused only for a stop under the minimum, order corrected"
STOPS = ("stop", "breakeven_stop", "trail_stop")


def settings() -> dict:
    from backend.research.config import load
    return load()["sweep_entry_facts"]


class Facts:
    """One stock's facts at a sweep; ``nifty``: NIFTY's 1H bars (shared by all stocks)."""

    def __init__(self, daily: Sequence[dict], nifty: dict[str, float], cfg: dict | None = None):
        from backend.signals.indicators import atr
        self.cfg, self.daily, self.nifty = cfg or settings(), daily, nifty
        self.atr = atr(daily, 14)

    def tags(self, days: int, pattern: dict, direction: str, signal_ts: str) -> dict:
        """``days``: how many daily bars were complete before the signal's session."""
        s = 1 if direction == "long" else -1
        stretch = self.nifty.get(signal_ts[:16])
        out = {"level": None, "reaction": None, "break": None,
               "nifty": None if stretch is None else s * stretch <= -self.cfg["nifty_atr"]}
        need = max(self.cfg["volume_days"] + self.cfg["reaction_days"], self.cfg["break_range_days"] + self.cfg["break_days"]) + 15
        if days >= need and self.atr[days - 1]:
            out["level"] = self._level(days, pattern["extreme"], s)
            out["reaction"] = self._reaction(days, pattern["extreme"], s)
            out["break"] = self._break(days)
        return {"entry_facts": out}

    def _level(self, days: int, extreme: float, s: int) -> bool:
        from backend.signals.indicators import swing_points
        c = self.cfg
        first = max(0, days - c["level_lookback_days"])
        window = self.daily[first:days]
        highs, lows = swing_points(window, c["level_swing_days"])
        return any(len(window) - 1 - i >= c["level_min_age_days"]
                   and abs(extreme - price) <= c["level_atr"] * self.atr[days - 1]
                   and all(s * (b["close"] - price) >= 0 for b in window[i + 1:])
                   for i, price in (lows if s > 0 else highs))

    def _reaction(self, days: int, extreme: float, s: int) -> bool:
        c, d = self.cfg, self.daily
        for i in range(days - c["reaction_days"], days):
            usual = sum(b["volume"] or 0 for b in d[i - c["volume_days"]:i]) / c["volume_days"]
            if not usual or not self.atr[i - 1] or (d[i]["volume"] or 0) < c["reaction_volume"] * usual:
                continue
            if s * (d[i]["close"] - d[i - 1]["close"]) < c["reaction_atr"] * self.atr[i - 1]:
                continue
            began = min(d[i]["low"], d[i - 1]["low"]) if s > 0 else max(d[i]["high"], d[i - 1]["high"])
            if s * (extreme - began) >= 0:
                return True
        return False

    def _break(self, days: int) -> bool:
        c, d = self.cfg, self.daily
        for i in range(days - c["break_days"], days):
            before = d[i - c["break_range_days"]:i]
            if d[i]["close"] > max(b["high"] for b in before) or d[i]["close"] < min(b["low"] for b in before):
                return True
        return False


def nifty_stretch(hourly: Sequence[dict], cfg: dict | None = None) -> dict[str, float]:
    """``{bar start: (close - average) / ATR}`` of NIFTY's 1H bars; each value uses bars up to that one."""
    from backend.signals.indicators import atr, ema
    cfg = cfg or settings()
    avg, a = ema([b["close"] for b in hourly], cfg["nifty_ema"]), atr(hourly, 14)
    return {b["ts"][:16]: (b["close"] - m) / v for b, m, v in zip(hourly, avg, a) if m is not None and v}


class FineBars:
    """One stock's 10-minute bars (15-minute where there are none), read only when a trade needs them."""

    def __init__(self, load: Callable[[str], list[dict]]):
        self.load, self.series = load, None

    def hour(self, bar: dict) -> list[dict] | None:
        """The short bars inside one 1H bar; None when missing or when their range isn't the hour's."""
        if self.series is None:
            self.series = []
            for interval in ("10minute", "15minute"):
                hours: dict[str, list[dict]] = {}
                for b in self.load(interval):
                    t = datetime.fromisoformat(b["ts"][:16])
                    start = t - timedelta(minutes=(t.hour * 60 + t.minute - 15) % 60)       # NSE hours start at :15
                    hours.setdefault(start.isoformat(timespec="minutes"), []).append(b)
                self.series.append(hours)
        for hours in self.series:
            got = hours.get(bar["ts"][:16])
            if got and all(abs(f(b[k] for b in got) - bar[k]) <= 0.001 * bar[k] for f, k in ((max, "high"), (min, "low"))):
                return got
        return None


def order(c: dict, outcome: dict, path: Sequence[dict], fine: FineBars) -> dict:
    """``{}`` unless the exit's 1H bar touched both the stop and the target; else ``hour_order`` (target_first /
    stop_first / unclear) and, for target_first, ``pnl_r_ordered``."""
    if outcome.get("status") != "closed" or outcome.get("exit_reason") not in STOPS:
        return {}
    s = 1 if c["direction"] == "long" else -1
    bar = next((b for b in path if b["ts"] == outcome["exit_ts"]), None)
    if bar is None or s * ((bar["high"] if s > 0 else bar["low"]) - c["target"]) < 0:
        return {}
    won = {"hour_order": "target_first",
           "pnl_r_ordered": round(s * (c["target"] - outcome["fill_price"]) / outcome["risk_per_unit"], 3)}
    filled = outcome["fill_ts"] != outcome["exit_ts"]
    for b in fine.hour(bar) or []:
        against, favour = (b["low"], b["high"]) if s > 0 else (b["high"], b["low"])
        just_filled = False
        if not filled:
            if s * (against - c["entry"]) > 0:
                continue
            filled = just_filled = True
        stop, target = s * (against - outcome["exit_price"]) <= 0, s * (favour - c["target"]) >= 0
        if target and (stop or just_filled):
            break                                    # both in one short bar, or the target may be from before the fill
        if stop:
            return {"hour_order": "stop_first"}
        if target:
            return won
    return {"hour_order": "unclear"}


def _difference(yes: list[dict], no: list[dict], z: float) -> tuple[float, float] | None:
    """Average R with the fact minus without it, and its luck margin (all trades of one day = one bet)."""
    if not yes or not no:
        return None
    a, b = (sum(t["pnl_r"] for t in g) / len(g) for g in (yes, no))
    bets: dict[str, float] = {}
    for g, mean, sign in ((yes, a, 1), (no, b, -1)):
        for t in g:
            k = t["signal_ts"][:10]
            bets[k] = bets.get(k, 0.0) + sign * (t["pnl_r"] - mean) / len(g)
    n = len(bets)
    return a - b, z * math.sqrt(n / (n - 1) * sum(x * x for x in bets.values())) if n > 1 else math.inf


def summary(trades: list[dict], split_date: str | None = None, cfg: dict | None = None) -> dict | None:
    """``{groups, checks, verdicts, notes}`` like the other sweep comparisons; None for an older run."""
    from backend.backtest.batch import COST_KIND, cost_r
    from backend.backtest.sweep_momentum import _own_book
    from backend.backtest.turning_points import _block
    from backend.research.config import cost_bps
    if not any("entry_facts" in t for t in trades):
        return None
    cfg = cfg or settings()
    bar, bps = cfg["pass_bar"], cost_bps(COST_KIND["sweep_proxy"])

    def after_costs(rows: list[dict], corrected: bool) -> list[dict]:
        out = []
        for t in rows:
            c = cost_r(t.get("entry"), t.get("stop"), bps) or 0.0
            r = t["pnl_r_ordered"] if corrected and t.get("pnl_r_ordered") is not None else t.get("pnl_r")
            out.append({**t, "cost_r": c, "pnl_r": r - c if r is not None else None})
        return out

    groups: dict[str, dict] = {}

    def show(name: str, mine: list[dict]) -> dict:
        def one(part: list[dict]) -> dict:
            return {**_block(part, 10), "still_open": sum(1 for t in part if t["status"] == "open")}
        got = {"all": one(mine)}
        if split_date:
            got["before"] = one([t for t in mine if t["signal_ts"][:10] < split_date])
            got["after"] = one([t for t in mine if t["signal_ts"][:10] >= split_date])
            groups[f"{name} · before the split"], groups[f"{name} · after the split"] = got["before"], got["after"]
        else:
            groups[name] = got["all"]
        return got

    live = _own_book([t for t in trades if t.get("decision", "passed") == "passed"])
    close = _own_book([t for t in trades if t.get("decision", "passed") != "passed"
                       and (t.get("reject_reason") or "").startswith("stop only") and ";" not in t["reject_reason"]])
    for rows, was, now in ((live, BASE, FIXED), (close, CLOSE, CLOSE_FIXED)):
        show(was, after_costs(rows, False))
        show(now, after_costs(rows, True))
    fixed = after_costs(live, True)

    def pair(b: dict) -> str:
        return " / ".join(f"{b[k]['avg_r']:+.3f}R" if b[k].get("avg_r") is not None else "no trades"
                          for k in ("before", "after"))

    checks, verdicts, unread = [], {}, []
    for key, name in FACTS.items():
        side = {v: [t for t in fixed if (t.get("entry_facts") or {}).get(key) is v] for v in (True, False)}
        if missing := len(fixed) - len(side[True]) - len(side[False]):
            unread.append(f"{name}: {missing}")
        got = {True: show(f"{name}: yes", side[True]), False: show(f"{name}: no", side[False])}
        if not split_date:
            continue
        done = {v: [t for t in side[v] if t["status"] == "closed" and t["pnl_r"] is not None] for v in side}
        diff = _difference(done[True], done[False], bar["luck_z"])
        best = diff is not None and diff[0] > 0
        gaps = [(got[best][k].get("avg_r"), got[not best][k].get("avg_r")) for k in ("before", "after")]
        word = "with it" if best else "without it"
        mine = [
            {"check": f"{name}: at least {bar['min_each']} trades with it and without it",
             "result": f"{len(done[True])} with, {len(done[False])} without",
             "ok": min(len(done[True]), len(done[False])) >= bar["min_each"]},
            {"check": f"{name}: the same side is better before and after the split",
             "result": f"with {pair(got[True])}, without {pair(got[False])}",
             "ok": all(a is not None and b is not None and a > b for a, b in gaps)},
            {"check": f"{name}: trades {word} make money after costs before and after", "result": pair(got[best]),
             "ok": all((a or 0) > 0 for a, _ in gaps)},
            {"check": f"{name}: the difference is larger than luck",
             "result": f"{diff[0]:+.3f}R ± {diff[1]:.3f}" if diff else "one side is empty",
             "ok": diff is not None and abs(diff[0]) > diff[1]}]
        checks += mine
        verdicts[name] = all(c["ok"] for c in mine)
    both = [t for t in live + close if t.get("hour_order")]
    count = {k: sum(1 for t in both if t["hour_order"] == k) for k in ("target_first", "stop_first", "unclear")}
    notes = [f"After costs of {bps:g} bps a side. The four facts are compared on the live-rule sweeps with the corrected order; "
             "“yes” and “no” are the same trades split in two.",
             f"Stop and target in the same hour: {len(both)} trades. Shorter bars show the target first in "
             f"{count['target_first']}, the stop first in {count['stop_first']}; {count['unclear']} could not be told and stay losses.",
             f"Four facts are tested at once, so “larger than luck” asks for {bar['luck_z']:g} standard errors, not 2."]
    if unread:
        notes.append("Not enough price history to read the fact (left out): " + "; ".join(unread) + ".")
    return {"groups": groups, "checks": checks, "verdicts": verdicts, "notes": notes}
