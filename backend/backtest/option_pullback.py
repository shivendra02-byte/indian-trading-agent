"""Backtest of the NIFTY option-buying v2 pullback books (21 Dec 2026).

Part of the ``nifty_options_proxy`` segment (``engine.run_nifty_options``). Every configured
book (``opt_pb_a`` … ``opt_pb_d``, each with and without the time stop) is replayed bar by bar on
the stored NIFTY 5-minute index bars, point in time, with its own day limits (one position,
``max_trades_day``, ``max_losses_in_row``, ``daily_stop_r``).

Each signal gets two results:

* **index R** — the old book's index exit model (``engine._simulate``: limit at the signal
  close for one bar, the book's breakeven/trail, out at ``exit_time``), for every day of
  index history;
* **premium R** — the real measure: the option the live scan would buy (expiry with
  ``min_days_to_expiry`` trading days left, ATM or ``strike_offset`` in the money) priced on
  its recorded 5-minute bars with ``options/option_buy.simulate`` (fill at the next bar's
  open, premium-based 1R and size, every v2 exit, costs). Only days the premium recorder
  stored can be priced (from 4 Dec 2026); the futures VWAP and volume need the recorded
  futures bars (21 Dec 2026 on, plus whatever the live sync holds).

The day limits count the premium result when the trade was priced, else the index result.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Callable

from backend.marketdata.candles import get_candles


def _futures_by_day(underlying: str) -> dict[str, list[dict]]:
    """{day: futures 5-minute bars} — the recorded contract of the day, else the stored
    contract with the most volume that day (live sync of the current futures)."""
    from backend.db import get_db
    from backend.options import premium_recorder
    try:
        recorded = premium_recorder.futures_day_tokens(underlying)
    except Exception:
        recorded = {}
    tokens = set(recorded.values())
    try:
        with get_db() as conn:
            tokens |= {int(r[0]) for r in conn.execute(
                "SELECT instrument_token FROM instruments WHERE segment = 'NFO-FUT' AND name = ?", (underlying,))}
    except Exception:
        pass
    by_token_day: dict[tuple[int, str], list[dict]] = {}
    for tok in tokens:
        try:
            rows = get_candles(tok, "5minute", limit=None)
        except Exception:
            continue
        for b in rows:
            by_token_day.setdefault((tok, b["ts"][:10]), []).append(b)
    out: dict[str, list[dict]] = {}
    days = {d for (_, d) in by_token_day}
    for d in days:
        if d in recorded and (recorded[d], d) in by_token_day:
            out[d] = by_token_day[(recorded[d], d)]
            continue
        best = max((rows for (t, dd), rows in by_token_day.items() if dd == d),
                   key=lambda rows: sum(b.get("volume") or 0 for b in rows))
        out[d] = best
    return out


def run(bars: list[dict], start: date, end: date, oc: dict, simulate_index: Callable, market_blocked: Callable,
        funnel=None, progress: Callable[[str], None] = lambda m: None,
        futures: dict[str, list[dict]] | None = None, price_options: bool = True) -> list[dict]:
    """Trades of every v2 book between ``start`` and ``end``. ``simulate_index(c, path,
    fill_until, day)`` → index outcome; ``market_blocked(day)`` → skip the day (RBI/Budget)."""
    from backend.options import option_buy
    from backend.signals import opt_pullback as op
    from backend.signals.indicators import atr as atr_series
    from backend.signals.indicators import ema
    from backend.signals.orb import mark_exit

    pb = oc["pullback"]
    underlying = oc["underlying"]
    futures = futures if futures is not None else _futures_by_day(underlying)
    fut_history = {d: {b["ts"][11:16]: b["volume"] for b in rows if (b.get("volume") or 0) > 0}
                   for d, rows in futures.items()}
    atrs = atr_series(bars, 14)
    ema5 = ema([b["close"] for b in bars], int(pb["ema_5m"]))
    first, last = op.hm(pb["first_signal"]), op.hm(pb["last_signal"])
    book_names = op.books(pb)
    day_index: dict[str, list[int]] = {}
    for i, b in enumerate(bars):
        day_index.setdefault(b["ts"][:10], []).append(i)
    days = [d for d in sorted(day_index) if start.isoformat() <= d <= end.isoformat()]
    pricer = _Pricer(underlying, oc, pb) if price_options else None
    trades: list[dict] = []
    for n, day in enumerate(days, 1):
        d = date.fromisoformat(day)
        if market_blocked(d):
            if funnel:
                funnel.add("v2_days_skipped_events")
            continue
        fut_today = {b["ts"]: b for b in futures.get(day, [])}
        if funnel:
            funnel.add("v2_days_with_futures" if fut_today else "v2_days_without_futures")
        idx = day_index[day]
        today_trades: dict[str, list[dict]] = {s: [] for s in book_names}
        for i in idx:
            end_t = op.bar_end(bars[i])
            if end_t.time() < first or end_t.time() > last:
                continue
            w0 = max(0, i - 399)
            cands = op.candidates(bars[w0:i + 1], fut_today, fut_history, pb,
                                  atr_values=atrs[w0:i + 1], ema5=ema5[w0:i + 1])
            if funnel:
                funnel.candidates(cands)
            signal_end = end_t.isoformat(timespec="seconds")
            for c in cands:
                if not c.get("valid"):
                    continue
                book = today_trades[c["setup"]]
                state = [{"status": "open" if (t.get("exit_ts") or "9") > c["signal_ts"] and t["status"] == "closed"
                          else t["status"], "r": t.get("premium_r") if t.get("premium_r") is not None else t.get("pnl_r")}
                         for t in book]
                if option_buy.day_block(state, pb):
                    if funnel:
                        funnel.add("v2_blocked_by_day_limits")
                    continue
                path = mark_exit([dict(x) for x in bars[i + 1:idx[-1] + 1]], pb["exit_time"], 5)
                if not path:
                    continue
                outcome = simulate_index(c, path, (end_t + op.BAR).isoformat(timespec="seconds"), d)
                rec = {"symbol": f"{underlying} {c['setup']}", "signal_ts": c["signal_ts"], "setup": c["setup"],
                       "direction": c["direction"], "regime": None, "score": c.get("score"),
                       "decision": "passed", "soft_checks": None, "vol_ratio": c.get("vol_ratio"),
                       "entry": c["entry"], "stop": c["stop"], "target": c["target"], "rr": c.get("rr"),
                       "status": outcome["status"], "exit_reason": outcome.get("exit_reason"),
                       "pnl_r": outcome.get("pnl_r"), "mfe_r": outcome.get("mfe_r"), "mae_r": outcome.get("mae_r"),
                       "exit_ts": outcome.get("exit_ts"), "fill_ts": outcome.get("fill_ts"),
                       "trail_pnl_r": None, "fixed_pnl_r": (outcome.get("fixed") or {}).get("pnl_r"),
                       "data": "5minute", "untested": None, "premium_book": True,
                       "variant": c.get("variant"), "time_stop": c.get("time_stop"),
                       "vwap_source": c.get("vwap_source"), "signal_time": c["signal_ts"][11:16]}
                if pricer:
                    res = pricer.price(c, d, signal_end, [dict(x) for x in bars[i + 1:idx[-1] + 1]],
                                       ema5[i + 1:idx[-1] + 1], fut_today)
                    if res:
                        rec.update(res)
                        if funnel:
                            funnel.add("v2_trades_with_real_premiums")
                        if res.get("premium_exit_ts"):
                            rec["exit_ts_premium"] = res["premium_exit_ts"]
                book.append({"status": "closed" if rec["status"] == "closed" else rec["status"],
                             "exit_ts": rec.get("exit_ts_premium") or rec.get("exit_ts"),
                             "pnl_r": rec.get("pnl_r"), "premium_r": rec.get("premium_r")})
                trades.append(rec)
        if n % 20 == 0:
            progress(f"v2: {n}/{len(days)} days")
    _tag_regime_and_vix(trades)
    for t in trades:
        t["shortlisted"] = True
    return trades


class _Pricer:
    """Prices a v2 signal on the recorded option the live scan would have bought."""

    def __init__(self, underlying: str, oc: dict, pb: dict):
        from backend.options import premium_recorder
        from backend.options.spread_research import settings as research_settings
        from backend.decision.config import get_config
        self.rec = premium_recorder
        self.underlying = underlying
        self.oc = oc
        self.pb = pb
        self.costs = research_settings()["costs"]
        self.capital = get_config().global_.capital
        try:
            self.on = premium_recorder.has_recordings()
        except Exception:
            self.on = False

    def price(self, c: dict, d: date, signal_end: str, after: list[dict], ema_after: list, fut_today: dict) -> dict | None:
        from backend.marketdata.instruments import front_expiry
        from backend.options import option_buy
        if not self.on:
            return None
        expiry = option_buy.pick_expiry(self.rec.recorded_expiries(self.underlying, d), d,
                                        int(self.pb["min_days_to_expiry"]))
        if not expiry:
            return None
        strike = option_buy.strike_for(c["entry"], c["direction"], int(self.oc["strike_step"]),
                                       int(self.pb.get("strike_offset") or 0))
        kind = "CE" if c["direction"] == "long" else "PE"
        contract = self.rec.find_contract(self.underlying, kind, strike, d, expiry=expiry)
        if not contract:
            return None
        day = d.isoformat()
        opt = [b for b in get_candles(int(contract["instrument_token"]), "5minute",
                                      since=datetime.fromisoformat(f"{day}T00:00:00"), limit=None)
               if b["ts"][:10] == day]
        if not opt:
            return None
        idx_by_ts = {b["ts"]: b for b in after}

        def delta_fn(premium: float, at: datetime):
            ts = at.isoformat(timespec="seconds")
            fwd = option_buy.option_forward((idx_by_ts.get(ts) or {}).get("open"), (fut_today.get(ts) or {}).get("open"),
                                            expiry, front_expiry(d).isoformat(), at)
            return option_buy.entry_delta(premium, fwd, strike, kind, expiry, at)

        index_bars = [{**b, "ema": ema_after[k]} for k, b in enumerate(after)]
        res = option_buy.simulate(
            direction=c["direction"], entry=c["entry"], stop=c["stop"], atr=float(c.get("atr") or 0),
            index_bars=index_bars, option_bars=opt, fill_after=signal_end, cfg=self.pb, delta_fn=delta_fn,
            lot_size=int(contract.get("lot_size") or self.oc.get("lot_size") or 65), capital=self.capital,
            time_stop=bool(c.get("time_stop")), costs=self.costs, symbol=self.underlying, strike=strike,
            kind=kind, final=True)
        out = {"option": contract.get("tradingsymbol"), "option_type": kind, "expiry": expiry,
               "dte": option_buy.trading_days_left(d, date.fromisoformat(expiry))}
        if res["status"] == "skipped":
            return {**out, "premium_status": "skipped", "premium_reason": res.get("reason")}
        if res["status"] != "closed":
            return {**out, "premium_status": res["status"], "premium_reason": res.get("reason")}
        return {**out, "premium_status": "closed", "premium_r": res["premium_r_net"],
                "premium_r_gross": res["premium_r_gross"], "cost_r": res["cost_r"],
                "premium_exit_reason": res["exit_reason"], "premium_exit_ts": res["exit_ts"],
                "premium_fill": res["premium_fill"], "premium_exit": res["premium_exit"],
                "premium_move_pct": round(100 * (res["premium_exit"] / res["premium_fill"] - 1), 1),
                "premium_inr": res["pnl_rupees"], "lots": res["lots"], "delta_at_entry": res["delta_at_entry"],
                "iv_at_entry": res["iv_at_entry"], "partial_booked": res.get("partial_booked")}


def _tag_regime_and_vix(trades: list[dict]) -> None:
    """NIFTY's daily regime known at the open and India VIX of the day (context only)."""
    try:
        from backend.signals.market_context import nifty_regime_on
        from backend.options.store import vix_on
    except Exception:
        return
    cache: dict[str, tuple] = {}
    for t in trades:
        day = t["signal_ts"][:10]
        if day not in cache:
            try:
                cache[day] = (nifty_regime_on(day), vix_on(day))
            except Exception:
                cache[day] = (None, None)
        t["regime"], t["vix"] = cache[day]


