"""The sweep entered after the break of structure, on 2022 - November 2025 prices (asked 1 Jan 2027; backtest only, no
live rule reads this).

In the 2016-2021 test this version was only the comparison for the gap entry, and it made money (78 trades, +0.23R
after costs). It had been picked out after seeing that result, so it is judged here on other prices, unchanged:

  a sweep today's rules take -> within ``sweep_2016.bos_bars`` 1H bars a close beyond the last swing before the sweep ->
  limit at that close, the live stop beyond the sweep (at least 1% away, at most 3 ATR), target 2R, then the live exit

The rules come from ``sweep_2016.stock_trades()``, prices and event days from ``sweep_older``. Today's rules run next to
it for comparison. Dates and the pass bar: ``sweep_bos`` in config/research.yaml, fixed before the first run.

Each break also gets the rupees one lot would risk today (today's lot size and price, the trade's stop in %), because the
live scan drops a trade whose one lot risks more than 1% of the capital. That split is shown, not judged.
"""

from __future__ import annotations

import copy
from datetime import date
from typing import Callable

MAIN, BASE = "sweep_bos", "sweep_bos_now"
NAMES = {MAIN: "Sweep + break of structure", BASE: "Comparison: today's rules"}
_FROM = {"sweep16_bos": MAIN, "sweep16_now": BASE}


def settings() -> dict:
    """The dates and pass bar, with the rule settings of the two tests this one is made of."""
    from backend.backtest import sweep_2016, sweep_older
    from backend.research.config import load
    x = copy.deepcopy(load()["sweep_bos"])
    old = sweep_2016.settings()
    return {**x, **{k: old[k] for k in ("trend_regimes", "bos_bars", "gap_bars")}, "event_days": sweep_older.settings()["event_days"]}


def lot_risk(t: dict, lot_size, price) -> float | None:
    """Rupees one lot would risk today with this trade's stop distance."""
    return round(abs(t["entry"] - t["stop"]) / t["entry"] * price * lot_size) if lot_size and price else None


def stock_trades(stock: dict, hourly: list[dict], daily: list[dict], price: float | None, *args) -> list[dict]:
    """``args``: as ``sweep_2016.stock_trades`` from its rules on."""
    from backend.backtest import sweep_2016
    from backend.decision.config import lots_within_risk
    out = []
    for t in sweep_2016.stock_trades(stock["symbol"], hourly, daily, *args):
        if (setup := _FROM.get(t["setup"])) is None:
            continue
        main, risk = setup == MAIN, lot_risk(t, stock.get("lot_size"), price)
        t.update(setup=setup, book=f"{setup}:{stock['symbol']}", shadow_setup=not main, eligible=main, shortlisted=main,
                 lot_risk_today=risk, lot_fits=lots_within_risk("stock_futures", risk, stock["symbol"])[0] >= 1 if risk else None)
        out.append(t)
    return out


