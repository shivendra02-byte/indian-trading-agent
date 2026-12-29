"""Combined trend portfolio (research, asked 15 Dec 2026).

The separate trend books (EWMA 20/250, time-series momentum, 4H trend, Donchian squeeze) trade the
same few markets on their own: on 15 Dec 2026 GOLDM was short twice, NATGASMINI long twice and
CRUDEOILM long in one book and short in another, and one GOLDM lot at a 5 ATR stop risked ~13% of
capital. This book holds **one net position per market** and sizes every market to the same rupee
risk, with caps on total and per-group open risk.

Signal per market, decided on the weekly rebalance day (``rebalance_weekday``, the first session on or
after it) from day t's close, filled at day t+1's open:

* EWMA vote: +1 when EWMA(fast) > EWMA(slow) + ``entry_buffer_atr`` × ATR, −1 mirrored, else 0;
* momentum vote: +1 when the 10×10 time-series momentum signal ≥ ``entry_threshold``, −1 mirrored;
* score = the sum (−2 … +2). |2| = full size, |1| = ``partial_mult`` size (one vote, the other flat),
  0 = flat (both flat, or the two votes disagree — no position, never one long and one short).

A held position is closed at the next open when the rebalance score turns flat or the other way;
a change from full to half (or back) does not resize (no churn). Between rebalances the stop works:
initial ``stop_atr`` × ATR (fixed at entry, this is the trade's 1R), trailing the same distance behind
each close, never loosening; checked on each bar's low/high (gap through → the open). ``target_r``
(null = none) lets winners run as a trend system should.

Sizing (rupees, so markets are comparable): risk budget = ``risk_pct`` % of ``capital`` × the size
tier; lots = floor(budget ÷ one lot's risk at the stop). When that is 0 lots, one lot is still taken if
it risks ≤ ``max_lot_risk_pct`` % of capital, else the market is skipped ("one lot risks X%"). New
entries are ranked by signal strength and skipped when they would take open risk (lots × ₹ to the stop,
0 once the stop is past the entry) above ``max_open_risk_pct`` in total or ``max_group_risk_pct`` in
one group (``groups``: e.g. gold + silver = one bet). Every skip is counted, never silently dropped.

R: ``pnl_r`` is the trade's rupee result after costs ÷ 1% of capital (the book's 1R), so trades of
different sizes add up; ``extra.trade_r`` keeps the price-based R of the trade itself.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Callable

from backend.research import config as rcfg
from backend.research.rolls import Rolls
from backend.research.trend import (_contract_change, _ctx, _excursion, _months_between, ewma, ewma_signal, intrabar_exit,
                                    is_rebalance, signal_series, stretches)
from backend.signals.indicators import atr as wilder_atr

KEY = "trend_portfolio"
GRID_KEYS = ("stop_atr", "max_lot_risk_pct", "max_open_risk_pct", "partial_mult", "capital", "target_r")


def _money(p: dict) -> tuple[float, float]:
    """(capital, 1R in rupees) — the book's own capital may differ from research.yaml's (grid)."""
    capital = float(p.get("capital") or rcfg.load().get("capital", 1_000_000))
    risk_pct = float(p.get("risk_pct") or rcfg.load().get("risk_pct", 1.0))
    return capital, capital * risk_pct / 100


def _prepare(bars: list[dict], p: dict) -> dict:
    """A market's bars and indicators. Every unbroken stretch of the history (``max_gap_days``) is computed
    on its own: ``since`` = bars since the stretch began (the warm-up), ``gap_end`` = the last bar before
    each hole."""
    mom_p = {"blocks": p["blocks"], "block_days": p["block_days"], "vol_span": p["vol_span"]}
    out: dict = {"bars": bars, "dates": [b["ts"][:10] for b in bars], "closes": [b["close"] for b in bars],
                 "fast": [], "slow": [], "atr": [], "mom": [], "since": [], "gap_end": set()}
    for part in stretches(bars, p):
        if out["since"]:
            out["gap_end"].add(len(out["since"]) - 1)
        closes = [b["close"] for b in part]
        out["fast"] += ewma(closes, int(p["fast"]))
        out["slow"] += ewma(closes, int(p["slow"]))
        out["atr"] += wilder_atr(part, int(p["atr_period"]))
        out["mom"] += signal_series(closes, mom_p)
        out["since"] += range(len(part))
    return out


def votes(s: dict, i: int, p: dict) -> tuple[int, int] | None:
    """(EWMA vote, momentum vote) at bar ``i``; None while an indicator is not ready."""
    a, m = s["atr"][i], s["mom"][i]
    if a is None or m is None or s["since"][i] < int(p["slow"]):
        return None
    ew = ewma_signal(s["fast"][i], s["slow"][i], a, float(p["entry_buffer_atr"]))
    thr = float(p["entry_threshold"])
    mo = 1 if m >= thr else -1 if m <= -thr else 0
    return ew, mo


def score_of(v: tuple[int, int] | None) -> int:
    """−2 … +2; 0 when the votes disagree (one long, one short)."""
    if v is None:
        return 0
    ew, mo = v
    if ew and mo and ew != mo:
        return 0
    return ew + mo


def strength(s: dict, i: int, p: dict) -> float:
    """Ranking of competing entries: |EWMA gap| in ATR + |momentum signal|."""
    a = s["atr"][i] or 1.0
    return abs((s["fast"][i] - s["slow"][i]) / a) / 5 + abs(s["mom"][i] or 0)


def group_of_market(symbol: str, p: dict) -> str:
    for name, members in (p.get("groups") or {}).items():
        if symbol in members:
            return name
    return symbol


def _open_risk(pos: dict, price: float) -> float:
    """₹ still at risk: lots × point value × distance from the entry to the stop (0 once it is past)."""
    sign = 1 if pos["direction"] == "long" else -1
    return max(0.0, (pos["entry_price"] - pos["_stop"]) * sign) * pos["_pv"] * pos["lots"]


def _close(pos: dict, price: float, day: str, reason: str, ctx: dict, one_r: float) -> dict:
    sign = 1 if pos["direction"] == "long" else -1
    rolls = _months_between(pos["entry_date"], day)
    cost_pts = (pos["entry_price"] + price) * ctx["cost_bps"] / 1e4 + rolls * price * ctx["roll_bps"] / 1e4
    gross = (price - pos["entry_price"]) * sign - _contract_change(pos, day, ctx)
    rupees = (gross - cost_pts) * pos["_pv"] * pos["lots"]
    pos["extra"].update(trade_r=round((gross - cost_pts) / pos["_risk_pts"], 3), rolls=rolls,
                        cost_rupees=round(cost_pts * pos["_pv"] * pos["lots"], 0))
    pos.update(exit_date=day, exit_price=round(price, 2), exit_reason=reason, status="closed",
               pnl_rupees=round(rupees, 0), pnl_r=round(rupees / one_r, 3))
    return {k: v for k, v in pos.items() if not k.startswith("_")}


def _mark(pos: dict, price: float, day: str, ctx: dict, one_r: float) -> dict:
    sign = 1 if pos["direction"] == "long" else -1
    cost_pts = pos["entry_price"] * ctx["cost_bps"] / 1e4
    net = (price - pos["entry_price"]) * sign - cost_pts - _contract_change(pos, day, ctx)
    rupees = net * pos["_pv"] * pos["lots"]
    pos["extra"].update(last_close=round(price, 2), last_date=day, stop_now=round(pos["_stop"], 2),
                        trade_r=round(net / pos["_risk_pts"], 3))
    pos.update(status="open", exit_date=None, exit_price=None, exit_reason=None,
               pnl_rupees=round(rupees, 0), pnl_r=round(rupees / one_r, 3))
    return {k: v for k, v in pos.items() if not k.startswith("_")}


def size(p: dict, symbol: str, tier: float, risk_pts: float, pv: float | None) -> tuple[int, str | None]:
    """(lots, skip reason). One lot risking more than the budget is still taken up to ``max_lot_risk_pct``."""
    capital, one_r = _money(p)
    if not pv or risk_pts <= 0:
        return 0, "no point value / lot size"
    lot_risk = risk_pts * pv
    lots = int(one_r * tier // lot_risk)
    if lots >= 1:
        return lots, None
    cap = float(p.get("max_lot_risk_pct", 0) or 0)
    if lot_risk <= capital * cap / 100:
        return 1, None
    return 0, f"one lot risks {lot_risk / capital * 100:.1f}% of capital (limit {cap:g}%)"


def simulate(series: dict[str, list[dict]], p: dict, start: str | None = None, end: str | None = None,
             ctx_for: Callable[[str], dict] | None = None) -> tuple[list[dict], dict]:
    """Day-by-day portfolio over every market's daily bars. Returns (trades, report)."""
    ctx_for = ctx_for or (lambda sym: {**_ctx(sym), "rolls": Rolls(sym)})
    capital, one_r = _money(p)
    data = {sym: _prepare(bars, p) for sym, bars in series.items() if bars}
    ctxs = {sym: ctx_for(sym) for sym in data}
    index = {sym: {d: i for i, d in enumerate(s["dates"])} for sym, s in data.items()}
    all_days = sorted({d for s in data.values() for d in s["dates"]})
    k, wd = float(p["stop_atr"]), int(p.get("rebalance_weekday", 4))
    tiers = {2: 1.0, 1: float(p.get("partial_mult", 0.5))}
    target_r = p.get("target_r")
    max_total = capital * float(p.get("max_open_risk_pct", 6)) / 100
    max_group = capital * float(p.get("max_group_risk_pct", 100)) / 100
    pos: dict[str, dict] = {}
    pending_close: dict[str, int] = {}     # symbol → bar index to close at the open
    pending_open: dict[str, dict] = {}     # symbol → order to fill at that bar's open
    trades: list[dict] = []
    skips: Counter = Counter()
    skip_log: list[dict] = []
    funnel: Counter = Counter()

    for day in all_days:
        if end and day > end and not pos and not pending_open:
            break
        # 1. orders, stops and marks on each market's bar of the day
        for sym, s in data.items():
            i = index[sym].get(day)
            if i is None:
                continue
            bar, ctx = s["bars"][i], ctxs[sym]
            if pending_close.get(sym) == i and sym in pos:
                trades.append(_close(pos.pop(sym), bar["open"], day, "signal_change", ctx, one_r))
                pending_close.pop(sym)
            order = pending_open.get(sym)
            if order and order["i"] == i:
                pending_open.pop(sym)
                sign = 1 if order["direction"] == "long" else -1
                entry = bar["open"]
                pos[sym] = {"symbol": sym, "direction": order["direction"], "entry_date": day,
                            "entry_price": round(entry, 2), "stop": round(entry - sign * order["risk_pts"], 2),
                            "target": (round(entry + sign * float(target_r) * order["risk_pts"], 2)
                                       if target_r else None),
                            "lots": order["lots"], "mfe_r": 0.0, "mae_r": 0.0, "extra": order["extra"],
                            "_risk_pts": order["risk_pts"], "_pv": ctx["pv"], "_best": entry,
                            "_stop": entry - sign * order["risk_pts"]}
                funnel["opened"] += 1
            t = pos.get(sym)
            if t is None or s["atr"][i] is None:
                continue
            hit = intrabar_exit(t, bar, t["_stop"])
            if hit:
                trades.append(_close(pos.pop(sym), hit[0], day, hit[1], ctx, one_r))
                pending_close.pop(sym, None)
                continue
            _excursion(t, bar["close"])
            if i in s["gap_end"]:              # no prices for a long time after this bar: out at its close
                trades.append(_close(pos.pop(sym), bar["close"], day, "data_gap", ctx, one_r))
                pending_close.pop(sym, None)
                continue
            if not bar.get("partial"):
                sign = 1 if t["direction"] == "long" else -1
                new = bar["close"] - sign * k * s["atr"][i]
                t["_stop"] = max(t["_stop"], new) if sign > 0 else min(t["_stop"], new)

        # 2. weekly decisions on this day's closes, filled at each market's next open
        if end and day > end:
            continue
        wants = []
        for sym, s in data.items():
            i = index[sym].get(day)
            if i is None or i + 1 >= len(s["dates"]) or s["bars"][i].get("partial") or s["bars"][i + 1].get("partial"):
                continue
            if i in s["gap_end"] or not is_rebalance(s["dates"], i, wd):
                continue
            sc = score_of(votes(s, i, p))
            held = pos.get(sym)
            want_dir = "long" if sc > 0 else "short" if sc < 0 else None
            if held and held["direction"] != want_dir and sym not in pending_close:
                pending_close[sym] = i + 1
            if want_dir is None or (held and held["direction"] == want_dir):
                continue
            if (want_dir == "long" and not p.get("long_enabled", True)) or \
                    (want_dir == "short" and not p.get("short_enabled", True)):
                continue
            entry_day = s["dates"][i + 1]
            if (start and entry_day < start) or (end and entry_day > end):
                continue
            funnel["signals"] += 1
            wants.append((strength(s, i, p), sym, i, want_dir, sc))

        if not wants:
            continue
        price_now = {sym: data[sym]["closes"][index[sym][day]] for sym in pos if day in index[sym]}
        open_total = sum(_open_risk(t, price_now.get(sym, t["entry_price"])) for sym, t in pos.items()
                         if sym not in pending_close)
        by_group: dict[str, float] = defaultdict(float)
        for sym, t in pos.items():
            if sym not in pending_close:
                by_group[group_of_market(sym, p)] += _open_risk(t, price_now.get(sym, t["entry_price"]))
        for _, sym, i, want_dir, sc in sorted(wants, reverse=True):
            s, ctx = data[sym], ctxs[sym]
            risk_pts = k * s["atr"][i]
            tier = tiers[abs(sc)]
            lots, why = size(p, sym, tier, risk_pts, ctx["pv"])
            new_risk = lots * risk_pts * (ctx["pv"] or 0)
            grp = group_of_market(sym, p)
            if not why and open_total + new_risk > max_total + 1e-6:
                why = f"total open risk would be {(open_total + new_risk) / capital * 100:.1f}% (cap {p.get('max_open_risk_pct')}%)"
            if not why and by_group[grp] + new_risk > max_group + 1e-6:
                why = f"{grp} risk would be {(by_group[grp] + new_risk) / capital * 100:.1f}% (cap {p.get('max_group_risk_pct')}%)"
            if why:
                skips[re.sub(r"\d+(\.\d+)?", "N", why)] += 1
                skip_log.append({"date": day, "symbol": sym, "direction": want_dir, "reason": why})
                funnel["skipped"] += 1
                continue
            open_total += new_risk
            by_group[grp] += new_risk
            pending_open[sym] = {"i": i + 1, "direction": want_dir, "risk_pts": risk_pts, "lots": lots,
                                 "extra": {"signal_date": day, "score": sc, "size_tier": tier,
                                           "votes": dict(zip(("ewma", "momentum"), votes(s, i, p))),
                                           "atr": round(s["atr"][i], 2), "group": grp,
                                           "lot_risk_rupees": round(risk_pts * (ctx["pv"] or 0), 0),
                                           "risk_rupees": round(new_risk, 0),
                                           "risk_pct_of_capital": round(new_risk / capital * 100, 2),
                                           "contract": ctx.get("contract")}}

    for sym, t in pos.items():
        s = data[sym]
        trades.append(_mark(t, s["closes"][-1], s["dates"][-1], ctxs[sym], one_r))
    report = {"funnel": dict(funnel), "skips": dict(skips.most_common()), "skip_log": skip_log[-100:],
              "capital": capital, "one_r_rupees": one_r, "markets": sorted(data),
              "lot_risk": lot_risk_table(data, ctxs, p)}
    return trades, report


