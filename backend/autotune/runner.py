"""Run one strategy with a list of changes and return plain trade rows (R after costs).

Row: symbol, setup, direction, date (entry / signal day), exit_date, pnl_r, first (False for an add-on or
second trade on a position that is already open), regime and exit (where the backtester knows them). Live settings are never written: a change is applied to a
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


def _row(symbol, setup, direction, day, exit_day, r, first=True, regime=None, exit=None) -> dict:
    return {"regime": regime, "exit": exit, "symbol": symbol, "setup": setup, "direction": direction, "date": str(day)[:10],
            "exit_date": str(exit_day or day)[:10], "pnl_r": round(float(r), 4), "first": bool(first)}


def run(key: str, changes: list[dict], start: date, end: date, progress: Progress = lambda m: None) -> list[list[dict] | Exception]:
    """Trades for every change in ``changes`` ({} = the live rules), in order. One failing version is
    returned as its exception and never stops the others."""
    fn = {"trend": _trend, "momentum": _momentum, "spreads": _spreads, "mcx": _mcx, "proxy": _proxy,
          "triangles": _triangles, "books": _books, "dip": _dip}[S.STRATEGIES[key]["kind"]]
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
    research_key = S.STRATEGIES[key]["research_key"]
    base = rcfg.strategy(research_key)
    if research_key == "donchian_1h":       # its own simulator, on daily bars (29 Dec 2026)
        from backend.research import classic_1h
        store: dict = {}

        def classic(ch):
            p = {**base, **S.research_set(ch, base)}
            trades = classic_1h.run(research_key, p, "day", start.isoformat(), end.isoformat(), cache=store)
            empty = [s for s in p["instruments"] if not store.get((s, "day"))]
            if empty:
                raise RuntimeError(f"no daily history for {', '.join(empty)}; use 'Download research history' first")
            return [_row(t["symbol"], key, t["direction"], t["entry_date"], t["exit_date"], t["pnl_r"], exit=t.get("exit_reason"))
                    for t in trades if t["status"] == "closed"]
        return _each(changes, progress, classic)
    cache: dict = {}

    def bars(sym):
        if sym not in cache:
            cache[sym] = trend.daily_bars(sym)
        return cache[sym]

    def one(ch):
        trades, states = trend.run_trades(S.STRATEGIES[key]["research_key"], {**base, **S.research_set(ch, base)}, start.isoformat(),
                                          end.isoformat(), bars_for=bars)
        if not trades and all((s or {}).get("note") or not bars(sym) for sym, s in states.items()):
            raise RuntimeError("no daily history stored; use 'Download research history' first")
        # 29 Dec 2026: a market with too little history was left out without a word
        short = [f"{sym} ({s['note'].split(' stored')[0]})" for sym, s in states.items()
                 if "download research history" in ((s or {}).get("note") or "")]
        if short:
            raise RuntimeError(f"not enough daily history for {', '.join(short)}; "
                               "use 'Download research history' on the Research Lab page, then run again")
        return [_row(t["symbol"], key, t["direction"], t["entry_date"], t["exit_date"], t["pnl_r"],
                     exit=t.get("exit_reason"))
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
                     t["pnl_r"] - (cost_r(t["entry"], t.get("stop"), bps) or 0), exit=t["exit_reason"])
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
        return [_row(t["symbol"], t["strategy"], t.get("direction"), t["signal_date"], t["exit_date"], t["pnl_r"],
                     regime=t.get("regime"), exit=t.get("exit_reason"))
                for t in trades if t.get("pnl_r") is not None]
    return _each(changes, progress, one)


def _mcx(key, changes, start, end, progress):
    from backend.backtest.batch import cost_r
    from backend.mcx_replay import replay
    from backend.research.config import cost_bps
    live = dconf.exit_rule_for("mcx")
    bps = cost_bps("mcx")
    spec = S.STRATEGIES[key]
    base = {f"{spec['block']}.{k}": v for k, v in (spec.get("base") or {}).items()}
    only = spec.get("only_setups")

    def one(ch):
        with rules({**base, **S.overrides(key, ch, live)}):
            res = replay(start, rule_sets=("new",))
        rows = []
        for s in res["signals"]:
            if s.get("shadow") or not s.get("taken") or s.get("pnl_r") is None or str(s["signal_ts"])[:10] > end.isoformat():
                continue
            if only and s["setup"] not in only:
                continue
            mult = float(s.get("second_size_mult") or 1.0)
            net = (s["pnl_r"] - (cost_r(s["entry"], s["stop"], bps) or 0)) * mult
            rows.append(_row(s["symbol"], s["setup"], s["direction"], s["signal_ts"], s.get("exit_ts"), net,
                             first=not (s.get("add_on") or s.get("second_trade")), regime=s.get("regime"),
                             exit=s.get("exit_reason")))
        return rows

    # Every commodity has its own book, so leaving one out is the live run without its rows (no new replay).
    def only_symbols(ch):
        return list(ch) == ["skip"] and all(set(b) == {"symbol"} for b in ch["skip"])
    todo = [ch for ch in changes if not only_symbols(ch)]
    if len(todo) < len(changes) and {} not in todo:
        todo = [{}, *todo]
    done = _each(todo, progress, one)
    out = []
    for ch in changes:
        if not only_symbols(ch):
            out.append(done[todo.index(ch)])
            continue
        base = done[todo.index({})]
        gone = {b["symbol"] for b in ch["skip"]}
        out.append(base if isinstance(base, Exception) else [r for r in base if r["symbol"] not in gone])
    return out


def _triangles(key, changes, start, end, progress):
    from backend.backtest import triangles as bt
    from backend.marketdata.candles import get_candles
    from backend.marketdata.cash_universe import cash_universe
    from backend.marketdata.instruments import spot_instrument
    inst = spot_instrument("NIFTY")
    nifty = get_candles(inst["instrument_token"], "day", limit=5000) if inst else []
    symbols = [s for s in cash_universe() if s.get("spot_token")]
    if len(nifty) < 300 or not symbols:
        raise RuntimeError("not enough stock history stored; use 'Download history' first")
    live = dconf.exit_rule_for("triangle")
    cache: dict = {}

    def bars(token):
        if token not in cache:
            cache[token] = get_candles(token, "day", limit=5000)
        return cache[token]

    def one(ch):
        blocks = ch.get("skip") or []

        def keep(direction, regime):
            return not any(b.get("direction", direction) == direction and b.get("regime", regime) == regime for b in blocks)
        with rules(S.overrides(key, {k: v for k, v in ch.items() if k != "skip"}, live)):
            entry = bt.settings()["entry"]
            trades = bt.run(start, end, symbols, nifty, progress, bars_for=bars, only=entry, keep=keep)
        return [_row(t["symbol"], t["setup"].removesuffix("_retest"), t["direction"], t["signal_ts"], t["exit_ts"], t["pnl_r"],
                     regime=t["regime"], exit=t["exit_reason"]) for t in trades if t["status"] == "closed"]
    return _each(changes, progress, one)


def _dip(key, changes, start, end, progress):
    """Dip in a winner on daily prices from 2015 (28 Dec 2026): only the stocks with the older download, so the
    trades before and after the split come from the same stocks. Entries are checked on the next daily bar."""
    from backend.backtest import engine
    from backend.backtest.batch import cost_r
    from backend.books.universe import long_history
    from backend.marketdata.cash_universe import cash_universe
    from backend.marketdata.instruments import spot_instrument
    from backend.research.config import cost_bps
    inst = spot_instrument("NIFTY")
    nifty = long_history(inst["instrument_token"]) if inst else []
    first = start.isoformat()
    from backend.books.universe import members
    n200 = {m["symbol"] for m in members()["stocks"]}     # older prices exist for more stocks since 29 Dec 2026; same stocks as before
    bars, symbols = {}, []
    for s in cash_universe():
        rows = long_history(s["spot_token"]) if s.get("spot_token") and (s.get("fno") or s["symbol"] in n200) else []
        if rows and rows[0]["ts"][:10] < first:
            bars[s["spot_token"]] = rows
            symbols.append(s)
    if len(symbols) < 50 or not nifty or nifty[0]["ts"][:10] >= first:
        raise RuntimeError("older daily prices are missing: press 'Download older prices' on the Strategy from Books page first")
    live, bps = dconf.exit_rule_for("winner_dip"), cost_bps("cash")

    def one(ch):
        with rules(S.overrides(key, ch, live)):
            trades = engine.run_winner_dip(start, end, symbols, nifty, progress, daily_only=True, bars_for=bars.get)
            engine.apply_position_books(trades, dconf.get_config().instrument("winner_dip").shortlist_per_scan)
        return [_row(t["symbol"], "winner_dip", "long", t["signal_ts"], t["exit_ts"],
                     t["pnl_r"] - (cost_r(t["entry"], t["stop"], bps) or 0), regime=t.get("regime"), exit=t["exit_reason"])
                for t in trades if t["shortlisted"] and t["status"] == "closed"]
    return _each(changes, progress, one)


def _books(key, changes, start, end, progress):
    """The strategies from the books: their own backtest, account limits included."""
    from backend.books import backtest as bb, config as bcfg, options as opt
    base = bcfg.strategy(key)
    stocks = base["kind"] == "stocks"
    data = bb.StockData(progress, base.get("universe")) if stocks else opt.Data(end.isoformat())
    ready: dict = {}
    other: dict = {}                   # the wide stock list, only when a version asks for it
    if stocks:
        split = _book_split(key)
        if data.covered_from(split) < 50:
            raise RuntimeError("older daily prices are missing: press 'Download older prices' on the Strategy from Books page first")

    def one(ch):
        cfg = bcfg.with_change(base, ch)
        if stocks:
            kind, use = cfg.get("universe"), data
            if kind != base.get("universe"):
                if kind not in other:
                    other[kind] = bb.StockData(progress, kind)
                    if kind == "wide":
                        ready["wide"] = other[kind].covered_from(split)
                use = other[kind]
                if ready.get(kind, 250) < 250:
                    raise RuntimeError("older prices of the NIFTY 500 stocks are missing: press 'Download older prices' first")
            res = bb.run_stocks(key, cfg, start.isoformat(), end.isoformat(), use, progress, control=False)
        else:
            res = bb.run_options(key, cfg, start.isoformat(), end.isoformat(), data, progress)
            if not res["picked"] and not res["skips"]:
                raise RuntimeError("no option prices stored for these dates")
        return [_row(t["symbol"], key, t["direction"], t["signal_date"], t["exit_date"], t["pnl_r"], regime=t["regime"], exit=t["exit_reason"])
                for t in res["picked"] if t["status"] == "closed"]
    return _each(changes, progress, one)


def _book_split(key: str) -> str:
    from backend.autotune.engine import _dates, config
    return _dates(config())[key]["split"]


def _proxy(key, changes, start, end, progress):
    """Stock-futures 1H setups: all versions that only change the exit or leave trades out share one pass over
    the bars (the pass over every F&O stock is the slow part); the shortlist is then chosen again from what is
    left. A version with other entry rules needs its own pass."""
    from backend.backtest import engine
    spec = S.STRATEGIES[key]
    live = dconf.exit_rule_for("stock_futures")
    if spec["segment"] == "sweep_proxy":    # the sweep runs without the book's 4-bar early exit
        live = dconf.without_early_exit(live)
    base = {f"{spec['block']}.{k}": v for k, v in (spec.get("base") or {}).items()}
    bases = {name: (p.model_extra or {}).get("base") for name, p in dconf.get_config().strategies.items()}
    shared = {n for n, ch in enumerate(changes) if all(k == "skip" or k.startswith("exit.") for k in ch)}
    exit_only = {n: S.exit_rule(changes[n], live) for n in shared if any(k.startswith("exit.") for k in changes[n])}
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

    def skipped(t: dict, blocks) -> bool:
        return any(("setup" not in b or b["setup"] in (t["setup"], bases.get(t["setup"])))
                   and b.get("direction", t["direction"]) == t["direction"]
                   and b.get("regime", t.get("regime")) == t.get("regime") for b in blocks or ())

    def rows(trades: list[dict], per_scan: int, variant=None, blocks=None) -> list[dict]:
        kept = []
        for t in trades:
            if t.get("shadow_setup") or t["setup"] in (spec.get("exclude_setups") or ()):
                continue
            if spec.get("only_setups") and t["setup"] not in spec["only_setups"]:
                continue
            if skipped(t, blocks):
                continue
            kept.append({**t, **(t["alt"][variant] if variant is not None else {})})
        engine.apply_position_books(kept, per_scan)
        from backend.backtest.batch import cost_r
        from backend.research.config import cost_bps
        bps = cost_bps("stock_futures")
        return [_row(t["symbol"], t["setup"], t["direction"], t["signal_ts"], t["exit_ts"],
                     t["pnl_r"] - (cost_r(t["entry"], t["stop"], bps) or 0), regime=t.get("regime"),
                     exit=t.get("exit_reason"))
                for t in kept if t["status"] == "closed" and t.get("shortlisted")]

    first = 1 if shared else 0
    passes = first + len(changes) - len(shared)
    trades, per_scan = [], 0
    if first:
        progress(f"pass 1/{passes}")
        trades, per_scan = one_pass({}, exit_only)
    for n, ch in enumerate(changes):
        if n in shared:
            out[n] = rows(trades, per_scan, n if n in exit_only else None, ch.get("skip"))
    done = first
    for n, ch in enumerate(changes):
        if out[n] is None:
            done += 1
            progress(f"pass {done}/{passes}")
            try:
                out[n] = rows(*one_pass(S.overrides(key, ch, live), {}), blocks=ch.get("skip"))
            except Exception as exc:
                out[n] = exc
    return out
