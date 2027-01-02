"""The two groups every strategy is in (asked 29 Dec 2026: "keep only two groups, live and research").

**Live** = on paper, but you are told: Telegram alerts, Today's P&L, System performance, the weekly review's live
total, and Auto-Tune. **Research** = recorded in the same way, silently. This list only names the strategies and
says where their trades are kept; the group is read from the settings that really switch a strategy live
(``global.live_only`` in decision_engine.yaml, ``live:`` in research.yaml and books.yaml), so it can't go stale.
"""

from __future__ import annotations

from typing import Callable

# key, name, where its trades are kept, what to read there, page with details, where it is backtested
_J, _R, _B, _S, _V = "journal", "research", "books", "spreads", "shadow_spreads"
STRATEGIES: tuple[tuple, ...] = (
    ("trend_ewma", "EWMA trend, buys only", _R, "trend_ewma", "/research/trend", "Trend Book"),
    ("tsmom_metals", "Gold and silver momentum", _R, "tsmom_metals", "/research/trend", "Trend Book"),
    ("option_spreads", "Option spreads", _S, None, "/option-spreads", "Option Spreads page"),
    ("panic_quiet", "Panic low, very quiet retest", _B, "panic_quiet", "/books", "Strategy from Books"),
    ("sweep", "Liquidity sweep", _J, ("sweep_range",), "/hourly-scan", "here: Liquidity sweep 1H"),
    ("donchian_1h", "Donchian 20/10-day, buys", _R, "donchian_1h", "/research/trend", "Trend Book"),
    ("iron_butterfly", "Iron butterfly", _B, "iron_butterfly", "/books", "Strategy from Books"),
    ("breakout", "Breakout and breakdown, 20 bars (MCX)", _J, ("mcx:breakout",), "/hourly-scan", "MCX in Backtest every setup"),
    ("donchian_squeeze", "Donchian squeeze breakout", _R, "donchian_squeeze", "/research/trend", "Trend Book"),
    ("breakout_tight", "Tight breakout, then a dip", _B, "breakout_tight", "/books", "Strategy from Books"),
    # Copies of a live strategy with one setting changed, to compare with it (moved out of live on 29 Dec 2026)
    ("ewma_base_metals", "EWMA with zinc and copper", _R, "ewma_base_metals", "/research/trend", "Trend Book"),
    ("tsmom_metals_stop3", "Gold and silver momentum, 3 ATR stop", _R, "tsmom_metals_stop3", "/research/trend", "Trend Book"),
    ("ewma_micro", "EWMA in micro contracts", _R, "ewma_micro", "/research/trend", "Trend Book"),
    ("iron_butterfly_3_12", "Iron butterfly, 3 to 12 days", _B, "iron_butterfly_3_12", "/books", "Strategy from Books"),
    ("ewma_both", "EWMA, buys and sells", _R, "ewma_both", "/research/trend", "Trend Book"),
    ("panic_retest", "Panic low, then a quiet retest", _B, "panic_retest", "/books", "Strategy from Books"),
    ("spreads_2h", "Option spreads, 2H with daily check", _V, "v2_2h_daily", "/option-spreads", "Option Spreads page"),
    ("breakout_index", "Breakout and breakdown, 20 bars (NIFTY, BANKNIFTY)", _J, ("index_futures:breakout",), "/hourly-scan",
     "here: index futures 1H"),       # live 29 Dec 2026 to 2 Jan 2027
    ("breakout_10", "10-bar breakout", _J, ("breakout_10",), "/hourly-scan", "here: stock and index futures 1H; MCX in Backtest every setup"),
    ("momentum", "Momentum book", "momentum", None, "/momentum", "Momentum Book"),
    ("cash_momentum", "Cash momentum", _R, "cash_momentum", "/research/cash-momentum", "Cash Momentum"),
    ("trend_portfolio", "Combined trend portfolio", _R, "trend_portfolio", "/research/trend", "Trend Book"),
    ("trend_4h", "4H trend crossover", _R, "trend_4h", "/research/hourly", "Hourly Research"),
    ("calendar_spread", "Calendar spread", _B, "calendar_spread", "/books", "Strategy from Books"),
    ("spreads_mr_a", "Mean reversion spreads A", _V, "mr_a", "/option-spreads", "no backtest"),
    ("spreads_mr_b", "Mean reversion spreads B", _V, "mr_b", "/option-spreads", "no backtest"),
    ("option_buying_a", "NIFTY option buying A (VWAP)", _J, ("opt_pb_a", "opt_pb_a_ts"), "/options-data", "here: NIFTY option buying"),
    ("option_buying_b", "NIFTY option buying B (20 EMA)", _J, ("opt_pb_b", "opt_pb_b_ts"), "/options-data", "here: NIFTY option buying"),
    ("option_buying_c", "NIFTY option buying C (VWAP and volume)", _J, ("opt_pb_c", "opt_pb_c_ts"), "/options-data", "here: NIFTY option buying"),
    ("option_buying_d", "NIFTY option buying D (VWAP, volume, trend)", _J, ("opt_pb_d", "opt_pb_d_ts"), "/options-data", "here: NIFTY option buying"),
    ("rsi14_fade", "RSI 14 fade (MCX)", _J, ("rsi14_fade",), "/hourly-scan", "MCX in Backtest every setup"),
    ("rsi2_fade", "RSI 2 fade (MCX)", _J, ("rsi2_fade",), "/hourly-scan", "MCX in Backtest every setup"),
    ("pullback", "Pullback", _J, ("pullback",), "/hourly-scan", "here: index futures 1H; MCX in Backtest every setup"),
    ("expansion_breakout", "Expansion breakout (MCX)", _J, ("expansion_breakout",), "/hourly-scan", "MCX in Backtest every setup"),
    ("reversal", "Trend reversal", _J, ("reversal",), "/hourly-scan", "no backtest"),
)
# Copies: their settings are versions of the original's Auto-Tune test
TUNED_WITH = {"ewma_base_metals": "trend_ewma", "ewma_both": "trend_ewma", "ewma_micro": "trend_ewma",
              "tsmom_metals_stop3": "tsmom_metals", "iron_butterfly_3_12": "iron_butterfly"}
