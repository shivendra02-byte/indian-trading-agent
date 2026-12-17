"""Run one strategy with a list of changes and return plain trade rows (R after costs).

Row: symbol, setup, direction, date (entry / signal day), exit_date, pnl_r, first (False for an add-on or
second trade on a position that is already open). Live settings are never written: a change is applied to a
temporary copy of the rules (decision engine) or to the settings dict in memory (research strategies).
"""

from __future__ import annotations

import contextlib
import os
import tempfile
from datetime import date
from pathlib import Path
from typing import Callable

import yaml

from backend import tuned
from backend.autotune import spec as S
from backend.decision import config as dconf

Progress = Callable[[str], None]


@contextlib.contextmanager
def rules(changes: dict):
    """The live rules (with every approved change) plus ``changes``, as a temporary rule set."""
    raw = yaml.safe_load(Path(dconf.config_path()).read_text())
    if dconf._tuned_stamp(dconf.config_path()) is not None:
        for e in tuned.entries("decision_engine"):
            raw = tuned.apply(raw, e["set"])
    fd, path = tempfile.mkstemp(prefix="autotune-", suffix=".yaml")
    try:
        with os.fdopen(fd, "w") as f:
            yaml.safe_dump(tuned.apply(raw, changes), f, sort_keys=False, allow_unicode=True)
        with dconf.use_config(path):
            yield
    finally:
        os.unlink(path)


def _row(symbol, setup, direction, day, exit_day, r, first=True) -> dict:
    return {"symbol": symbol, "setup": setup, "direction": direction, "date": str(day)[:10],
            "exit_date": str(exit_day or day)[:10], "pnl_r": round(float(r), 4), "first": bool(first)}


def run(key: str, changes: list[dict], start: date, end: date, progress: Progress = lambda m: None) -> list[list[dict] | Exception]:
    """Trades for every change in ``changes`` ({} = the live rules), in order. One failing version is
    returned as its exception and never stops the others."""
    fn = {"trend": _trend, "momentum": _momentum, "spreads": _spreads, "mcx": _mcx, "proxy": _proxy}[S.STRATEGIES[key]["kind"]]
    return fn(key, changes, start, end, progress)


def _each(changes, progress, one) -> list:
    out = []
    for n, ch in enumerate(changes, 1):
        progress(f"version {n}/{len(changes)}")
        try:
            out.append(one(ch))
        except Exception as exc:
            out.append(exc)
    return out


def _trend(key, changes, start, end, progress):
    from backend.research import config as rcfg, trend
    base = rcfg.strategy(S.STRATEGIES[key]["research_key"])
    cache: dict = {}

    def bars(sym):
        if sym not in cache:
            cache[sym] = trend.daily_bars(sym)
        return cache[sym]

    def one(ch):
        trades, states = trend.run_trades(S.STRATEGIES[key]["research_key"], {**base, **ch}, start.isoformat(),
                                          end.isoformat(), bars_for=bars)
        if not trades and all((s or {}).get("note") or not bars(sym) for sym, s in states.items()):
            raise RuntimeError("no daily history stored; use 'Download research history' first")
        return [_row(t["symbol"], key, t["direction"], t["entry_date"], t["exit_date"], t["pnl_r"])
                for t in trades if t["status"] == "closed"]
    return _each(changes, progress, one)


def _momentum(key, changes, start, end, progress):
    from backend.backtest.batch import cost_r
    from backend.marketdata.candles import get_candles
    from backend.marketdata.instruments import fno_universe, spot_instrument
    from backend.momentum import backtest as mb
    from backend.momentum.book import settings
    from backend.research.config import cost_bps
    nifty = spot_instrument("NIFTY")
    nifty_bars = get_candles(nifty["instrument_token"], "day", limit=5000) if nifty else []
    universe = [u for u in fno_universe(date.today()) if u.get("spot_token")]
    if not nifty_bars or not universe:
        raise RuntimeError("no stock history stored; use 'Download history' first")
    bps = cost_bps("stock_futures")

    def one(ch):
        with rules(S.overrides(key, ch)):
            cfg = settings()
        sides = tuple(s for s in ("long", "short") if cfg.get(f"{s}_enabled")) or ("long",)
        res = mb.run(start, end, universe, nifty_bars, lambda u: get_candles(u["spot_token"], "day", limit=5000),
                     lambda u: get_candles(u["spot_token"], "60minute", limit=20000), cfg=cfg, sides=sides,
                     progress=progress)
        if res.get("status") != "ok":
            raise RuntimeError(res.get("reason") or "momentum backtest failed")
        return [_row(t["symbol"], "momentum", t["side"], t["entry_date"], t["exit_date"],
                     t["pnl_r"] - (cost_r(t["entry"], t.get("stop"), bps) or 0))
                for t in res["trades"] if t["exit_reason"] != "open_at_end"]
    return _each(changes, progress, one)