def lot_risk_table(data: dict, ctxs: dict, p: dict) -> dict:
    """Per market today: one lot's risk at the stop, its % of capital, and the capital at which one
    lot is 1R — which markets this capital can trade at all."""
    capital, one_r = _money(p)
    out = {}
    for sym, s in data.items():
        a, pv = s["atr"][-1], ctxs[sym]["pv"]
        if a is None or not pv:
            out[sym] = {"note": "no ATR or point value"}
            continue
        risk = float(p["stop_atr"]) * a * pv
        out[sym] = {"lot_risk_rupees": round(risk, 0), "pct_of_capital": round(risk / capital * 100, 2),
                    "tradable": risk <= max(one_r, capital * float(p.get("max_lot_risk_pct", 0) or 0) / 100),
                    "capital_for_1r": round(risk * 100 / float(p.get("risk_pct") or rcfg.load().get("risk_pct", 1.0)), -3)}
    return out


def state(series: dict[str, list[dict]], p: dict) -> dict:
    """Each market's votes and score on its last completed bar (nothing stored)."""
    out = {}
    for sym, bars in series.items():
        parts = stretches([b for b in bars if not b.get("partial")], p)
        full = parts[-1] if parts else []
        hole = ({"no_prices": f"{parts[-2][-1]['ts'][:10]} → {full[0]['ts'][:10]}"} if len(parts) > 1 else {})
        if len(full) < int(p["slow"]) + 5:
            out[sym] = {"signal": None, **hole, "reason": f"only {len(full)} daily bars"
                        f"{' since the last hole in the history' if hole else ''} (need {int(p['slow']) + 5}+)"}
            continue
        s = _prepare(full, p)
        v = votes(s, len(full) - 1, p)
        sc = score_of(v)
        out[sym] = {"date": s["dates"][-1], "close": round(s["closes"][-1], 2),
                    "ewma_vote": v[0] if v else None, "momentum_vote": v[1] if v else None, "score": sc,
                    "signal": "long" if sc > 0 else "short" if sc < 0 else "flat",
                    "size": {2: "full", 1: "half"}.get(abs(sc), "—"), "group": group_of_market(sym, p), **hole}
    return out