# --- summary ---------------------------------------------------------------------------------------

def _stats(rows: list[dict]) -> dict:
    if not rows:
        return {"trades": 0}
    rs = [t["premium_r"] for t in rows]
    n = len(rs)
    wins, losses = [r for r in rs if r > 0], [r for r in rs if r <= 0]
    eq = peak = dd = 0.0
    streak = worst = 0
    for r in rs:
        eq += r
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
        streak = streak + 1 if r <= 0 else 0
        worst = max(worst, streak)
    days = {t["signal_ts"][:10] for t in rows}
    months = {t["signal_ts"][:7] for t in rows}
    return {"trades": n, "days": len(days), "win_rate": round(100 * len(wins) / n, 1),
            "avg_net_r": round(sum(rs) / n, 3),
            "avg_gross_r": round(sum(t.get("premium_r_gross") or 0 for t in rows) / n, 3),
            "avg_cost_r": round(sum(t.get("cost_r") or 0 for t in rows) / n, 3),
            "avg_index_r": round(sum(t.get("pnl_r") or 0 for t in rows) / n, 3),
            "profit_factor": round(sum(wins) / -sum(losses), 2) if losses and sum(losses) < 0 else None,
            "avg_win": round(sum(wins) / len(wins), 3) if wins else None,
            "avg_loss": round(sum(losses) / len(losses), 3) if losses else None,
            "total_r": round(sum(rs), 2), "max_drawdown_r": round(dd, 2), "longest_losing_streak": worst,
            "trades_per_month": round(n / len(months), 1) if months else None,
            "rupees": round(sum(t.get("premium_inr") or 0 for t in rows)),
            "evidence": n >= 30 and len(days) >= 15}