def run(start: date, end: date, symbols: list[dict], nifty: list[dict], progress: Callable[[str], None] = lambda m: None,
        daily_only: bool = False, funnel=None) -> list[dict]:
    """Runner for backtest segment ``sweep_bos``. ``nifty`` (the short stored series) is replaced by the long one."""
    from backend.backtest import sweep_older
    from backend.backtest.batch import COST_KIND
    from backend.backtest.engine import _sweep_settings
    from backend.decision.config import instrument_or_live
    from backend.marketdata.candles import get_candles, last_stored
    from backend.marketdata.instruments import spot_instrument
    from backend.research.config import cost_bps
    from backend.signals import liquidity_sweep
    from backend.signals.regime import label_series
    x, p = settings(), _sweep_settings()
    sweep_older.check_dates(start, end, x)
    if not p or "sweep_range" not in p["setups"]:
        raise RuntimeError("the liquidity sweep is not enabled in this rule set")
    ready = sum(1 for s in symbols if last_stored(s["spot_token"], sweep_older.HOURLY) and last_stored(s["spot_token"], sweep_older.DAILY))
    if not symbols or ready < len(symbols) * sweep_older.settings()["min_ready_share"]:
        raise RuntimeError(f"older prices are ready for only {ready} of {len(symbols)} stocks: press 'Download older 1H prices' first")
    inst = spot_instrument("NIFTY")
    long_nifty = get_candles(inst["instrument_token"], sweep_older.DAILY) if inst else []
    market = ([b["ts"][:10] for b in long_nifty], label_series(long_nifty))
    entry_bars = int((instrument_or_live("stock_futures").model_extra or {}).get("entry_valid_bars", 2))
    rule, bps = liquidity_sweep.exit_rule("stock_futures", p), cost_bps(COST_KIND["sweep_proxy"])

    def note(k: str) -> None:
        if funnel is not None and "fvg" not in k and "fair value gap" not in k:      # the gap version isn't part of this test
            funnel.add(k.replace("bos: ", "after the break: "))
    trades = []
    for n, stock in enumerate(symbols, 1):
        hourly = get_candles(stock["spot_token"], sweep_older.HOURLY)
        daily = [b for b in get_candles(stock["spot_token"], sweep_older.DAILY) if min(b["open"], b["low"], b["close"]) > 0]
        if hourly and daily:
            now = get_candles(stock["spot_token"], "day", limit=1) or daily[-1:]
            trades += stock_trades(stock, hourly, daily, now[0]["close"], p, x, rule, entry_bars, bps, market, note)
        if n % 5 == 0 or n == len(symbols):
            progress(f"sweep after the break of structure: {n}/{len(symbols)} stocks")
    trades.sort(key=lambda t: (t["signal_ts"], t["setup"], t["symbol"]))
    return trades


def summary(trades: list[dict], x: dict | None = None) -> dict:
    """``{groups, checks, verdicts, notes}`` like the other sweep tests (R already after costs)."""
    from backend.backtest.turning_points import _block
    x = x or settings()
    bar, split = x["pass_bar"], x["split"]

    def block(part: list[dict]) -> dict:             # a month of signals counts as one bet: stocks turn together
        return _block(part, 7, bar["luck_z"])
    groups = {}
    for setup, name in NAMES.items():
        mine = [t for t in trades if t["setup"] == setup]
        groups[f"{name} · whole period"] = block(mine)
        groups[f"{name} · before {split}"] = block([t for t in mine if t["signal_ts"][:10] < split])
        groups[f"{name} · from {split}"] = block([t for t in mine if t["signal_ts"][:10] >= split])
    mine = [t for t in trades if t["setup"] == MAIN and t["status"] == "closed" and t.get("pnl_r") is not None]
    for side, label in (("long", "buys"), ("short", "sells")):
        groups[f"{NAMES[MAIN]} · {label}"] = block([t for t in mine if t["direction"] == side])
    fits = [t for t in mine if t.get("lot_fits")]
    groups[f"{NAMES[MAIN]} · one lot fits your risk limit"] = block(fits)
    whole = groups[f"{NAMES[MAIN]} · whole period"]
    halves = [groups[f"{NAMES[MAIN]} · {h} {split}"] for h in ("before", "from")]
    rest = sum(sorted(t["pnl_r"] for t in mine)[:-bar["best_trades"]])
    checks = [{"check": f"At least {bar['min_trades']} trades", "result": str(len(mine)), "ok": len(mine) >= bar["min_trades"]},
              {"check": f"Profit after costs before and from {split}",
               "result": " / ".join(f"{h['avg_r']:+.3f}R" if h["trades"] else "no trades" for h in halves),
               "ok": all((h.get("avg_r") or 0) > 0 for h in halves)},
              {"check": f"Still a profit without its {bar['best_trades']} best trades", "result": f"{rest:+.1f}R", "ok": rest > 0}]
    margin = whole.get("margin_r")
    return {"groups": groups, "checks": checks, "verdicts": {NAMES[MAIN]: all(c["ok"] for c in checks)},
            "notes": [*([f"Luck alone could explain this average ({whole['avg_r']:+.3f}R against ±{margin}), so even a pass would be weak evidence."]
                        if margin is not None and whole["avg_r"] <= margin else []),
                      f"With today's lot sizes and prices, one lot would stay within your risk limit in {len(fits)} of {len(mine)} trades. "
                      "The live scan skips the others.",
                      "A pass means paper trading next, not a live change. This is a single try.",
                      "Today's F&O stocks only: companies that did badly and left the list are missing, which can flatter old results."]}