def _spreads(key, changes, start, end, progress):
    from backend.options import mtf_backtest, spreads
    trend_only = bool(S.STRATEGIES[key].get("trend_only"))

    def one(ch):
        with rules(S.overrides(key, ch)):
            intra = spreads.settings()["intraday"]
            var = {"name": "auto-tune", "pullback_touch_atr": intra["pullback_touch_atr"],
                   "pullback_bars": intra["pullback_bars"], **({"trend_only": True} if trend_only else {})}
            res = mtf_backtest.run(start, end, [var], progress=progress, full_trades=True)
        trades = res["variants"][0]["trades"]
        if trend_only:
            trades = [t for t in trades if t["strategy"] in ("bull_put", "bear_call")]
        return [_row(t["symbol"], t["strategy"], t.get("direction"), t["signal_date"], t["exit_date"], t["pnl_r"])
                for t in trades if t.get("pnl_r") is not None]
    return _each(changes, progress, one)


def _mcx(key, changes, start, end, progress):
    from backend.backtest.batch import cost_r
    from backend.mcx_replay import replay
    from backend.research.config import cost_bps
    live = dconf.exit_rule_for("mcx")
    bps = cost_bps("mcx")

    def one(ch):
        with rules(S.overrides(key, ch, live)):
            res = replay(start, rule_sets=("new",))
        rows = []
        for s in res["signals"]:
            if s.get("shadow") or not s.get("taken") or s.get("pnl_r") is None or str(s["signal_ts"])[:10] > end.isoformat():
                continue
            mult = float(s.get("second_size_mult") or 1.0)
            net = (s["pnl_r"] - (cost_r(s["entry"], s["stop"], bps) or 0)) * mult
            rows.append(_row(s["symbol"], s["setup"], s["direction"], s["signal_ts"], s.get("exit_ts"), net,
                             first=not (s.get("add_on") or s.get("second_trade"))))
        return rows
    return _each(changes, progress, one)


def _proxy(key, changes, start, end, progress):
    """Stock-futures 1H setups: all versions that only change the exit are followed in one pass over the bars
    (the pass over every F&O stock is the slow part); a version that changes the entry needs its own pass."""
    from backend.backtest import engine
    spec = S.STRATEGIES[key]
    live = dconf.exit_rule_for("stock_futures")
    base = {f"{spec['block']}.{k}": v for k, v in (spec.get("base") or {}).items()}
    exit_only = {n: S.exit_rule(ch, live) for n, ch in enumerate(changes) if ch and all(k.startswith("exit.") for k in ch)}
    out: list = [None] * len(changes)

    def one_pass(changes_: dict, variants: dict) -> tuple[list[dict], int]:
        with engine._run_lock, rules({**base, **changes_}):
            from backend.marketdata.candles import get_candles
            from backend.marketdata.instruments import fno_universe, spot_instrument
            inst = spot_instrument("NIFTY")
            nifty = get_candles(inst["instrument_token"], "day", limit=5000) if inst else []
            symbols = [s for s in fno_universe() if s.get("spot_token")]
            if len(nifty) < 300 or not symbols:
                raise RuntimeError("not enough stock history stored; use 'Download history' first")
            runner = {"stock_futures_proxy": engine.run_futures_proxy, "sweep_proxy": engine.run_sweep}[spec["segment"]]
            full = {name: dconf.ExitCfg(**r).model_dump() for name, r in variants.items()}
            token = engine.EXIT_VARIANTS.set(full)
            try:
                trades = runner(start, end, symbols, nifty, progress)
            finally:
                engine.EXIT_VARIANTS.reset(token)
            per_scan = engine.RSI_FADE_PER_SCAN if spec["segment"] == "sweep_proxy" \
                else dconf.get_config().instrument("stock_futures").shortlist_per_scan
            return trades, per_scan

    def rows(trades: list[dict], per_scan: int, variant=None) -> list[dict]:
        kept = []
        for t in trades:
            if t.get("shadow_setup") or t["setup"] in (spec.get("exclude_setups") or ()):
                continue
            if spec.get("only_setups") and t["setup"] not in spec["only_setups"]:
                continue
            kept.append({**t, **(t["alt"][variant] if variant is not None else {})})
        engine.apply_position_books(kept, per_scan)
        from backend.backtest.batch import cost_r
        from backend.research.config import cost_bps
        bps = cost_bps("stock_futures")
        return [_row(t["symbol"], t["setup"], t["direction"], t["signal_ts"], t["exit_ts"],
                     t["pnl_r"] - (cost_r(t["entry"], t["stop"], bps) or 0))
                for t in kept if t["status"] == "closed" and t.get("shortlisted")]

    first = 1 if exit_only or any(not ch for ch in changes) else 0
    passes = first + sum(1 for n, ch in enumerate(changes) if ch and n not in exit_only)
    trades, per_scan = [], 0
    if first:
        progress(f"pass 1/{passes}")
        trades, per_scan = one_pass({}, exit_only)
    for n, ch in enumerate(changes):
        if not ch:
            out[n] = rows(trades, per_scan)
        elif n in exit_only:
            out[n] = rows(trades, per_scan, n)
    done = first
    for n, ch in enumerate(changes):
        if out[n] is None:
            done += 1
            progress(f"pass {done}/{passes}")
            try:
                out[n] = rows(*one_pass(S.overrides(key, ch, live), {}))
            except Exception as exc:
                out[n] = exc
    return out