_TUNE_KEY = {"sweep": "sweep_range", "breakout": "mcx_breakout"}
_FUTURES = ("stock_futures", "index_futures", "mcx", "nifty_options")


def _split(ref: str) -> tuple[str | None, str]:
    """A journal setup, or "segment:setup" where a setup counts in one futures book only."""
    seg, _, setup = ref.rpartition(":")
    return seg or None, setup


def is_live(source: str, ref) -> bool:
    if source == _R:
        from backend.research.live_book import live_from
        return live_from(ref) is not None
    if source == _B:
        from backend.books.live import live_from
        return live_from(ref) is not None
    if source == _V:
        return False
    from backend.decision.config import get_config
    g = get_config().global_
    if source == _J:
        return any(not g.is_shadow(seg, setup) for only, setup in map(_split, ref) for seg in ((only,) if only else _FUTURES))
    return not g.is_shadow("option_spreads" if source == _S else source)


def _trade(symbol, side, status, entry_date, entry, stop, target, exit_date, exit_, reason, r, pnl, now=None) -> dict:
    return {"symbol": symbol, "side": side, "status": status, "entry_date": str(entry_date or "")[:16].replace("T", " "), "entry": entry,
            "stop": stop, "target": target, "exit_date": str(exit_date or "")[:16].replace("T", " ") or None, "exit": exit_, "reason": reason,
            "r": r, "pnl": pnl, "now": now}


def _journal_trades(setups: tuple) -> list[dict]:
    """Every valid signal, followed to its outcome, whether or not it was picked that hour or the AI liked it. Signals
    that failed a rule are left out."""
    from backend.journal.dedupe import dedupe_same_trade
    from backend.journal.net import net_r
    from backend.journal.store import list_records
    wanted = [_split(s) for s in setups]
    recs = list_records(f"setup IN ({', '.join('?' * len(setups))}) "
                        "AND decision IN ('approved', 'shortlisted', 'rejected_panel', 'not_selected') "
                        "AND track_status IN ('pending', 'open', 'closed')", tuple(s for _, s in wanted), limit=100_000)
    recs = [r for r in recs if any(s == r["setup"] and seg in (None, r["segment"]) for seg, s in wanted)]
    out = []
    for r in dedupe_same_trade(recs):
        state = (r.get("extra") or {}).get("stop_now") or {}
        out.append({**_trade(r["symbol"], r["direction"], {"pending": "waiting"}.get(r["track_status"], r["track_status"]),
                             r.get("fill_ts") or r["signal_ts"], r.get("fill_price") or r["entry"], state.get("level") or r["stop"], r["target"],
                             r.get("exit_ts"), r.get("exit_price"), r.get("exit_reason"), net_r(r), r.get("pnl_rupees"),
                             state.get("last_close")), "segment": r["segment"]})
    return out


