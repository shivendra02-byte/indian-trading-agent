"""Replay the MCX hourly scan bar by bar over stored candles (asked 25 Nov 2026; rule sets 1 Dec 2026).

Read-only: uses the stored 1H bars of each MCX mini (the active contract with earlier contracts
stitched in front, ``marketdata/stitch.py``) and its continuous daily bars, writes nothing, sends
nothing. For every completed 1H bar since ``--since`` it runs the scan rules once per rule set:

* ``before`` — the rules as they were on 24 Nov (1H pullback / breakout / range reversal, the
  plain daily regime, breakout stops over 3 ATR rejected);
* ``new`` — the live rules (``config/decision_engine.yaml``);
* any ``config/experiments/*.yaml`` by name, e.g. the MCX regime models of 1 Dec 2026:
  ``mcx_daily_3d`` (live + 3-day time stop), ``mcx_4h`` (4H regime) and ``mcx_4h_daily``
  (4H regime + the daily chart as background). Regime, daily context, sizing, exit and time stop
  come from that rule set through the same code as the live scan (``signals/mcx_engine.py``).

Each signal that passes all rules with a score ≥ the shortlist score is sized like the live scan
(``before``: 1 lot must risk ≤ 1%; others: ``lots_within_risk`` incl. the 3.5% one-lot rule, the
SILVERM cap and the daily-context half risk) and followed on the later 1H bars with that rule
set's MCX exit (limit fill within 2 bars, stop / target / breakeven / trailing stop, time stop when
the rule set has one). One open trade per symbol and rule set, as live. Signals blocked by size,
an open trade or a US data window are followed too, as a separate "blocked" book. The summary
splits results by commodity, session (day 09–17 / US evening 17–close), regime and exit. Not
tested: the bid-ask spread (needs a live quote) and the AI review.

Usage on the server (as the app user, from the app folder):

    sudo -u ita env TRADINGAGENTS_HOME=/opt/ita/data /opt/ita/app/venv/bin/python -m backend.mcx_replay --since 2026-10-01
    ... --rule-set new --rule-set mcx_daily_3d --rule-set mcx_4h --rule-set mcx_4h_daily   (the default)
    ... --symbol SILVERM          one contract only
    ... --rejects                 also count why shorts / longs were rejected
    ... --signals                 list every signal (default: summary only)
"""

from __future__ import annotations

import argparse
import contextlib
import bisect
import re
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta

from backend.backtest.engine import mark_eod
from backend.decision.config import available_rule_sets, exit_rule_for, get_config, lots_within_risk, use_config
from backend.journal.simulate import simulate
from backend.marketdata.candles import get_candles, resample_hours
from backend.marketdata.instruments import active_future
from backend.marketdata.stitch import stitched_hourly
from backend.marketdata.store import MCX_UNDERLYINGS
from backend.signals import events, expansion, liquidity_sweep, mcx_engine, mcx_trend, rsi_extreme, volatility
from backend.signals.fno import (
    breakdown_shorts, exchange_days_after, hourly_quality, last_session_before, mcx_value_per_point, oi_signal,
    risk_per_trade,
)
from backend.signals.regime import current_regime
from backend.signals.selection import add_after_breakeven, second_trade
from backend.signals.setups import apply_blocked_setups, drop_duplicate_levels, evaluate, htf_trend, min_score
from tradingagents.utils.market_calendar import MCX, session_windows

RULE_SETS = ("before", "new")
COMPARE = ("new", "mcx_daily_3d", "mcx_4h", "mcx_4h_daily")   # CLI default (1 Dec 2026)
US_SESSION_FROM = time(17, 0)


def _bar_end(bar: dict) -> datetime:
    start = datetime.fromisoformat(bar["ts"])
    windows = session_windows(MCX, start.date())
    close = max((w[1] for w in windows), default=time(23, 55))
    return min(start + timedelta(hours=1), datetime.combine(start.date(), close))


def _timing_ok(bar: dict, first_min: int, last_min: int) -> bool:
    end = _bar_end(bar)
    windows = session_windows(MCX, end.date())
    if not windows:
        return False
    open_, close = datetime.combine(end.date(), windows[0][0]), datetime.combine(end.date(), windows[-1][1])
    return open_ + timedelta(minutes=first_min) <= end < close - timedelta(minutes=last_min)