def summary(closed: list[dict], split_date: str | None = None) -> dict:
    """Per book: premium-priced trades with every split the spec asks for."""
    v2 = [t for t in closed if t.get("premium_book")]
    priced = [t for t in v2 if t.get("premium_r") is not None]
    vix = sorted(t["vix"] for t in priced if t.get("vix") is not None)
    cuts = (vix[len(vix) // 3], vix[2 * len(vix) // 3]) if len(vix) >= 3 else None

    def vix_band(t):
        if cuts is None or t.get("vix") is None:
            return "?"
        return "low" if t["vix"] < cuts[0] else "high" if t["vix"] >= cuts[1] else "middle"

    def dte_band(t):
        d = t.get("dte")
        return "?" if d is None else "2" if d <= 2 else "3-4" if d <= 4 else "5+"

    def time_band(t):
        hhmm = t.get("signal_time") or t["signal_ts"][11:16]
        return "before 11:00" if hhmm < "11:00" else "11:00-13:00" if hhmm < "13:00" else "after 13:00"

    def split(key) -> dict:
        groups: dict[str, list[dict]] = {}
        for t in rows:
            groups.setdefault(key(t), []).append(t)
        return {k: _stats(v) for k, v in sorted(groups.items())}

    out = {"signals": len(v2), "priced": len(priced),
           "not_priced": {"no recorded option": sum(1 for t in v2 if t.get("premium_status") is None),
                          "size 0": sum(1 for t in v2 if t.get("premium_status") == "skipped"),
                          "other": sum(1 for t in v2 if t.get("premium_status") not in (None, "skipped", "closed"))},
           "vix_terciles": list(cuts) if cuts else None, "books": {}}
    by_book: dict[str, list[dict]] = {}
    for t in priced:
        by_book.setdefault(t["setup"], []).append(t)
    for book, rows in sorted(by_book.items()):
        rows.sort(key=lambda t: t["signal_ts"])
        won_lost = [t for t in rows if (t.get("pnl_r") or 0) > 0 and t["premium_r"] <= 0]
        entry = {"all": _stats(rows),
                 "index_won_option_lost": {"trades": len(won_lost),
                                           "pct": round(100 * len(won_lost) / len(rows), 1)},
                 "by_side": split(lambda t: "CE" if t["direction"] == "long" else "PE"),
                 "by_dte": split(dte_band), "by_entry_time": split(time_band),
                 "by_regime": split(lambda t: t.get("regime") or "?"), "by_vix": split(vix_band),
                 "by_exit": split(lambda t: t.get("premium_exit_reason") or "?")}
        if split_date:
            entry["by_period"] = {"train": _stats([t for t in rows if t["signal_ts"][:10] < split_date]),
                                  "test": _stats([t for t in rows if t["signal_ts"][:10] >= split_date])}
        out["books"][book] = entry
    out["index_only"] = {book: {"trades": len(rows), "avg_index_r": round(sum(t.get("pnl_r") or 0 for t in rows)
                                                                         / len(rows), 3)}
                         for book in sorted({t["setup"] for t in v2})
                         for rows in [[t for t in v2 if t["setup"] == book]]}
    out["note"] = ("Premium R is after costs (slippage, brokerage, STT, exchange, GST, stamp, SEBI) on the "
                   "recorded option the live scan would buy. Only days whose options were recorded "
                   "(from 4 Dec 2026) can be priced; a book needs 30 priced trades on 15 days before its "
                   "numbers mean anything (evidence).")
    return out
