"""Every research strategy, with how to run it live (evening, shadow) and in a backtest.

``live_after``: which evening run updates it — "nse" after the NSE daily scans (15:45+),
"mcx" after the MCX daily bars are complete (after the evening close), "both" = each time.
"""

from __future__ import annotations

from datetime import date
from typing import Callable

from backend.research import config as rcfg

LIMITS_FUTURES = [
    "MCX: Kite's continuous daily series joins each contract to the next at expiry. Since 28 Dec 2026 the price jump "
    "at each change is taken out of a trade's result: measured from both contracts where their hourly bars are stored "
    "(from Dec 2026), before that an estimate for gold and silver (0.45% a month) and nothing for crude and natural "
    "gas. Signals and stops still read the joined series, so older results stay approximate.",
    "NIFTY/BANKNIFTY: traded on the index's own daily bars (spot); the futures premium is an estimate (0.4% a month, "
    "taken from buys and added to sells), plus a roll cost each month.",
    "Daily trend books: holes in the price history longer than max_gap_days (a contract that wasn't "
    "traded) are never traded across: the trade closes at the last price before the hole (data_gap) and the rule "
    "warms up again.",
    "Fills at the next day's open; no slippage beyond the cost model; lot sizes are today's.",
]


LIMITS_MICRO = [
    "Signals and prices are the GOLDM / SILVERM continuous daily series, a stand-in for GOLDPETAL / SILVERMIC: "
    "the same metal at the same rupee price per unit; the micro contracts trade thinner, so their spread is wider.",
    "Lots = 1% of capital ÷ one micro lot's risk at the stop; when one lot risks more, 1 lot up to 2% of capital, "
    "else the trade is skipped.",
    "Fills at the next day's open; MCX costs and one roll a month from research.yaml (a model). Minimum brokerage "
    "per order is not modelled and weighs more on small micro orders.",
]


def _trend(key: str, limits: list[str] | None = None) -> dict:
    from backend.research import trend
    return {
        "key": key, "page": "trend", "kind": "trades", "live_after": "both", "hourly": True,
        "live": lambda today=None, group=None: trend.live(key, today, group),
        "backtest": lambda params, progress=None: trend.backtest(key, params, progress),
        "status": lambda: trend.status(key),
        "limitations": limits or LIMITS_FUTURES,
    }


def _entries() -> dict[str, dict]:
    out = {"trend_ewma": _trend("trend_ewma"), "tsmom": _trend("tsmom"), "tsmom_metals": _trend("tsmom_metals"),
           "donchian_squeeze": _trend("donchian_squeeze"), "trend_portfolio": _trend("trend_portfolio"),
           "ewma_micro": _trend("ewma_micro", LIMITS_MICRO), "ewma_long": _trend("ewma_long"),
           "ewma_both": _trend("ewma_both"),
           "ewma_base_metals": _trend("ewma_base_metals"), "tsmom_metals_stop3": _trend("tsmom_metals_stop3")}
    try:
        from backend.research import intraday
        for key in intraday.HOURLY_KEYS:
            out[key] = intraday.entry(key)
    except ImportError:
        pass
    try:
        from backend.research import classic_1h
        for key in classic_1h.KEYS:
            out[key] = classic_1h.entry(key)
    except ImportError:
        pass
    try:
        from backend.research import breakout_study
        out["breakout_study"] = breakout_study.entry()
    except ImportError:
        pass
    try:
        from backend.research import forum_rules
        out["forum_rules"] = forum_rules.entry()
    except ImportError:
        pass
    try:
        from backend.research import pairs
        out["pairs_stocks"] = pairs.entry("pairs_stocks")
        out["pairs_metals"] = pairs.entry("pairs_metals")
    except ImportError:
        pass
    try:
        from backend.research import cash_momentum
        out["cash_momentum"] = cash_momentum.entry()
    except ImportError:
        pass
    try:
        from backend.research import risk_switch
        out["risk_switch"] = risk_switch.entry()
    except ImportError:
        pass
    return out


def all_entries() -> dict[str, dict]:
    entries = _entries()
    strategies = rcfg.load().get("strategies") or {}
    for key, e in entries.items():
        s = strategies.get(key) or {}
        e["label"] = s.get("label", key)
        e["enabled"] = bool(s.get("enabled", False))
    return entries


def get(key: str) -> dict:
    entries = all_entries()
    if key not in entries:
        raise KeyError(f"unknown research strategy {key}")
    return entries[key]


def run_live(group: str, today: date | None = None, runner: Callable | None = None) -> dict:
    """Evening run of every enabled strategy for ``group`` ("nse" / "mcx"). Never raises."""
    from backend.research.journal import log_run
    from backend.system_state import is_paused
    if is_paused():
        return {"status": "skipped", "reason": "paused"}
    from backend.retire import close_retired_research
    try:
        close_retired_research()       # 11 Dec 2026: open trades of retired books are closed
    except Exception:                  # never stops the run
        pass
    results = {}
    for key, e in all_entries().items():
        if not e["enabled"] or e["live_after"] not in (group, "both"):
            continue
        try:
            res = (runner or (lambda entry: entry["live"](today)))(e)
            res = {k: v for k, v in res.items() if k != "states"}
            log_run(key, res.get("status", "ok"), res)
        except Exception as exc:   # one strategy failing never stops the others
            res = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:200]}
            log_run(key, "error", res)
        results[key] = res
    return {"status": "ok", "strategies": results}


def run_hourly(group: str, runner: Callable | None = None) -> dict:
    """Live market (asked 27 Nov 2026): after each completed 1H bar of ``group``'s exchange, re-run the
    hourly strategies and the daily trend books (with today's partial bar, so stops and targets are hit
    during the session). Never raises."""
    from backend.research.journal import log_run
    from backend.system_state import is_paused
    if is_paused():
        return {"status": "skipped", "reason": "paused"}
    from backend.retire import close_retired_research
    try:
        close_retired_research()       # 11 Dec 2026: open trades of retired books are closed
    except Exception:                  # never stops the run
        pass
    results = {}
    for key, e in all_entries().items():
        if not e["enabled"] or not e.get("hourly"):
            continue
        try:
            res = (runner or (lambda entry: entry["live"](None, group)))(e)
            res = {k: v for k, v in res.items() if k != "states"}
            log_run(key, res.get("status", "ok"), {**res, "run": f"hourly:{group}"})
        except Exception as exc:   # one strategy failing never stops the others
            res = {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:200]}
            log_run(key, "error", res)
        results[key] = res
    return {"status": "ok", "strategies": results}