def session_of(signal_end: datetime) -> str:
    return "US evening" if signal_end.time() > US_SESSION_FROM else "day"


def _rule_context(rule_set: str):
    """use_config() for an experiment rule set; nothing for before/new (the live config)."""
    if rule_set in RULE_SETS:
        return contextlib.nullcontext()
    sets = available_rule_sets()
    if rule_set not in sets:
        raise ValueError(f"unknown rule set {rule_set!r} (have: before, new, {', '.join(sorted(sets))})")
    return use_config(sets[rule_set])


def candidates_at(rule_set: str, name: str, hourly: list[dict], h2: list[dict], h4: list[dict], daily: list[dict],
                  inst, hourly_long: list[dict] | None = None) -> tuple[list[dict], dict]:
    """The scan's candidates for one bar, like ``fno.run_hourly_scan`` (call inside the rule set's config)."""
    extra = inst.model_extra or {}
    oi = oi_signal(hourly)
    if rule_set == "before":
        regime = current_regime(daily)
        cands = evaluate(hourly, h4, regime["regime"], directions=tuple(inst.directions), is_stock=False, oi=oi,
                         confirmations={"2h": h2}, context={"day": daily}, min_primary_bars=inst.min_primary_bars,
                         stock_regime=current_regime(daily)["regime"], breakdown_shorts=None)
        return cands, regime
    st = mcx_engine.settings(extra)
    regime = mcx_engine.regime_for(st, daily, hourly_long or hourly)
    context = {tf: daily for tf in inst.context_must_not_oppose if tf == "day"}
    cands = evaluate(hourly, h4, regime["regime"], directions=tuple(inst.directions), is_stock=False, oi=oi,
                     confirmations={"2h": h2}, context=context, min_primary_bars=inst.min_primary_bars,
                     stock_regime=current_regime(daily)["regime"], breakdown_shorts=breakdown_shorts("mcx"),
                     book="mcx", htf_label="4h")
    blocks = extra.get("blocked_setups")   # 17 Dec 2026: as the live scan
    apply_blocked_setups(cands, blocks, regime["regime"], name)
    drop_duplicate_levels(cands)   # 16 Dec 2026: as the live scan — the same order from two setups is one trade
    trend_cfg = mcx_trend.config_for(extra)
    if trend_cfg:
        rows = mcx_trend.candidates(hourly, h2, h4, regime, htf_trend(daily) if "day" in context else None,
                                    directions=tuple(inst.directions), oi=oi, cfg=trend_cfg,
                                    min_primary_bars=inst.min_primary_bars)
        apply_blocked_setups(rows, blocks, regime["regime"], name)
        cands += rows
    exp_cfg = expansion.config_for(extra)
    if exp_cfg:   # expansion breakout in an UNSTABLE 4H regime (live, 18 Dec 2026), as the live scan
        rows = expansion.candidates(hourly, exp_cfg, directions=tuple(inst.directions), own_regime=regime["regime"])
        apply_blocked_setups(rows, blocks, regime["regime"], name)
        cands += rows
    mcx_engine.apply_daily_context(cands, st, regime, daily)
    rsi_cfg = rsi_extreme.config_for(extra)
    if rsi_cfg:   # RSI fade (shadow, 6 Dec 2026): after the daily context, which is for the trend setups only
        rows = rsi_extreme.candidates(hourly, daily, rsi_cfg, directions=tuple(inst.directions),
                                      regime=regime["regime"])
        apply_blocked_setups(rows, blocks, regime["regime"], name)
        cands += rows
    sweep_cfg = liquidity_sweep.config_for(extra)
    if sweep_cfg:   # liquidity sweep + reclaim (shadow, 14 Dec 2026), the commodity's own regime for the range fade
        cands += liquidity_sweep.candidates(hourly, daily, sweep_cfg, directions=tuple(inst.directions),
                                            own_regime=regime["regime"], regime=regime["regime"], nse=False)
    return cands, regime


def _strip(reason: str) -> str:
    """Numbers out, so the same rejection groups together (as the backtest funnel does)."""
    return re.sub(r"\d+(\.\d+)?", "#", reason)[:90]