def _research_trades(key: str) -> list[dict]:
    from backend.research import config as rcfg, journal
    one_r = rcfg.one_r_rupees()
    out = []
    for t in journal.list_trades(key, limit=100_000):
        if t.get("late_days"):
            continue                   # appeared here days after its entry: nobody could have taken it
        x = t.get("extra") or {}
        out.append(_trade(t["symbol"], t["direction"], t["status"], t.get("entry_ts") or t["entry_date"], t["entry_price"],
                          x.get("stop_now") if x.get("stop_now") is not None else t.get("stop"), t.get("target"),
                          t.get("exit_ts") or t.get("exit_date"), t.get("exit_price"), t.get("exit_reason"), t.get("pnl_r"),
                          round(t["pnl_r"] * one_r) if t.get("pnl_r") is not None else None, x.get("last_close")))
    return out


def _book_trades(key: str) -> list[dict]:
    from backend.books import journal
    return [_trade(t["symbol"], t["direction"], t["status"], t["entry_date"] or t["signal_date"], t["entry_price"], t["stop"], t["target"],
                   t["exit_date"], t["exit_price"], t["exit_reason"], t["pnl_r"], t["pnl_rupees"], (t["extra"] or {}).get("last_price"))
            for t in journal.trades(key) if t["status"] in ("waiting", "open", "closed")]


def _spread_trades(book: str | None) -> list[dict]:
    if book is None:
        from backend.options.spreads import spreads
        rows = spreads(limit=100_000)
    else:
        from backend.options.spread_v2 import spreads
        rows = [r for r in spreads(limit=100_000) if r["book"] == book]
    return [_trade(r["symbol"], r["strategy"].replace("_", " "), r["status"], r["signal_date"], r["credit"], None, None, r.get("exit_date"),
                   r.get("exit_value"), r.get("exit_reason"), r.get("pnl_r"), r.get("pnl_inr"), r.get("last_value")) for r in rows]


def _momentum_trades(_=None) -> list[dict]:
    from backend.momentum import book
    return [_trade(p["symbol"], p["side"], p["status"], p.get("entry_ts"), p.get("entry"), p.get("stop_now") or p.get("stop"), None,
                   p.get("exit_ts"), p.get("exit_price"), p.get("exit_reason"), p.get("pnl_r"), p.get("pnl_inr"), p.get("last_close"))
            for p in book.positions()]


_READ: dict[str, Callable] = {_J: _journal_trades, _R: _research_trades, _B: _book_trades, _S: _spread_trades, _V: _spread_trades,
                              "momentum": _momentum_trades}


def trades(key: str) -> list[dict]:
    """Every trade of one strategy since its journal began, newest first, in one shape."""
    row = next((s for s in STRATEGIES if s[0] == key), None)
    if row is None:
        raise KeyError(key)
    rows = [t for t in _READ[row[2]](row[3]) if t["reason"] != "retired"]
    return sorted(rows, key=lambda t: (t["status"] != "closed", t["exit_date"] or t["entry_date"]), reverse=True)


def _record(rows: list[dict]) -> dict:
    rs = [t["r"] for t in rows if t["status"] == "closed" and t["r"] is not None]
    n = len(rs)
    return {"closed": n, "open": sum(t["status"] == "open" for t in rows), "waiting": sum(t["status"] == "waiting" for t in rows),
            "win_rate": round(100 * sum(r > 0 for r in rs) / n) if n else None, "total_r": round(sum(rs), 2) if n else None,
            "avg_r": round(sum(rs) / n, 3) if n else None, "enough": n >= 30}


def overview(records: bool = True) -> dict:
    """{"live": [...], "research": [...]}: name, page, where it is backtested and tuned, and the record so far."""
    from backend.autotune.engine import active_strategies
    from backend.autotune.spec import STRATEGIES as SPEC
    tuned = {*active_strategies("live"), *active_strategies("books")}
    out: dict[str, list] = {"live": [], "research": []}
    for key, name, source, ref, page, tested in STRATEGIES:
        at = TUNED_WITH.get(key) or _TUNE_KEY.get(key, key)
        row = {"key": key, "name": name, "page": page, "backtest": tested, "tune": SPEC[at]["label"] if at in tuned else None,
               "tuned_with": key in TUNED_WITH}
        if records:
            try:
                row["record"] = _record(trades(key))
            except Exception as exc:       # one strategy's table never hides the others
                row["error"] = f"{type(exc).__name__}: {exc}"[:200]
        out["live" if is_live(source, ref) else "research"].append(row)
    return out