def by_market(trades: list[dict]) -> dict:
    from backend.research.stats import stats
    return {sym: stats(t for t in trades if t["symbol"] == sym) for sym in sorted({t["symbol"] for t in trades})}


def compare_books(start: str | None, end: str | None, split: str | None = None) -> list[dict]:
    """The combined book next to the separate trend books it replaces, same period, in book R
    (rupees ÷ 1R) where the books record rupees."""
    from backend.research import trend
    from backend.research.stats import stats
    rows = []
    _, one_r = _money(rcfg.strategy(KEY))
    for key in ("trend_ewma", "tsmom", "tsmom_metals"):
        try:
            p = rcfg.strategy(key)
            trades, _ = trend.run_trades(key, p, start, end)
        except Exception as exc:          # a missing book never stops the comparison
            rows.append({"book": key, "error": f"{type(exc).__name__}"})
            continue
        closed = [t for t in trades if t.get("status") == "closed"]
        book = [{**t, "pnl_r": round(float(t["pnl_rupees"]) / one_r, 3)} for t in closed
                if t.get("pnl_rupees") is not None]
        row = {"book": key, "trade_r": stats(closed), "book_r": stats(book),
               "lots_note": "1 lot each (the separate books do not size)"}
        if split:
            row["test_book_r"] = stats(t for t in book if str(t["entry_date"]) >= split)
        rows.append(row)
    return rows


def split_stats(trades: list[dict], split: str | None) -> dict:
    from backend.research.stats import stats
    if not split:
        return {}
    closed = [t for t in trades if t.get("status") == "closed"]
    return {"train": stats(t for t in closed if str(t["entry_date"]) < split),
            "test": stats(t for t in closed if str(t["entry_date"]) >= split)}


