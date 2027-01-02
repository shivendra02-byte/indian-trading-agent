"""Why trades won and lost, for the weekly reviews (asked 29 Dec 2026). Read-only, no AI, no cost.

The AI used to see totals and ten trades, so it could say which setup lost but not why. This module compares every
closed trade of a setup and hands the AI (and the page) the result:

* **Weeks combined:** a setup with fewer than ``MIN_TRADES`` closed trades this week gets the trades of earlier weeks
  too, one week at a time, until there are enough. With enough the AI may review it and suggest a fix; without, it is
  listed with its count only. Books are combined as well (``combined``), for setups that stay small on their own.
* **How trades ended** (``cause``): one reason per trade, so the shares add up.
* **What the losers had in common** (``findings``): for each fact known at entry (side, regime, time, stop size, volume,
  trend, score) the trades with it against the rest, after a margin for luck. Trades of one day count as one bet there.
* **Running list** (``ledger``): the loss reasons of every week since the start: which keep coming back, and whether they
  are a smaller or larger share of the losses lately.
* **Possible bugs** (``odd_data``): numbers that can't be right, such as volume at 50 times normal.

Only trades that passed the rules count; what the rules refused is one line per setup (``refused``). Retired setups are left out.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, timedelta
from statistics import median
from typing import Callable, Iterable

MIN_TRADES = 30                  # same sample as learning.MIN_SAMPLE; weeks are combined until it is reached
MIN_DAYS = 15                    # fewer separate days: still reviewed, marked "bunched on few days"
MIN_PART = 8                     # trades on each side of a comparison
TOP_FINDINGS = 6
FLAT_R = 0.1
RECENT_WEEKS = 4
WEEK_TRADES = 60                 # trades of the week listed one by one in the prompt
ODD_VOLUME = 15.0
ODD_LOSS_R = -2.0
ODD_STOP_PCT = (0.1, 15.0)
ODD_SAME_DAY = 10                # signals of one setup on one day and side
VOLUME_FIXED = "2026-12-29"      # stock futures: earlier volume ratios came from the new contract's thin history
REFUSED = ("soft_rejected", "near_miss")

CAUSES = {
    "gap": "Price jumped past the stop",
    "straight": "Went against you from the start (never up 0.5R)",
    "faded": "Was up 0.5R to 1R, then lost",
    "gave_back": "Was up 1R or more, then lost",
    "time_loss": "Closed at a loss by a time limit or a changed signal",
    "flat": "Closed at about break-even",
    "loss_unknown": "Loss, best move not recorded",
    "target": "Hit the target",
    "trail": "Trailing stop locked in a profit",
    "time_win": "Closed in profit by a time limit or a changed signal",
}
WINS = ("target", "trail", "time_win")      # "flat" counts with the losers: nothing was earned


# --- one common row ------------------------------------------------------------------------

def _num(x) -> float | None:
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def _trend(extra: dict, sign: int) -> str | None:
    """The bigger trend at entry: the daily one when the setup stores it, else the higher timeframe it was scored on."""
    v = _num((extra.get("context") or {}).get("day"))
    v = _num(extra.get("htf_trend")) if v is None else v
    return None if v is None else "flat" if v == 0 else "with the trade" if v * sign > 0 else "against the trade"


def _net(r: dict, entry: float | None, stop: float | None) -> float | None:
    """R after costs, so a close stop doesn't look better than it is (the journal's R is before them; NIFTY option
    buying already stores net R)."""
    from backend.backtest.costs import net_r
    from backend.research.config import cost_bps
    gross = _num(r.get("pnl_r"))
    if gross is None or not entry or stop is None or entry == stop or r["segment"] == "nifty_options":
        return gross
    return round(net_r(gross, entry, stop, cost_bps(r["segment"] if r["segment"] in ("stock_futures", "index_futures", "mcx") else "cash")), 4)


def from_journal(r: dict, regime: str | None = None, tags: Iterable[str] = ()) -> dict:
    x = r.get("extra") or {}
    pattern = x.get("pattern") if isinstance(x.get("pattern"), dict) else {}
    vol = _num(x.get("vol_ratio"))
    if vol is not None and r["segment"] == "stock_futures" and str(r.get("signal_ts") or r.get("signal_date") or "") < VOLUME_FIXED:
        vol = None                   # a known bug, fixed on 28 Dec: no reason may be built on it
    entry, stop = _num(r.get("fill_price")) or _num(r.get("entry")), _num(r.get("stop"))
    return {"id": r.get("id"), "group": f"{r['segment']} · {r['setup']}", "segment": r["segment"], "setup": r["setup"],
            "symbol": r["symbol"], "side": r["direction"], "regime": regime or r.get("regime"),
            "signal": str(r.get("signal_ts") or r.get("signal_date") or ""), "exit": str(r.get("exit_ts") or "")[:19],
            "entry": entry, "stop": stop, "stop_pct": 100 * abs(entry - stop) / entry if entry and stop else None,
            "volume": vol if vol is not None else _num(pattern.get("trigger_volume")),
            "trend": _trend(x, 1 if r["direction"] == "long" else -1), "score": _num(r.get("score")),
            "gross": _num(r.get("pnl_r")), "r": _net(r, entry, stop), "best": _num(r.get("mfe_r")),
            "exit_reason": r.get("exit_reason"), "refused": r.get("decision") in REFUSED,
            "told": r.get("decision") == "approved" or (r.get("panel") or {}).get("alert") == "sent",
            "target_after_stop": "stop_too_tight" in tags, "version": r.get("rule_version"),
            "daily": len(str(r.get("fill_ts") or "")) < 16 or str(r.get("signal_ts") or "")[11:16] in ("", "00:00", "15:30")}


def from_research(t: dict) -> dict:
    entry, stop = _num(t.get("entry_price")), _num(t.get("stop"))        # the first stop; the trailed one is extra.stop_now
    best = _num(t.get("mfe_r"))
    start = str(t.get("entry_ts") or t.get("entry_date") or "")
    return {"id": t.get("id"), "group": t.get("strategy") or "", "segment": t.get("strategy") or "", "setup": t.get("strategy") or "",
            "symbol": t["symbol"], "side": t["direction"], "regime": t.get("regime"), "signal": start,
            "exit": str(t.get("exit_ts") or t.get("exit_date") or "")[:19], "entry": entry, "stop": stop,
            "stop_pct": 100 * abs(entry - stop) / entry if entry and stop else None, "volume": None, "trend": None, "score": None,
            "r": _num(t.get("pnl_r")), "gross": _num(t.get("pnl_r")),
            "best": best if best is not None else _num((t.get("extra") or {}).get("mfe_r")),
            "exit_reason": t.get("exit_reason"), "refused": False, "told": False, "target_after_stop": False, "version": None,
            "daily": len(start) < 16}


def from_other_book(r: dict) -> dict:
    """An option spread or momentum trade (``other_books`` row): own tables, R before costs, best move not stored."""
    spread = r["segment"] == "option_spreads"
    return {"id": None, "group": r["segment"], "segment": r["segment"], "setup": r["segment"], "symbol": r["symbol"],
            "side": r["direction"], "kind": r["setup"].replace("_", " ") if spread else None, "regime": r.get("regime"),
            "signal": r["signal_date"], "exit": str(r.get("exit_ts") or "")[:19] if r["status"] == "closed" else "", "entry": None,
            "stop": None, "stop_pct": None, "volume": None, "trend": None, "score": None,
            "r": _num(r.get("pnl_r")) if r["status"] == "closed" else None, "gross": _num(r.get("pnl_r")) if r["status"] == "closed" else None,
            "best": None, "exit_reason": r.get("exit_reason"), "refused": False, "told": r["book"] in ("option_spreads", "momentum"),
            "target_after_stop": False, "version": None, "daily": True}


def _stopped(t: dict) -> bool:
    why = t["exit_reason"] or ""
    return "stop" in why and why != "time_stop"


def cause(t: dict) -> str:
    r, why, best = t["gross"] or 0.0, t["exit_reason"] or "", t["best"]
    if abs(r) <= FLAT_R:
        return "flat"
    if r > 0:
        return "target" if why.startswith("target") or why == "take_profit" else "trail" if _stopped(t) else "time_win"
    if why == "gap_stop":
        return "gap"
    if best is None:
        return "loss_unknown"
    if best >= 1.0:
        return "gave_back"
    if best >= 0.5:
        return "faded"
    return "straight" if _stopped(t) else "time_loss"


# --- facts known at entry --------------------------------------------------------------------

def _band(v: float | None, cuts: tuple, unit: str) -> str | None:
    if v is None:
        return None
    lo = None
    for c in cuts:
        if v < c:
            return f"under {c:g}{unit}" if lo is None else f"{lo:g} to {c:g}{unit}"
        lo = c
    return f"{lo:g}{unit} or more"


def _time(t: dict) -> str | None:
    hhmm = t["signal"][11:16]
    if t["daily"] or not hhmm:
        return None
    return "before 11:00" if hhmm < "11:00" else "11:00 to 14:00" if hhmm < "14:00" else "14:00 to 17:00" if hhmm < "17:00" else "after 17:00"


FACTORS: dict[str, tuple[str, Callable[[dict], str | None]]] = {
    "side": ("Side", lambda t: {"long": "buys", "short": "sells"}.get(t["side"])),
    "kind": ("Type", lambda t: t.get("kind")),
    "regime": ("Market condition", lambda t: t["regime"] if t["regime"] not in (None, "n/a") else None),
    "time": ("Signal time", _time),
    "stop": ("Stop distance", lambda t: _band(t["stop_pct"], (0.5, 1, 2, 4), "%")),
    "volume": ("Volume", lambda t: _band(t["volume"], (1.5, 2.5, 5), "x normal")),
    "trend": ("Bigger trend", lambda t: t["trend"]),
    "score": ("Score", lambda t: _band(t["score"], (60, 75, 90), "")),
    "market": ("Market", lambda t: t["symbol"]),
}


def _avg(xs: list[float]) -> float:
    return sum(xs) / len(xs)


def _var_of_mean(rows: list[dict]) -> float:
    """Variance of the average R when the trades of one day are one bet."""
    m, days = _avg([t["r"] for t in rows]), defaultdict(float)
    for t in rows:
        days[t["signal"][:10]] += t["r"] - m
    k = len(days)
    return sum(v * v for v in days.values()) / len(rows) ** 2 * (k / (k - 1) if k > 1 else 4)


def findings(rows: list[dict], top: int = TOP_FINDINGS) -> list[dict]:
    """Trades with a fact against the rest, clearest first. ``clear`` = the gap is beyond two standard errors; several
    facts are compared at once, so one "clear" gap in twenty is still luck: a reason to test, not proof."""
    out = []
    ordered = sorted(rows, key=lambda t: t["signal"])
    half = {id(t) for t in ordered[:len(ordered) // 2]}
    for key, (label, fn) in FACTORS.items():
        parts: dict[str, list[dict]] = defaultdict(list)
        for t in rows:
            if (v := fn(t)) is not None:
                parts[v].append(t)
        known = [t for p in parts.values() for t in p]
        for value, mine in parts.items():
            ids = {id(t) for t in mine}
            rest = [t for t in known if id(t) not in ids]
            if len(mine) < MIN_PART or len(rest) < MIN_PART:
                continue
            if len(parts) == 2 and any(f["factor"] == key for f in out):      # buys against sells is one comparison
                continue
            a, b = _avg([t["r"] for t in mine]), _avg([t["r"] for t in rest])
            margin = 2 * (_var_of_mean(mine) + _var_of_mean(rest)) ** 0.5
            signs = []
            for early in (True, False):
                x, y = ([t["r"] for t in g if (id(t) in half) == early] for g in (mine, rest))
                signs.append(None if len(x) < 3 or len(y) < 3 else _avg(x) > _avg(y))
            out.append({"factor": key, "label": label, "value": value, "n": len(mine), "days": len({t["signal"][:10] for t in mine}),
                        "win_rate": round(100 * sum(t["r"] > 0 for t in mine) / len(mine), 1), "avg_r": round(a, 3),
                        "total_r": round(sum(t["r"] for t in mine), 2), "rest_n": len(rest), "rest_avg_r": round(b, 3),
                        "gap_r": round(a - b, 3), "luck_margin_r": round(margin, 3), "clear": abs(a - b) > margin,
                        "same_in_both_halves": None if None in signs else signs[0] == signs[1] == (a > b)})
    out.sort(key=lambda f: -abs(f["gap_r"]) / (f["luck_margin_r"] or 1e-9))
    return out[:top]


# --- one group ---------------------------------------------------------------------------------

def _ended(rows: list[dict]) -> list[dict]:
    parts = defaultdict(list)
    for t in rows:
        parts[cause(t)].append(t)
    return [{"cause": c, "label": CAUSES[c], "n": len(p), "share_pct": round(100 * len(p) / len(rows)), "total_r": round(sum(t["r"] for t in p), 2)}
            for c, p in sorted(parts.items(), key=lambda kv: -len(kv[1]))]


def _typical(rows: list[dict]) -> dict:
    out = {}
    for k in ("stop_pct", "volume", "score", "best"):
        xs = [t[k] for t in rows if t[k] is not None]
        if xs:
            out[k] = round(median(xs), 2)
    return out


def analyse(rows: list[dict]) -> dict:
    """Everything about one group of closed trades. No comparisons under ``MIN_TRADES``."""
    rows = [t for t in rows if t["r"] is not None]
    n, days = len(rows), len({t["signal"][:10] for t in rows})
    out = {"n": n, "days": days, "enough": n >= MIN_TRADES, "bunched": n >= MIN_TRADES and days < MIN_DAYS}
    if not n:
        return out
    won, lost = [t for t in rows if cause(t) in WINS], [t for t in rows if cause(t) not in WINS]
    out.update(win_rate=round(100 * len(won) / n, 1), avg_r=round(_avg([t["r"] for t in rows]), 3), total_r=round(sum(t["r"] for t in rows), 2))
    if n >= MIN_TRADES:
        out.update(won=_ended(won) if won else [], lost=_ended(lost) if lost else [],
                   typical_winner=_typical(won), typical_loser=_typical(lost), findings=findings(rows))
        stopped = [t for t in lost if _stopped(t)]
        tight = sum(t["target_after_stop"] for t in stopped)
        if tight:
            out["target_hit_soon_after_stop"] = {"n": tight, "of_stopped": len(stopped)}
        versions = {t["version"] for t in rows if t["version"]}
        if len(versions) > 1:
            out["rule_versions"] = len(versions)
    return out


def _monday(day: str) -> date:
    d = date.fromisoformat(day[:10])
    return d - timedelta(days=d.weekday())


def combine_weeks(rows: list[dict], end: date) -> tuple[list[dict], dict]:
    """This week's trades, plus earlier weeks one at a time until there are ``MIN_TRADES``."""
    rows = [t for t in rows if t["r"] is not None and t["exit"][:10] <= end.isoformat()]
    this = _monday(end.isoformat())
    week = sum(_monday(t["exit"]) == this for t in rows)
    first = min((_monday(t["exit"]) for t in rows), default=this)
    start = this
    while start > first and sum(_monday(t["exit"]) >= start for t in rows) < MIN_TRADES:
        start -= timedelta(days=7)
    got = [t for t in rows if _monday(t["exit"]) >= start]
    return got, {"this_week": week, "from": start.isoformat(), "weeks": (this - start).days // 7 + 1}


def group(rows: list[dict], end: date) -> dict:
    ok, info = combine_weeks([t for t in rows if not t["refused"]], end)
    out = {**info, **analyse(ok)}
    refused = [t["r"] for t in rows if t["refused"] and t["r"] is not None and info["from"] <= t["exit"][:10] <= end.isoformat()]
    if refused:
        out["refused"] = {"n": len(refused), "avg_r": round(_avg(refused), 3)}
    return out


# --- running list and possible bugs -----------------------------------------------------------------

def ledger(rows: list[dict], end: date) -> dict:
    """Loss reasons of every week since the first trade (what won is one number a week)."""
    rows = [t for t in rows if t["r"] is not None and not t["refused"] and t["exit"][:10] <= end.isoformat()]
    if not rows:
        return {"weeks": 0, "trades": 0, "causes": []}
    this = _monday(end.isoformat())
    recent_from = this - timedelta(days=7 * (RECENT_WEEKS - 1))
    lost = [t for t in rows if cause(t) not in WINS and cause(t) != "flat"]
    recent, earlier = [t for t in lost if _monday(t["exit"]) >= recent_from], [t for t in lost if _monday(t["exit"]) < recent_from]
    share = lambda part, whole: round(100 * part / len(whole)) if whole else None   # noqa: E731
    causes = []
    for c, n in Counter(cause(t) for t in lost).most_common():
        mine = [t for t in lost if cause(t) == c]
        weeks = {_monday(t["exit"]) for t in mine}
        causes.append({"cause": c, "label": CAUSES[c], "n": n, "total_r": round(sum(t["r"] for t in mine), 2), "weeks_seen": len(weeks),
                       "this_week": sum(_monday(t["exit"]) == this for t in mine),
                       "share_last_4_weeks_pct": share(sum(cause(t) == c for t in recent), recent),
                       "share_before_pct": share(sum(cause(t) == c for t in earlier), earlier)})
    return {"since": min(_monday(t["exit"]) for t in rows).isoformat(), "weeks": len({_monday(t["exit"]) for t in rows}), "trades": len(rows),
            "losses": len(lost), "wins": sum(cause(t) in WINS for t in rows), "causes": causes}


def odd_data(rows: list[dict], start: date, end: date) -> list[dict]:
    """Trades signalled or closed in the week whose numbers look wrong, one line per kind."""
    lo, hi = start.isoformat(), end.isoformat()
    rows = [t for t in rows if lo <= t["signal"][:10] <= hi or lo <= t["exit"][:10] <= hi]
    found: dict[str, list[str]] = defaultdict(list)
    for t in rows:
        name = f"{t['symbol']} {t['signal'][:10]}"
        if (t["volume"] or 0) >= ODD_VOLUME:
            found[f"Volume {ODD_VOLUME:g} times normal or more (often a contract change or a missing history)"].append(f"{name} {t['volume']:.0f}x")
        if t["gross"] is not None and t["gross"] <= ODD_LOSS_R:
            found["Lost 2R or more, though the stop is 1R"].append(f"{name} {t['gross']:+.1f}R")
        if t["stop_pct"] is not None and not ODD_STOP_PCT[0] <= t["stop_pct"] <= ODD_STOP_PCT[1]:
            found["Stop unusually close or far (under 0.1% or over 15% of the price)"].append(f"{name} {t['stop_pct']:.2f}%")
        if t["gross"] is not None and t["best"] is not None and t["gross"] > t["best"] + 0.25:
            found["Banked more than its best recorded move"].append(f"{name} {t['gross']:+.1f}R, best {t['best']:+.1f}R")
    crowd = Counter((t["group"], t["signal"][:10], t["side"]) for t in rows if not t["refused"])
    for (g, day, side), n in sorted(crowd.items()):
        if n >= ODD_SAME_DAY:
            found[f"{ODD_SAME_DAY} or more signals of one setup on one day and side (one bet on the market, or a check that lets too much through)"].append(f"{g}, {n} {side} on {day}")
    return [{"what": k, "n": len(v), "examples": v[:6]} for k, v in found.items()]


def week_trades(rows: list[dict], start: date, end: date) -> list[str]:
    """Every trade closed this week, one line each, worst first."""
    def show(v, form="{:.1f}") -> str:
        return "?" if v is None else form.format(v) if isinstance(v, float) else str(v)
    mine = sorted((t for t in rows if t["r"] is not None and not t["refused"] and start.isoformat() <= t["exit"][:10] <= end.isoformat()),
                  key=lambda t: t["r"])
    return [" | ".join([t["group"], t["symbol"], t["side"], t["signal"][:16], f"{t['r']:+.2f}R", CAUSES[cause(t)], f"best {show(t['best'])}R",
                        f"stop {show(t['stop_pct'])}%", f"volume {show(t['volume'])}x", f"trend {show(t['trend'])}", f"score {show(t['score'], '{:.0f}')}",
                        show(t["regime"])]) for t in mine]


def build(rows: list[dict], start: date, end: date, combined: dict[str, Callable[[dict], bool]] | None = None) -> dict:
    """The ``reasons`` block of a weekly summary."""
    names = sorted({t["group"] for t in rows})
    groups = {k: group([t for t in rows if t["group"] == k], end) for k in names}
    groups = {k: g for k, g in groups.items() if g["n"]}
    both = {}
    for label, keep in (combined or {}).items():
        mine = [t for t in rows if keep(t)]
        if len({t["group"] for t in mine if not t["refused"]}) > 1:           # one setup alone is already in the list
            g = group(mine, end)
            if g["n"]:
                both[label] = g
    return {"min_trades": MIN_TRADES, "min_days": MIN_DAYS, "setups": groups, "combined": both, "ledger": ledger(rows, end),
            "odd_data": odd_data(rows, start, end), "week_trades": week_trades(rows, start, end)}


def any_enough(reasons: dict | None) -> bool:
    r = reasons or {}
    return any(g.get("enough") for part in ("setups", "combined") for g in (r.get(part) or {}).values())


# --- the live journal ------------------------------------------------------------------------------

def _settings(segment: str, setup: str) -> dict:
    """The setup's own numbers in decision_engine.yaml with their real key, so a proposal can name them."""
    from backend.decision.config import get_config
    cfg = get_config()
    inst = cfg.instruments.get(segment)
    extra = (getattr(inst, "model_extra", None) or {}) if inst else {}
    if setup.startswith("sweep_"):
        path, block = f"instruments.{segment}.liquidity_sweep", extra.get("liquidity_sweep") or {}
    elif isinstance(extra.get(setup), dict):
        path, block = f"instruments.{segment}.{setup}", extra[setup]
    elif setup in cfg.strategies:
        path, block = f"strategies.{setup}", cfg.strategies[setup].model_dump()
    elif setup in (segment, segment.removesuffix("s")):
        path, block = f"instruments.{segment}", extra
    else:
        return {}
    return {"path": path, "values": {k: v for k, v in block.items() if isinstance(v, (int, float, str, bool)) and v is not None}}


def live(start: date, end: date, tagger: Callable[[dict], list[str]] | None = None, regime: Callable[[dict], str] | None = None) -> dict:
    """Every trade of the running setups since the journal started; retired ones are left out."""
    from backend.journal.dedupe import dedupe_same_trade
    from backend.journal.store import list_records
    from backend.retire import retired_any_segment_setups, retired_books
    segments, setups = retired_books()
    anywhere = retired_any_segment_setups()
    recs = [r for r in list_records("track_status IN ('closed', 'open') AND signal_date <= ?", (end.isoformat(),), limit=100_000)
            if r["segment"] not in segments and (r["segment"], r["setup"]) not in setups and r["setup"] not in anywhere
            and r.get("exit_reason") != "retired"]
    rows = []
    for r in dedupe_same_trade(recs):
        done = r["track_status"] == "closed"
        stopped = done and r.get("exit_reason") in ("stop", "gap_stop") and (r.get("pnl_r") or 0) < 0
        rows.append(from_journal(r if done else {**r, "pnl_r": None}, regime(r) if regime else None, tagger(r) if tagger and stopped else ()))
    from backend.journal import other_books
    others = [r for r in other_books.load_rows() if r["segment"] in ("option_spreads", "momentum") and r.get("exit_reason") != "retired"]
    rows += [from_other_book(r) for r in others]        # the trend books are in the research review
    out = build(rows, start, end, {
        "Every trade you were told about": lambda t: t["told"],
        "MCX, all running setups": lambda t: t["segment"] == "mcx",
        "Stock futures, all running setups": lambda t: t["segment"] == "stock_futures",
        "Index futures, all running setups": lambda t: t["segment"] == "index_futures"})
    for g in rows_by_group(rows):
        if g[0] in out["setups"] and out["setups"][g[0]].get("enough"):
            s = _settings(*g[1])
            if s:
                out["setups"][g[0]]["settings"] = s
    from backend.review_memory import notes
    for name, day in (notes().get("rules_from") or {}).items():         # 2 Jan 2027: older rules' trades apart
        if name in out["setups"]:
            new = [t["r"] for t in rows if t["group"] == name and not t["refused"] and t["r"] is not None and str(day) <= t["signal"][:10]
                   and t["exit"][:10] <= end.isoformat()]
            out["setups"][name]["todays_rules"] = {"signals_from": str(day), "n": len(new), "avg_r": round(_avg(new), 3) if new else None,
                                                   "total_r": round(sum(new), 2)}
    return out


def rows_by_group(rows: list[dict]) -> list[tuple[str, tuple[str, str]]]:
    return sorted({(t["group"], (t["segment"], t["setup"])) for t in rows})


def safe(fn: Callable[[], dict]) -> dict:
    """The review never fails because of this comparison."""
    import logging
    try:
        return fn()
    except Exception as exc:
        logging.getLogger(__name__).warning("trade reasons unavailable: %s", exc, exc_info=True)
        return {"error": f"{type(exc).__name__}: {exc}"[:200]}


# --- the research books -------------------------------------------------------------------------------

def research(start: date, end: date, latest_backtest: Callable[[str], dict | None] | None = None) -> dict:
    """The enabled research strategies since they went live. A strategy that hasn't got ``MIN_TRADES`` yet also carries
    what stood out in its latest long backtest (``backtest``)."""
    import json
    from backend.db import get_db
    from backend.research import config as rcfg
    from backend.research.journal import list_trades
    from backend.research.registry import all_entries
    settings = rcfg.load().get("strategies") or {}
    on = [k for k, e in all_entries().items() if e["kind"] == "trades" and e["enabled"]]
    rows, seen, once = [], set(), set()
    for key in on:
        for t in list_trades(key, limit=100_000):
            if t.get("exit_reason") == "retired" or t.get("late_days"):
                continue
            row = from_research(t if t["status"] == "closed" else {**t, "pnl_r": None, "exit_ts": None, "exit_date": None})
            rows.append(row)
            same = (row["symbol"], row["side"], row["signal"][:10])
            if not settings.get(key, {}).get("compare_to") and same not in seen:   # one market held by two books = one bet
                seen.add(same)
                once.add(id(row))
    out = build(rows, start, end, {"All research strategies together": lambda t: id(t) in once})
    for key in on:
        g = out["setups"].get(key)
        if (g and g["enough"]) or latest_backtest is None:
            continue
        bt = latest_backtest(key)
        if not bt:
            continue
        with get_db() as conn:
            r = conn.execute("SELECT trades FROM research_backtests WHERE id = ?", (bt["id"],)).fetchone()
        old = [from_research({**t, "strategy": key}) for t in json.loads((r["trades"] if r else None) or "[]") if t.get("status") == "closed"]
        res = analyse(old)
        if res["enough"]:
            out["setups"].setdefault(key, {"n": 0, "days": 0, "enough": False, "this_week": 0})["backtest"] = {"run_id": bt["id"], **res}
    return out


# --- the prompt ------------------------------------------------------------------------------------------

PROMPT = (
    "REASONS (every R after costs, except option_spreads and momentum: before costs) compares every closed trade of the setups that are still running, worked out by the app. 'setups' and "
    "'combined' = one entry per setup / per book: a group with fewer than 30 closed trades this week also holds the trades "
    "of earlier weeks ('from', 'weeks', 'this_week'). 'enough' true = 30 or more trades: review it and give a "
    "suggestion, naming how many trades and weeks are behind it. 'enough' false = say how many trades it has and draw no "
    "conclusion; use 'combined' for what small setups show together. 'bunched' true = the trades fell on fewer than 15 "
    "days, so say the evidence is weaker. 'rule_versions' = the rules changed inside the window, so part of the trades were "
    "made under older rules. 'todays_rules' = only the trades signalled under the rules in force now: say how they did and how few they are, and "
    "judge the current rules by them, not by the older trades. 'won' / 'lost' = how the trades ended, one reason each. 'findings' = trades with a "
    "fact known at entry against the rest: 'clear' true is beyond luck for one comparison (many are made, so it is a "
    "reason to test, not proof), 'same_in_both_halves' false = it did not hold over time. 'refused' = what the rules "
    "kept out: if those did better than the trades taken, say which check to test. 'target_hit_soon_after_stop' = "
    "stops that may be too tight. 'ledger' = the loss reasons of all weeks since the start: say which keep coming back "
    "and whether they are a smaller share of the losses lately. 'odd_data' = numbers that look wrong. 'backtest' (research) = the "
    "same comparison on the strategy's long backtest, for strategies with too few live trades; call it backtest evidence.\n"
)
RULES = (
    "- '## Why trades won' and '## Why trades lost': the reasons, each with its number of trades and average R, from REASONS only. "
    "Never invent a reason; if nothing stands out, say so. Reasons with 'clear' false are 'may be luck'.\n"
    "- '## Possible bugs': every line of 'odd_data' with an example and what to check, or 'none found'.\n"
    "- In '## Proposed experiments' start with 'Fix to test:' and one change against the biggest cause of losses: what to change, "
    "why, and the backtest that would prove it. When no group has enough trades, call it 'a guess, not enough trades yet'. "
    "Never propose going live without that backtest.\n"
)


def prompt_block(reasons: dict | None, cap: int = 40000) -> str:
    """REASONS as JSON; the least useful parts go first when it is too long."""
    import json
    data = json.loads(json.dumps(reasons or {}, default=str))
    lines = data.pop("week_trades", None) or []
    if len(lines) > WEEK_TRADES:                                   # the worst and the best; the middle is counted above
        half = WEEK_TRADES // 2
        lines = [*lines[:half], f"... {len(lines) - 2 * half} more ...", *lines[-half:]]
    text = json.dumps(data, ensure_ascii=False)
    for keep in (4, 2):
        if len(text) <= cap:
            break
        for part in ("setups", "combined"):
            for g in (data.get(part) or {}).values():
                for h in (g, g.get("backtest") or {}):
                    h["findings"] = (h.get("findings") or [])[:keep]
        text = json.dumps(data, ensure_ascii=False)
    from backend.review_memory import fit
    return (f"{PROMPT}REASONS (JSON):\n{fit(data, cap)}\n\n"
            "TRADES CLOSED THIS WEEK (setup | symbol | side | signal | R after costs | how it ended | best move | facts at entry):\n"
            + ("\n".join(lines) or "none") + "\n\n")