def _load(name: str, today: date):
    fut = active_future(name, segment="MCX-FUT", today=today)
    if not fut:
        return None, None, None, f"{name}: no active contract in the instrument master"
    hourly_all = stitched_hourly(name, fut, limit=6000, max_contracts=6)
    daily_all = get_candles(fut["instrument_token"], "day", limit=2000)
    if not hourly_all:
        return fut, [], daily_all, f"{name}: no stored 1H bars"
    contracts = sorted({b.get("contract") for b in hourly_all if b.get("contract")})
    note = (f"{name} ({fut['tradingsymbol']}): 1H bars {hourly_all[0]['ts'][:10]} → {hourly_all[-1]['ts'][:16]}"
            f" ({', '.join(contracts)}), {len(daily_all)} daily bars")
    return fut, hourly_all, daily_all, note


def replay(since: date, symbols=None, today: date | None = None, rule_sets=RULE_SETS) -> dict:
    today = today or date.today()
    threshold = min_score()
    capital = get_config().global_.capital
    budget = risk_per_trade()
    signals: list[dict] = []
    rejects = {rs: Counter() for rs in rule_sets}
    notes: list[str] = []
    for name in symbols or MCX_UNDERLYINGS:
        fut, hourly_all, daily_all, note = _load(name, today)
        notes.append(note)
        if not hourly_all:
            continue
        expiry = date.fromisoformat(fut["expiry"])
        contract_exit = last_session_before(MCX, expiry, today)
        for rs in rule_sets:
            with _rule_context(rs):
                inst = get_config().instrument("mcx")
                extra = inst.model_extra or {}
                first_min = int(extra.get("no_entry_first_minutes", 15))
                last_min = int(extra.get("no_entry_last_minutes", 30))
                entry_bars = int(extra.get("entry_valid_bars", 2))
                vpp = mcx_value_per_point()
                exit_rule = exit_rule_for("mcx")
                busy_until = {rs: "", f"{rs}:blocked": ""}
                open_until: dict[str, str] = {}   # real exit of the book's latest trade (add-on detection)
                add_on = add_after_breakeven("mcx") and rs != "before"
                second = second_trade("mcx") if rs != "before" else None   # 10 Dec 2026: half-size second trade
                # 9 Dec 2026: own 4H volatility state (last completed 4H bar) + the daily state as market
                vol_on = rs != "before" and volatility.applies("mcx")
                if vol_on:
                    h4_all = resample_hours(hourly_all, MCX, 4)
                    v4, h4_ts = volatility.series(h4_all), [b["ts"] for b in h4_all]
                    vd, d_ts = volatility.series(daily_all), [b["ts"][:10] for b in daily_all]
                for j, bar in enumerate(hourly_all):
                    day = bar["ts"][:10]
                    if day < since.isoformat() or j < 60 or not _timing_ok(bar, first_min, last_min):
                        continue
                    signal_end = _bar_end(bar)
                    blocked, _ = events.mcx_event_block(name, signal_end)
                    hourly = hourly_all[max(0, j - 399):j + 1]
                    problem = hourly_quality(hourly, datetime.fromisoformat(bar["ts"]), MCX, need_oi=True,
                                             min_bars=inst.min_primary_bars)
                    if problem:   # the live scan rejects these bars too (no volume / OI, missing bars)
                        rejects[rs][f"data: {_strip(problem)}"] += 1
                        continue
                    window = hourly_all[max(0, j - 1299):j + 1]
                    h2, h4 = resample_hours(window, MCX, 2)[-300:], resample_hours(window, MCX, 4)[-300:]
                    daily = [d for d in daily_all if d["ts"][:10] < day][-300:]
                    if len(daily) < 200:
                        continue
                    cands, regime = candidates_at(rs, name, hourly, h2, h4, daily, inst, hourly_long=window)
                    off = set((inst.model_extra or {}).get("tracking_off") or ()) if rs != "before" else ()
                    cands = [c for c in cands if c.get("setup") not in off]      # switched off in the scan (29 Dec 2026)
                    if vol_on:
                        i4 = bisect.bisect_right(h4_ts, bar["ts"]) - 2          # the 4H bar before the one forming
                        idd = bisect.bisect_left(d_ts, day) - 1                  # yesterday's daily bar
                        own = v4[i4] if 0 <= i4 < len(v4) else None
                        market = vd[idd] if 0 <= idd < len(vd) else None
                        for c in cands:
                            if c.get("trackable"):
                                volatility.tag(c, own, market)
                    if inst.time_stop and rs != "before":
                        exit_by = min(exchange_days_after(MCX, date.fromisoformat(day) - timedelta(days=1),
                                                          inst.hold_trading_days)[-1], contract_exit)
                    else:
                        exit_by = contract_exit
                    for c in cands:
                        if not (c.get("valid") and c.get("trackable")):
                            if c.get("direction") and c.get("reject_reason"):
                                rejects[rs][f"{c['direction']} {c['setup']}: {_strip(c['reject_reason'])}"] += 1
                            continue
                        if c["score"] < threshold and not get_config().global_.is_shadow("mcx", c["setup"], rules_only=True):
                            rejects[rs][f"{c['direction']} {c['setup']}: score {c['score']} < {threshold}"] += 1
                            continue
                        reg = regime["regime"] + (f"/{regime['trend']}" if regime.get("trend") else "")
                        # shadow setups (RSI fade) keep their own book per setup, like live, where they
                        # never block or are blocked by the live MCX setups (6 Dec 2026)
                        shadow = get_config().global_.is_shadow("mcx", c["setup"], rules_only=True)
                        key = f"{rs}:shadow:{c['setup']}" if shadow else rs
                        c_exit = exit_by
                        if c.get("max_hold_trading_days"):
                            c_exit = min(exit_by, exchange_days_after(MCX, date.fromisoformat(day) - timedelta(days=1),
                                                                      int(c["max_hold_trading_days"]))[-1])
                        row = {"rule_set": rs, "symbol": name, "signal_ts": bar["ts"][:16], "setup": c["setup"],
                               "direction": c["direction"], "regime": reg, "session": session_of(signal_end),
                               "regime_timeframe": regime.get("timeframe", "day"), "entry": c["entry"],
                               "stop": c["stop"], "target": c["target"], "rr": c["rr"], "stop_atr": c.get("stop_atr"),
                               "score": c["score"], "stop_type": c.get("stop_type"),
                               "daily_context": c.get("daily_context"), "shadow": shadow,
                               **({"size_mult": volatility.combined_size_mult(c), "vol": (c.get("vol") or {}).get("own"),
                                   "vol_market": (c.get("vol") or {}).get("market")} if c.get("vol") else {})}
                        lot_risk = c["risk_per_unit"] * vpp[name]
                        row["lot_risk"] = round(lot_risk)
                        row["vol_ratio"] = c.get("vol_ratio")   # 21 Dec 2026: same-hour volume ÷ its average
                        cap_note = None
                        is_second = False
                        if rs == "before":
                            lots = int(budget // lot_risk) if lot_risk else 0
                        else:
                            lots, cap_note = lots_within_risk("mcx", lot_risk / (volatility.combined_size_mult(c) or 1.0),
                                                              name)
                        if blocked:
                            why = "event window (US data)"
                        elif lots < 1 and cap_note and "cap for" in cap_note:
                            why = cap_note
                        elif lots < 1:
                            why = f"1 lot risks ₹{lot_risk:,.0f} ({100 * lot_risk / capital:.1f}%)" + \
                                  (" with half risk (daily trend against)" if c.get("context_risk_mult") else "")
                        elif bar["ts"] < busy_until.get(key, ""):
                            why = "open trade on this symbol"
                            if second and not shadow and bar["ts"] >= busy_until.get(f"{key}:second", ""):
                                mult = (volatility.combined_size_mult(c) or 1.0) * second["size_mult"]
                                half = lots_within_risk("mcx", lot_risk / mult, name)[0]
                                if half >= 1:
                                    why, lots, is_second = None, half, True
                                    row["size_mult"] = round(mult, 3)
                                    row["second_trade"] = True
                                    row["second_size_mult"] = second["size_mult"]
                                else:
                                    why = "open trade on this symbol (half size under one lot)"
                        else:
                            why = None
                        book = (f"{key}:second" if is_second else key) if why is None else f"{key}:blocked"
                        if why and bar["ts"] < busy_until.get(book, ""):
                            row["result"] = f"{why} · (blocked book already in a trade)"
                            signals.append(row)
                            continue
                        fill_until = (signal_end + timedelta(hours=entry_bars)).isoformat(timespec="seconds")
                        path = [b for b in hourly_all[j + 1:] if b["ts"][:10] <= c_exit.isoformat()]
                        out = simulate(direction=c["direction"], entry=c["entry"], stop=c["stop"], target=c["target"],
                                       atr=c.get("atr"), bars=mark_eod(path), fill_until=fill_until,
                                       time_stop_date=c_exit.isoformat(), exit_rule=exit_rule)
                        status = out.get("status")
                        is_add_on = why is None and bar["ts"] < open_until.get(book, "")
                        if status == "closed":
                            outcome = f"{out.get('exit_reason')} {out.get('pnl_r'):+.2f}R at {str(out.get('exit_ts'))[:16]}"
                            busy_until[book] = str(out.get("exit_ts"))
                        elif status == "open":
                            outcome = "still open"
                            busy_until[book] = "9999"
                        if status in ("closed", "open"):
                            open_until[book] = max(open_until.get(book, ""), busy_until[book])
                            # 7 Dec 2026: the symbol is free again once this trade's stop is at breakeven
                            if add_on and out.get("risk_free_ts") and why is None:
                                busy_until[book] = min(busy_until[book], str(out["risk_free_ts"]))
                        else:
                            outcome = status + (f" ({out.get('reason')})" if out.get("reason") else "")
                        filled = status in ("closed", "open")
                        if why is None:
                            row.update(lots=max(1, lots), result=outcome + (" · add-on" if is_add_on else "")
                                       + (" · second trade, half size" if is_second else ""),
                                       taken=filled, pnl_r=out.get("pnl_r"), add_on=is_add_on,
                                       exit_reason=out.get("exit_reason"), exit_ts=out.get("exit_ts"),
                                       mfe_r=out.get("mfe_r"), mae_r=out.get("mae_r"))
                        else:
                            row.update(result=f"BLOCKED: {why} · would have been: {outcome}", blocked_taken=filled,
                                       blocked_r=out.get("pnl_r"))
                        signals.append(row)
    return {"signals": signals, "rejects": rejects, "notes": notes, "rule_sets": list(rule_sets)}


def stats(rs: list[float]) -> dict:
    wins, losses = [r for r in rs if r > 0], [r for r in rs if r <= 0]
    gross_loss = -sum(losses)
    return {"n": len(rs), "total_r": round(sum(rs), 2), "avg_r": round(sum(rs) / len(rs), 3) if rs else None,
            "win_pct": round(100 * len(wins) / len(rs)) if rs else None,
            "pf": round(sum(wins) / gross_loss, 2) if gross_loss > 0 else None}


VOLUME_BANDS = (1.5, 2.0, 3.0)


def volume_band(ratio) -> str:
    """``vol <1.5x`` / ``vol 1.5-2x`` / ``vol 2-3x`` / ``vol >=3x``; ``vol n/a`` when not measured."""
    if ratio is None:
        return "vol n/a"
    lo = None
    for edge in VOLUME_BANDS:
        if ratio < edge:
            return f"vol <{edge:g}x" if lo is None else f"vol {lo:g}-{edge:g}x"
        lo = edge
    return f"vol >={lo:g}x"


def summary(res: dict) -> dict:
    """Per rule set: closed traded signals overall and by symbol / session / regime / exit, plus hold hours."""
    out = {}
    for rs in res.get("rule_sets") or RULE_SETS:
        all_rows = [r for r in res["signals"] if r["rule_set"] == rs]
        rows = [r for r in all_rows if not r.get("shadow")]   # the live MCX book; shadow setups listed below
        closed = [r for r in rows if r.get("taken") and r.get("pnl_r") is not None]
        shadow: dict[str, list[float]] = defaultdict(list)
        for r in all_rows:
            if r.get("shadow") and r.get("taken") and r.get("pnl_r") is not None:
                shadow[r["setup"]].append(r["pnl_r"])
        groups: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
        for r in closed:
            for key in ("symbol", "session", "regime", "exit_reason"):
                groups[key][str(r.get(key))].append(r["pnl_r"])
        holds = [(datetime.fromisoformat(str(r["exit_ts"])[:19]) - datetime.fromisoformat(r["signal_ts"])).total_seconds() / 3600
                 for r in closed if r.get("exit_ts")]
        blocked = [r["blocked_r"] for r in rows if r.get("blocked_taken") and r.get("blocked_r") is not None]
        add_ons = [r["pnl_r"] for r in closed if r.get("add_on")]
        sized = ([r["pnl_r"] * float(r.get("size_mult") or 1.0) for r in closed]
                 if any(r.get("size_mult") is not None for r in closed) else [])
        seconds = [r["pnl_r"] for r in closed if r.get("second_trade")]
        for r in closed:          # 21 Dec 2026: does a higher volume minimum help? (the 2.0x question)
            groups["volume"][f"{r['setup']} {volume_band(r.get('vol_ratio'))}"].append(r["pnl_r"])
        for r in closed:
            if r.get("vol"):
                groups["vol_state"][f"own {r['vol']} | daily {r.get('vol_market') or '?'}"].append(r["pnl_r"])
        out[rs] = {"valid_signals": len(rows), "traded": len([r for r in rows if r.get("taken")]),
                   "closed": stats([r["pnl_r"] for r in closed]),
                   **({"closed_sized": stats(sized)} if sized else {}),
                   "avg_hold_hours": round(sum(holds) / len(holds), 1) if holds else None,
                   "blocked": stats(blocked), "add_ons": stats(add_ons), "second_trades": stats(seconds),
                   "shadow_by_setup": {k: stats(v) for k, v in sorted(shadow.items())},
                   **{f"by_{k}": {g: stats(v) for g, v in sorted(groups[k].items())} for k in
                      ("symbol", "session", "regime", "exit_reason", "vol_state", "volume")}}
    return out


def _fmt(s: dict) -> str:
    if not s["n"]:
        return "0 trades"
    pf = f" PF {s['pf']}" if s["pf"] is not None else ""
    return f"{s['n']} trades {s['total_r']:+.2f}R (avg {s['avg_r']:+.2f}R, win {s['win_pct']}%{pf})"


def _print(res: dict, show_rejects: bool, show_signals: bool = False) -> None:
    for n in res["notes"]:
        print(n)
    summ = summary(res)
    for rs in res.get("rule_sets") or RULE_SETS:
        s = summ[rs]
        print(f"\n=== {rs}: {s['valid_signals']} valid signals, {s['traded']} would have alerted/traded · closed: "
              f"{_fmt(s['closed'])} · avg hold {s['avg_hold_hours']} h ===")
        print(f"    blocked signals followed anyway: {_fmt(s['blocked'])}")
        print(f"    of the trades, add-ons after breakeven: {_fmt(s['add_ons'])}")
        print(f"    of the trades, half-size second trades (R before the 0.5x): {_fmt(s['second_trades'])}")
        if s.get("closed_sized"):
            print(f"    sized (R x size multiplier: volatility state, half-size second trades): {_fmt(s['closed_sized'])}")
        for key in ("symbol", "session", "regime", "exit_reason", "vol_state", "volume"):
            for g, st in s[f"by_{key}"].items():
                print(f"    {key:<11} {g:<22} {_fmt(st)}")
        if show_signals:
            for r in (r for r in res["signals"] if r["rule_set"] == rs):
                print(f"{r['signal_ts']} {r['symbol']:<10} {r['direction']:<5} {r['setup']:<10} {r['regime']:<16} "
                      f"{r['session']:<10} entry {r['entry']} stop {r['stop']} ({r['stop_atr']} ATR) target {r['target']} "
                      f"RR {r['rr']} score {r['score']} vol {r.get('vol_ratio') if r.get('vol_ratio') is not None else 'n/a'}x | lot risk ₹{r['lot_risk']:,} | {r['result']}"
                      + (f" | {r['daily_context']}" if r.get("daily_context") else ""))
        if show_rejects:
            print(f"--- {rs}: most common rejections ---")
            for reason, n in res["rejects"][rs].most_common(15):
                print(f"{n:5d}  {reason}")


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--since", default=(date.today() - timedelta(days=45)).isoformat())
    p.add_argument("--symbol", action="append", help="GOLDM / SILVERM / CRUDEOILM / NATGASMINI / ZINCMINI (repeatable)")
    p.add_argument("--rule-set", action="append", dest="rule_sets",
                   help="before / new / an experiment name (repeatable; default: " + ", ".join(COMPARE) + ")")
    p.add_argument("--rejects", action="store_true")
    p.add_argument("--signals", action="store_true", help="list every signal")
    a = p.parse_args(argv)
    res = replay(date.fromisoformat(a.since), a.symbol, rule_sets=tuple(a.rule_sets or COMPARE))
    _print(res, a.rejects, a.signals)


if __name__ == "__main__":
    main()
