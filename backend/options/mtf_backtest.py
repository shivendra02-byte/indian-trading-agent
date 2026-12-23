"""Backtest of the intraday option-spread entry (asked 27 Nov 2026).

The live spread engine enters on the multi-timeframe trigger in ``spread_mtf.evaluate`` (daily
regime → 4H → 1H pullback/breakout → 15m trigger). The plain spread ``backtest()`` replays the
old evening rules, so it can't test the trigger's own settings. This replays the trigger bar by
bar on stored index bars and compares variants of the 1H setup — ``pullback_touch_atr`` (how
close a bar must come to the 1H EMA20) and ``pullback_bars`` (how many 1H bars back the touch may
be) — on identical everything else.

How a variant is replayed, per index:
* the daily regime is the one known before the session (daily bars before that day);
* every completed 15-minute bar in the entry window is evaluated with only the bars completed by
  its end (1H, 4H resampled from 1H, 15m; 15m resampled from stored 5-minute bars when no 15m
  history is stored); one spread per index at a time, as live;
* a signal is priced at the signal time (11 Dec 2026): the previous session's stored chain, repaired
  (``spread_v2.repair_chain``) and re-priced with Black-76 at the signal bar's index level
  (``hourly_marks.chain_at``), with the live strike, credit, VIX and sizing rules
  (``spreads.candidate``) — before, it used that day's closing prices, which already knew the rest
  of the day. Without a previous chain it falls back to the day's close (counted in ``entry_pricing``);
* it is then followed on each 1H open/close of the index with the legs re-priced the same way
  (take profit / stop, invalidation on 1H closes; from the signal onwards on the entry day), then on
  the day's closing chain (take profit / stop / time exit);
* costs from the research cost model.

SENSEX follows NIFTY's bars (as live). Limitations are listed with every result.
"""

from __future__ import annotations

import bisect
import logging
import threading
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from typing import Callable

log = logging.getLogger(__name__)

VARIANTS_DEFAULT = [
    {"name": "live (0.25 ATR, 6 bars)", "pullback_touch_atr": 0.25, "pullback_bars": 6},
    {"name": "0.75 ATR, 6 bars", "pullback_touch_atr": 0.75, "pullback_bars": 6},
    {"name": "0.25 ATR, 10 bars", "pullback_touch_atr": 0.25, "pullback_bars": 10},
    {"name": "0.75 ATR, 10 bars", "pullback_touch_atr": 0.75, "pullback_bars": 10},
]

# Research preset (27 Nov 2026, from the research papers): regime hysteresis (Berzal & García),
# the 20/250-day trend as a direction filter (Sepp & Lucic) and entries without the 1H invalidation exit.
VARIANTS_RESEARCH = [
    {"name": "live", "pullback_touch_atr": 0.25, "pullback_bars": 6},
    {"name": "regime hysteresis (2 days, ADX exit 22)", "pullback_touch_atr": 0.25, "pullback_bars": 6,
     "regime_confirm_days": 2, "adx_trend_exit": 22},
    {"name": "hysteresis + 20/250 trend filter", "pullback_touch_atr": 0.25, "pullback_bars": 6,
     "regime_confirm_days": 2, "adx_trend_exit": 22, "slow_trend_filter": True},
    {"name": "no invalidation exit", "pullback_touch_atr": 0.25, "pullback_bars": 6, "use_invalidation": False},
    {"name": "all three", "pullback_touch_atr": 0.25, "pullback_bars": 6, "regime_confirm_days": 2,
     "adx_trend_exit": 22, "slow_trend_filter": True, "use_invalidation": False},
]
# Trade count preset (10 Dec 2026): NIFTY / SENSEX held from a few hours up to ~6 days. Variant 1 is
# live; the rest enter 2–6 calendar days before the weekly expiry (any weekday) and change one thing
# at a time (1 is the live rules of that day, still with the higher-lows check): the 4H higher-lows rule off, the 1H trend in place of the 4H check, a 1H trigger, HIGH_VOL rules.
NEAR = [2, 6]
VARIANTS_TRADE_COUNT = [
    {"name": "1 4H with higher-lows, 15m, 7–13 days", "pullback_touch_atr": 0.25, "pullback_bars": 6,
     "h4_structure": True},
    {"name": "2 same rules, 2–6 days", "pullback_touch_atr": 0.25, "pullback_bars": 6, "expiry_days": NEAR,
     "h4_structure": True},
    {"name": "3 4H without higher-lows, 2–6 days", "pullback_touch_atr": 0.25, "pullback_bars": 6,
     "expiry_days": NEAR, "h4_structure": False},
    {"name": "4 1H trend instead of 4H, 2–6 days", "pullback_touch_atr": 0.25, "pullback_bars": 6,
     "expiry_days": NEAR, "h4_check": False, "h1_trend_check": True},
    {"name": "5 1H trend + 1H trigger, 2–6 days", "pullback_touch_atr": 0.25, "pullback_bars": 6,
     "expiry_days": NEAR, "h4_check": False, "h1_trend_check": True, "trigger_tf": "1h"},
    {"name": "6 1H trend + HIGH_VOL rules, 2–6 days", "pullback_touch_atr": 0.25, "pullback_bars": 6,
     "expiry_days": NEAR, "h4_check": False, "h1_trend_check": True, "high_vol": True},
]
# 4H check preset (16 Dec 2026): "no higher lows" on the 4H stopped 76% of the NIFTY / SENSEX scans in a
# STRONG_UP market. Only the trend check differs; entry window, strikes, exits and sizing stay live. Each
# version runs at two minimum credits, because more signals mean nothing if the credit rule then drops
# them. Trend spreads only (``trend_only``): the 4H check never applies to iron condors.
_TREND_CHECKS = [
    ("1 4H check with higher lows (live until 23 Dec 2026)", {"h4_structure": True}),
    ("2 4H without higher lows (live)", {"h4_structure": False}),
    ("3 2H instead of 4H", {"confirm_tf": "2h", "h4_structure": True}),
    ("4 1H trend instead of 4H", {"h4_check": False, "h1_trend_check": True}),
]
VARIANTS_H4_CHECK = [
    {"name": f"{name} · credit ≥ {credit:.0%}", "pullback_touch_atr": 0.25, "pullback_bars": 6, **switches,
     "min_credit": credit, "trend_only": True}
    for credit in (0.10, 0.15) for name, switches in _TREND_CHECKS
]
# Condor entry preset (16 Dec 2026): the end-of-day spread backtest's profit came from iron condors opened
# on any SIDEWAYS day at the close, but live waits for a 1H rejection at the range edge and also closes
# when a 1H bar leaves the range. One change at a time; strikes, credit, sizing, take profit and stop are
# live in all four. Sideways days only. ``condor_entry``: "rejection" (live), "1515" (every day at the
# 15:15 index level, the regime known before the day: tradable) or "close" (the old backtest's entry:
# that day's closing prices and a regime that already includes that day, so it can't be traded exactly).
_CONDOR = {"pullback_touch_atr": 0.25, "pullback_bars": 6}
VARIANTS_CONDOR = [
    {"name": "1 live: range rejection + range exit", **_CONDOR, "condor_entry": "rejection"},
    {"name": "2 range rejection, no range exit", **_CONDOR, "condor_entry": "rejection", "use_invalidation": False},
    {"name": "3 any sideways day at 15:15, no range exit", **_CONDOR, "condor_entry": "1515",
     "use_invalidation": False},
    {"name": "4 old backtest: any sideways day at the close", **_CONDOR, "condor_entry": "close",
     "use_invalidation": False},
]
CONDOR_ENTRY_TIME = time(15, 15)
# More trades preset (23 Dec 2026): what trading on the days that are skipped today would add. The daily
# regime is UNSTABLE for one of two reasons: the label flipped 3+ times in 10 days ("flips": the day's own
# label is used instead), or no label fits ("mixed": an iron condor on a range rejection, as SIDEWAYS).
_LIVE = {"pullback_touch_atr": 0.25, "pullback_bars": 6}
VARIANTS_MORE_TRADES = [
    {"name": "1 with the 4H higher-lows check (live until 23 Dec 2026)", **_LIVE, "h4_structure": True},
    {"name": "2 live", **_LIVE, "h4_structure": False},
    {"name": "3 live + UNSTABLE days after flips use that day's label", **_LIVE, "h4_structure": False,
     "unstable": "flips"},
    {"name": "4 live + iron condors on mixed UNSTABLE days", **_LIVE, "h4_structure": False, "unstable": "mixed"},
    {"name": "5 live + HIGH_VOL rules (half size, further out)", **_LIVE, "h4_structure": False, "high_vol": True},
]
PRESETS = {"pullback": VARIANTS_DEFAULT, "research": VARIANTS_RESEARCH, "trade_count": VARIANTS_TRADE_COUNT,
           "h4_check": VARIANTS_H4_CHECK, "condor_entry": VARIANTS_CONDOR,
           "more_trades": VARIANTS_MORE_TRADES}
PRESET_SYMBOLS = {"trade_count": ["NIFTY", "SENSEX"]}
MTF_KEYS = ("h4_check", "h4_structure", "h1_trend_check", "trigger_tf")   # variant keys passed to spread_mtf
OPTION_KEYS = ("regime_confirm_days", "adx_trend_exit", "slow_trend_filter", "use_invalidation", "expiry_days",
               "high_vol", "confirm_tf", "min_credit", "trend_only", "condor_entry", "unstable", *MTF_KEYS)


def variant_cfg(cfg: dict, var: dict, symbols: list[str]) -> dict:
    """The spread settings for one variant: ``expiry_days`` [min, max] replaces each index's entry
    window (any weekday); ``min_credit`` is the minimum credit of a one-sided credit spread."""
    if var.get("min_credit") is not None:
        cfg = {**cfg, "min_credit_ratio_single": float(var["min_credit"])}
    if not var.get("expiry_days"):
        return cfg
    lo, hi = (int(x) for x in var["expiry_days"])
    rules = {s: ({**cfg["symbols"][s], "min_days": lo, "max_days": hi, "weekdays": [0, 1, 2, 3, 4]}
                 if s in symbols else cfg["symbols"][s]) for s in cfg["symbols"]}
    return {**cfg, "symbols": rules}


def _trend_before(daily: list[dict], day: str) -> str | None:
    """HIGH_VOL's own trend ("up" / "down" / None) from the daily bars before ``day``."""
    from backend.signals.regime import current_regime
    i = bisect.bisect_left([b["ts"][:10] for b in daily], day)
    return current_regime(daily[max(0, i - 300):i], high_vol_trend=True).get("trend") if i else None


def step_exit(book: dict, val: float | None, cfg: dict) -> str | None:
    """Stepped stop on the spread's own value (17 Dec 2026, Auto-Tune test only; off unless
    ``step_trail_r`` is set): for every full step of profit the stop moves in by the same amount. A spread
    has no stop in ATR, so the step is counted in R (the loss at the normal stop)."""
    from backend.options import spreads as sp_mod
    step = cfg.get("step_trail_r")
    if not step or val is None:
        return None
    one_r = sp_mod.one_r_points(book, cfg)
    if one_r <= 0:
        return None
    s = 1 if sp_mod.is_debit(book["strategy"]) else -1       # a debit spread gains as its value rises
    profit = s * (val - book["credit"]) / one_r
    steps = int(book.get("_best_r", 0.0) / step + 1e-9)
    if steps >= 1 and profit <= -1 + steps * step:
        return "trail_stop"
    book["_best_r"] = max(book.get("_best_r", 0.0), profit)
    return None


def condor_signal(entry: str, iso: str, view: "_View", mcfg: dict, regime: str) -> tuple[dict, datetime, float] | None:
    """(signal, time, index level) of the day's iron condor on the 1H bars, or None. The rejection entry
    is the live check (``spread_mtf.evaluate``) after each completed 1H bar."""
    from backend.options.spread_mtf import NSE_CLOSE, evaluate
    day = date.fromisoformat(iso)
    lo = bisect.bisect_left(view.ends, datetime.combine(day, time(0, 0)))
    hi = bisect.bisect_right(view.ends, datetime.combine(day, time(23, 59)))
    for k in range(lo, hi):
        end, bar = view.ends[k], view.bars[k]
        if entry == "rejection":
            sig = evaluate(regime, view.upto(end, 400), [], [], end + timedelta(minutes=2), mcfg).get("signal")
        else:
            want = CONDOR_ENTRY_TIME if entry == "1515" else NSE_CLOSE
            sig = {"direction": "range", "invalid": None, "signal_ts": bar["ts"]} if end.time() == want else None
        if sig:
            return sig, end, bar["close"]
    return None


_state = {"status": "idle", "progress": None, "result": None, "error": None}
_lock = threading.Lock()


def resample_15(rows: list[dict]) -> list[dict]:
    """5-minute (or 10-minute) bars → session-anchored 15-minute bars (09:15, 09:30, …)."""
    out: list[dict] = []
    cur, key = None, None
    for b in rows:
        t = datetime.fromisoformat(b["ts"])
        minutes = (t.hour * 60 + t.minute) - (9 * 60 + 15)
        if minutes < 0:
            continue
        start = datetime.combine(t.date(), time(9, 15)) + timedelta(minutes=(minutes // 15) * 15)
        if start != key:
            if cur:
                out.append(cur)
            key = start
            cur = {"ts": start.isoformat(timespec="seconds"), "open": b["open"], "high": b["high"],
                   "low": b["low"], "close": b["close"], "volume": b.get("volume") or 0}
        else:
            cur["high"] = max(cur["high"], b["high"])
            cur["low"] = min(cur["low"], b["low"])
            cur["close"] = b["close"]
            cur["volume"] += b.get("volume") or 0
    if cur:
        out.append(cur)
    return out


def _bars(name: str) -> dict:
    from backend.marketdata.candles import get_candles, resample_4h
    from backend.marketdata.instruments import spot_instrument
    from backend.options.hourly_marks import HourlyIndex
    from tradingagents.utils.market_calendar import NSE

    inst = spot_instrument(name)
    if not inst:
        return {"h1": [], "h4": [], "m15": [], "daily": [], "m15_source": None}
    tok = inst["instrument_token"]
    # 16 Dec 2026: days before the stored 1H history come from 5- or 10-minute bars (1H reached back to
    # 17 Nov 2025 only, so every preset silently had no 2025 signals)
    h1 = HourlyIndex(use_10min=True).all_bars(name)
    m15 = get_candles(tok, "15minute")
    source = "15minute"
    five = get_candles(tok, "5minute")
    if five and (not m15 or five[0]["ts"] < m15[0]["ts"]):
        m15, source = resample_15(five), "5minute resampled"
    return {"h1": h1, "h4": resample_4h(h1, NSE), "m15": m15, "daily": get_candles(tok, "day"),
            "m15_source": source if m15 else None}


class _View:
    """Bars completed by a moment, sliced from a stored series without copying all of it."""

    def __init__(self, bars: list[dict], minutes: int, ends: list[datetime] | None = None):
        from backend.options.spread_mtf import bar_end
        self.bars = bars
        self.ends = ends if ends is not None else [bar_end(b, minutes) for b in bars]

    def upto(self, now: datetime, keep: int) -> list[dict]:
        k = bisect.bisect_right(self.ends, now)
        return self.bars[max(0, k - keep):k]


def _regime_info_before(daily: list[dict], day: str, var: dict | None = None) -> dict:
    from backend.signals.regime import current_regime
    var = var or {}
    i = bisect.bisect_left([b["ts"][:10] for b in daily], day)
    if not i:
        return {"regime": "UNSTABLE"}
    return current_regime(daily[max(0, i - 300):i], confirm_days=var.get("regime_confirm_days"),
                          adx_trend_exit=var.get("adx_trend_exit"))


def _regime_before(daily: list[dict], day: str, var: dict | None = None) -> str:
    return _regime_info_before(daily, day, var)["regime"]


def unstable_regime(info: dict, mode: str | None) -> str:
    """The regime to trade on an UNSTABLE day (``VARIANTS_MORE_TRADES``). ``raw`` (set by
    ``current_regime``) is the day's own label; it is missing when there isn't enough history."""
    raw = info.get("raw")
    if mode == "flips" and raw and raw != "UNSTABLE":
        return raw
    if mode == "mixed" and raw == "UNSTABLE":
        return "SIDEWAYS"
    return "UNSTABLE"


def _slow_trend_before(daily: list[dict], day: str, fast: int = 20, slow: int = 250) -> str | None:
    """"up" / "down" from the 20- vs 250-day EWMA of the daily closes before ``day``."""
    from backend.research.trend import ewma
    i = bisect.bisect_left([b["ts"][:10] for b in daily], day)
    closes = [b["close"] for b in daily[:i]]
    if len(closes) < slow:
        return None
    f, s_ = ewma(closes, fast)[-1], ewma(closes, slow)[-1]
    return "up" if f > s_ else "down"


def run(start: date, end: date, variants: list[dict] | None = None, split_date: date | None = None,
        symbols: list[str] | None = None, progress: Callable[[str], None] | None = None,
        full_trades: bool = False) -> dict:
    """``full_trades``: return every trade of each variant, not the last 60 (Auto-Tune)."""
    from backend.options import spreads as sp_mod
    from backend.options import store
    from backend.options.spread_mtf import evaluate, invalidated
    from backend.options.spread_research import cost_points, settings as research_settings
    from tradingagents.utils.market_calendar import is_trading_day

    cfg = sp_mod.settings()
    base_mtf = dict(cfg.get("intraday") or {})
    variants = variants or VARIANTS_DEFAULT
    symbols = symbols or list(cfg["symbols"])
    costs = research_settings()["costs"]
    trend_of = {s: cfg["regime_source"].get(s, s) for s in symbols}
    data = {src: _bars(src) for src in sorted(set(trend_of.values()))}
    for src, d in data.items():   # BANKNIFTY etc.: daily regime from its own daily bars
        if not d["daily"]:
            from backend.marketdata.candles import get_candles
            from backend.marketdata.instruments import spot_instrument
            inst = spot_instrument(src)
            d["daily"] = get_candles(inst["instrument_token"], "day") if inst else []
    coverage = {src: {"h1_from": d["h1"][0]["ts"][:10] if d["h1"] else None,
                      "m15_from": d["m15"][0]["ts"][:10] if d["m15"] else None,
                      "m15_source": d["m15_source"]} for src, d in data.items()}
    views = {src: (_View(d["h1"], 60), _View(d["h4"], 240), _View(d["m15"], 15)) for src, d in data.items()}
    views_2h = {}
    if any(v.get("confirm_tf") == "2h" for v in variants):   # the 4H check on completed 2H bars
        from backend.options import spread_v2
        for src, d in data.items():
            h2 = spread_v2.resample_2h(d["h1"])
            views_2h[src] = _View(h2, 120, [spread_v2.bar_end(b, "2h") for b in h2])
    h1_by_day = {src: defaultdict(list) for src in data}
    for src, d in data.items():
        for b in d["h1"]:
            h1_by_day[src][b["ts"][:10]].append(b)

    from backend.options.spreads import (HIGH_VOL_EFFECTIVE, _vix_sessions_before, high_vol_cfg,
                                         high_vol_sizing, high_vol_state)
    from backend.decision.config import get_config
    from backend.options.hourly_marks import (HourlyIndex, chain_at, chain_forward, estimate_value,
                                              leg_vols, _years_to_expiry)
    from backend.options.spread_v2 import repair_chain

    rate = get_config().global_.option_data.risk_free_rate
    hourly = HourlyIndex(use_10min=True)
    hold_entry = bool(cfg.get("hold_entry_day", True))
    repaired: dict[tuple[str, str, str], list[dict]] = {}

    def prev_session(day: date) -> date:
        p_ = day - timedelta(days=1)
        while not is_trading_day(p_):
            p_ -= timedelta(days=1)
        return p_

    def repaired_chain(symbol: str, day: str, expiry: str) -> list[dict]:
        key = (symbol, day, expiry)
        if key not in repaired:
            ch = store.chain(symbol, day, expiry)
            repaired[key] = repair_chain(ch, rate) if ch else []
        return repaired[key]

    def close_before(daily: list[dict], day: str) -> float | None:
        i = bisect.bisect_left([b["ts"][:10] for b in daily], day)
        return daily[i - 1]["close"] if i else None

    def close_trade(book: dict, iso: str, val: float, reason: str, eod_chain: list[dict], check: str) -> dict:
        prices = sp_mod._prices(eod_chain) if eod_chain else None
        cost = cost_points(book, prices, costs)
        res = sp_mod.pnl(book, val, vcfg)
        one_r = sp_mod.one_r_points(book, vcfg)
        net = res["pnl_points"] - cost
        out = {k: v for k, v in book.items() if not k.startswith("_")}
        return {**out, "exit_date": iso, "exit_value": round(val, 2), "exit_reason": reason, "stop_check": check,
                "pnl_points": round(net, 2), "pnl_r": round(net / one_r, 3) if one_r else 0.0,
                "pnl_inr": round(net * book["lot_size"] * book["lots"], 0)}

    def follow(book: dict, iso: str, src: str, entry_day: bool) -> dict | None:
        """One day of an open spread. Take profit / stop on each 1H open and close of the index with
        the legs re-priced (Black-76 at the previous day's IVs, ``hourly_marks``), the invalidation on
        each 1H close (none on the entry day while ``hold_entry_day``), then the day's closing chain
        (take profit / stop / time exit). On the entry day only prices after the signal count."""
        use_inval = var.get("use_invalidation", True) and not (entry_day and hold_entry)
        eod = store.chain(book["symbol"], iso, book["expiry"])
        vol_chain = book.get("_vol_chain") or []
        bars, prev_close = hourly.bars(book["symbol"], iso)
        vols = leg_vols(book["legs"], vol_chain) if vol_chain else None
        f_prev = chain_forward(vol_chain) if vol_chain else None
        hourly_ok = bool(bars and prev_close and vols and f_prev)
        debit = sp_mod.is_debit(book["strategy"])
        width = float(book.get("width") or 0)
        if hourly_ok:
            after = book.get("_entry_at") if entry_day else None
            for b in bars:
                start_ = datetime.fromisoformat(b["ts"])
                points = []
                if after is None or start_ >= after:
                    points.append((b["open"], start_, False))
                if after is None or start_ + timedelta(hours=1) > after:
                    points.append((b["close"], start_ + timedelta(hours=1), True))
                for px, at, is_close in points:
                    v = estimate_value(book["legs"], vols, f_prev * px / prev_close,
                                       _years_to_expiry(at, book["expiry"]), rate, debit)
                    if width:
                        v = min(v, width)
                    reason = sp_mod.exit_check(book, v, iso, "9999-12-31", vcfg) or step_exit(book, v, vcfg)
                    if not reason and is_close and use_inval and invalidated(book["invalid"], book["direction"], px):
                        reason = "invalidated"
                    if reason:
                        return close_trade(book, iso, round(v, 2), reason, eod, f"1h {at:%H:%M}")
        val = sp_mod.value(book["legs"], sp_mod._prices(eod), debit)
        reason = sp_mod.exit_check(book, val, iso, book["exit_by"], vcfg) or step_exit(book, val, vcfg)
        if not reason and val is not None and not hourly_ok and use_inval and any(
                invalidated(book["invalid"], book["direction"], b["close"]) for b in h1_by_day[src][iso]):
            reason = "invalidated"
        if reason and val is not None:
            return close_trade(book, iso, val, reason, eod, "close")
        if eod:
            book["_vol_chain"] = repair_chain(eod, rate)
        return None

    results = []
    for vi, var in enumerate(variants):
        mcfg = {**base_mtf, "pullback_touch_atr": float(var["pullback_touch_atr"]),
                "pullback_bars": int(var["pullback_bars"]), **{k: var[k] for k in MTF_KEYS if k in var}}
        vcfg = variant_cfg(cfg, var, symbols)
        hv_days = int(high_vol_cfg(cfg)["vix_rise_days"])
        trades, signals, skipped = [], 0, defaultdict(int)
        low_credit = 0
        pricing_counts: dict[str, int] = defaultdict(int)
        first_day: dict[str, date] = {}
        for symbol in symbols:
            src = trend_of[symbol]
            vh1, vh4, vm15 = views[src]
            if var.get("confirm_tf") == "2h":
                vh4 = views_2h[src]
            condor = var.get("condor_entry")
            m15 = vh1.bars if condor else data[src]["m15"]   # sets the first day only
            if condor and not m15:
                skipped[f"{symbol}: no 1H history"] += 1
                continue
            if not m15:
                skipped[f"{symbol}: no 15-minute history"] += 1
                continue
            book: dict | None = None
            exited_at: datetime | None = None
            d = max(start, date.fromisoformat(m15[0]["ts"][:10]))
            first_day.setdefault(symbol, d)
            while d <= end:
                iso = d.isoformat()
                if not is_trading_day(d):
                    d += timedelta(days=1)
                    continue
                if progress:
                    progress(f"{var['name']} · {symbol} · {iso} ({vi + 1}/{len(variants)})")
                if book:            # follow the open spread: 1H re-priced marks, then the day's close
                    closed = follow(book, iso, src, entry_day=False)
                    if closed:
                        trades.append(closed)
                        book = None
                        check = closed["stop_check"].split(" ")
                        exited_at = datetime.combine(d, time.fromisoformat(check[1]) if len(check) > 1 else time(15, 30))
                if book:
                    d += timedelta(days=1)
                    continue
                regime = _regime_before(data[src]["daily"], iso, var)
                label = regime
                if regime == "UNSTABLE" and var.get("unstable"):
                    regime = unstable_regime(_regime_info_before(data[src]["daily"], iso, var), var["unstable"])
                    label = regime if regime == "UNSTABLE" else f"UNSTABLE → {regime}"
                if var.get("trend_only") and regime == "SIDEWAYS":
                    d += timedelta(days=1)
                    continue
                if condor == "close":            # as the old backtest: the regime includes this day's bar
                    regime = _regime_before(data[src]["daily"], (d + timedelta(days=1)).isoformat(), var)
                if condor and regime != "SIDEWAYS":
                    d += timedelta(days=1)
                    continue
                hv_trend = _trend_before(data[src]["daily"], iso) if regime == "HIGH_VOL" and var.get("high_vol") else None
                vix_now = store.vix_on(iso) if regime == "HIGH_VOL" and var.get("high_vol") else None
                vix_before = _vix_sessions_before(d, hv_days) if regime == "HIGH_VOL" and var.get("high_vol") else None
                lo = bisect.bisect_left(vm15.ends, datetime.combine(d, time(0, 0)))
                hi = bisect.bisect_right(vm15.ends, datetime.combine(d, time(23, 59)))
                fired, eff, hv_state = None, regime, None
                if condor and (found := condor_signal(condor, iso, vh1, mcfg, regime)):
                    fired, fired_at, fired_level = found
                    if exited_at and fired_at < exited_at:     # the last condor was still open at that moment
                        skipped["signal before the open condor was closed"] += 1
                        fired = None
                for k in range(lo, hi) if not condor else ():
                    now = vm15.ends[k] + timedelta(minutes=2)
                    h1_now = vh1.upto(now, 400)
                    eff, hv_state = regime, None
                    if regime == "HIGH_VOL" and var.get("high_vol"):   # 4 Dec 2026 HIGH_VOL split, as live
                        hv_state, _ = high_vol_state(hv_trend, h1_now, vix_now, vix_before, None, cfg)
                        eff = HIGH_VOL_EFFECTIVE.get(hv_state)
                        if not eff:
                            continue
                    out = evaluate(eff, h1_now, vh4.upto(now, 150), vm15.upto(now, 120), now, mcfg)
                    if out.get("signal"):
                        fired = out["signal"]
                        fired_at, fired_level = vm15.ends[k], vm15.bars[k]["close"]
                        break
                if regime == "HIGH_VOL" and var.get("high_vol") and not fired and hv_state:
                    skipped[f"HIGH_VOL {hv_state.replace('_', ' ')}: no signal"] += 1
                if not fired:
                    d += timedelta(days=1)
                    continue
                signals += 1
                if var.get("slow_trend_filter") and fired["direction"] in ("up", "down"):
                    slow = _slow_trend_before(data[src]["daily"], iso)
                    if slow is None or slow != fired["direction"]:
                        skipped["against the 20/250-day trend" if slow else "20/250-day trend not ready"] += 1
                        d += timedelta(days=1)
                        continue
                exps = store.expiries(symbol, iso)
                if not exps:
                    skipped["no option file that day"] += 1
                    d += timedelta(days=1)
                    continue
                ccfg = {**vcfg, **high_vol_sizing(hv_state, cfg)} if hv_state else vcfg
                # 11 Dec 2026: price the entry at the signal time — the previous session's chain re-priced
                # with Black-76 at the index level of the signal bar — instead of on today's closing prices.
                prev_iso = prev_session(d).isoformat()
                prev_close = close_before(data[src]["daily"], iso)
                ratio = fired_level / prev_close if prev_close else None
                prev_exps = [e for e in store.expiries(symbol, prev_iso) if e >= iso] if ratio else []
                vol_chains: dict[str, list[dict]] = {}

                def at_signal(day, e, _p=prev_iso, _r=ratio, _at=fired_at, _vc=vol_chains):
                    base_chain = repaired_chain(symbol, _p, e)
                    _vc[e] = base_chain
                    return chain_at(base_chain, _r, _at, e, rate) if base_chain else []

                pricing = "signal_time"
                c = sp_mod.candidate(symbol, d, ccfg, at_signal, lambda day: prev_exps,
                                     eff, store.vix_on(prev_iso)) if prev_exps and condor != "close" else None
                if c is None or (not c["ok"] and not vol_chains.get(c.get("expiry") or "")):
                    pricing = "day_close"          # no usable previous chain: the old end-of-day pricing
                    c = sp_mod.candidate(symbol, d, ccfg, lambda day, e: store.chain(symbol, day, e),
                                         lambda day: exps, eff, store.vix_on(iso))
                # 17 Dec 2026: live refuses these (blocked_strategies, e.g. no NIFTY bear call in STRONG_DOWN)
                if why := sp_mod.blocked_strategy(symbol, regime, c.get("strategy"), vcfg):
                    skipped[f"blocked: {why}"] += 1
                    d += timedelta(days=1)
                    continue
                if c["ok"]:                        # spreads that opened (refused ones were counted as "day_close")
                    pricing_counts[pricing] += 1
                if not c["ok"]:
                    low_credit += (c.get("reason") or "").startswith("credit ")
                    skipped[sp_mod._skip_key(c["reason"], c.get("strategy"))] += 1
                    d += timedelta(days=1)
                    continue
                book = {k: c[k] for k in ("symbol", "signal_date", "expiry", "strategy", "legs", "credit", "width",
                                          "lot_size", "lots", "regime", "vix", "exit_by")}
                book.update(direction=fired["direction"], invalid=fired.get("invalid"), signal_ts=fired["signal_ts"],
                            regime=f"HIGH_VOL {hv_state.replace('_', ' ')}" if hv_state else label,
                            days_to_expiry=(date.fromisoformat(c["expiry"]) - d).days, entry_pricing=pricing,
                            entry_at=fired_at.isoformat(timespec="minutes"))
                book["_entry_at"] = fired_at
                book["_vol_chain"] = (vol_chains.get(c["expiry"]) if pricing == "signal_time"
                                      else repaired_chain(symbol, prev_iso, c["expiry"]))
                if condor == "close":              # opened on the closing prices: followed from the next day
                    book["_vol_chain"] = repaired_chain(symbol, iso, c["expiry"])
                    d += timedelta(days=1)
                    continue
                closed = follow(book, iso, src, entry_day=True)     # the rest of the entry day
                if closed:
                    trades.append(closed)
                    book = None
                d += timedelta(days=1)
            if book:
                skipped["still open at the end"] += 1
        results.append({"variant": var, "signals": signals, "trades": trades, "skipped": dict(skipped),
                        "first_day": first_day, "pricing": dict(pricing_counts), "low_credit": low_credit})

    def stats(rows: list[dict]) -> dict:
        s = sp_mod._stats(rows)
        if not rows:
            return s
        gains = sum(x["pnl_r"] for x in rows if x["pnl_r"] > 0)
        losses = -sum(x["pnl_r"] for x in rows if x["pnl_r"] < 0)
        # SENSEX is timed on NIFTY's bars, so one signal often opens two trades: that is one bet
        return {**s, "bets": len({(x["signal_ts"], x["direction"]) for x in rows}), "profit_factor": round(gains / losses, 2) if losses else None,
                "total_inr": round(sum(x["pnl_inr"] for x in rows), 0),
                "avg_inr": round(sum(x["pnl_inr"] for x in rows) / len(rows), 0)}

    def per_week(n: int, first: date | None, last: date) -> float | None:
        """Trades per week over the days the variant could trade (10 Dec 2026)."""
        if first is None or last < first:
            return None
        return round(n / max(((last - first).days + 1) / 7, 1e-9), 2)

    out_rows = []
    for r in results:
        t = r["trades"]
        firsts = r["first_day"]
        first_all = min(firsts.values()) if firsts else None
        sym_stats = {}
        for s_ in symbols:
            rows_s = [x for x in t if x["symbol"] == s_]
            sym_stats[s_] = {**stats(rows_s), "per_week": per_week(len(rows_s), firsts.get(s_), end)}
        row = {"name": r["variant"]["name"], "pullback_touch_atr": r["variant"]["pullback_touch_atr"],
               "pullback_bars": r["variant"]["pullback_bars"],
               "options": {k: r["variant"][k] for k in OPTION_KEYS if k in r["variant"]},
               "signal_days": r["signals"], "low_credit": r["low_credit"], "all": {**stats(t), "per_week": per_week(len(t), first_all, end)},
               "by_symbol": sym_stats,
               "by_regime": {k: stats([x for x in t if x.get("regime") == k])
                             for k in sorted({x.get("regime") or "?" for x in t})},
               "by_days_to_expiry": {str(k): stats([x for x in t if x.get("days_to_expiry") == k])
                                     for k in sorted({x.get("days_to_expiry") for x in t if x.get("days_to_expiry") is not None})},
               "by_exit": {k: stats([x for x in t if x["exit_reason"] == k])
                           for k in sorted({x["exit_reason"] for x in t})},
               "entry_pricing": r["pricing"],
               "by_stop_check": {k: stats([x for x in t if (x.get("stop_check") or "close").split(" ")[0] == k])
                                 for k in sorted({(x.get("stop_check") or "close").split(" ")[0] for x in t})},
               "skipped": dict(sorted(r["skipped"].items(), key=lambda kv: -kv[1])),
               "trades": [{k: x.get(k) for k in ("symbol", "signal_ts", "strategy", "regime", "days_to_expiry", "credit",
                                                 "width", "entry_pricing", "exit_date", "exit_reason", "stop_check",
                                                 "pnl_r", "pnl_inr", "signal_date", "direction")} for x in (t if full_trades else t[-60:])]}
        if split_date:
            cut = split_date.isoformat()
            row["by_period"] = {"train": stats([x for x in t if x["signal_date"] < cut]),
                                "test": stats([x for x in t if x["signal_date"] >= cut])}
            if r["variant"].get("unstable") or r["variant"].get("high_vol"):   # the extra days on their own
                extra = [x for x in t if (x.get("regime") or "").startswith(("UNSTABLE", "HIGH_VOL"))]
                row["by_regime"][f"extra days · before {cut}"] = stats([x for x in extra if x["signal_date"] < cut])
                row["by_regime"][f"extra days · from {cut}"] = stats([x for x in extra if x["signal_date"] >= cut])
        out_rows.append(row)
    return {"status": "ok", "start": start.isoformat(), "end": end.isoformat(),
            "split_date": split_date.isoformat() if split_date else None, "coverage": coverage,
            "variants": out_rows,
            "limitations": [
                "Entries are priced at the signal time: the previous session's option chain re-priced with Black-76 "
                "at the signal bar's index level (each strike keeps its implied volatility). An intraday IV change is "
                "not modelled. Where no previous chain is stored the entry falls back to the day's closing prices "
                "(see entry pricing).",
                "Take profit, stop and the invalidation are checked on each 1H open/close of the index with the legs "
                "re-priced the same way (from the signal onwards on the entry day; no invalidation exit on the entry "
                "day while hold_entry_day is on), then on the day's closing chain. Hourly values are estimates.",
                "1H bars before the stored 1H history are built from 5- or 10-minute bars.",
                "Only days with stored 1H and 15-minute (or 5-minute) index bars can signal — see coverage.",
                "RBI/Budget before expiry blocks the spread here (live opens it at half size).",
                "SENSEX uses NIFTY's bars and regime; BANKNIFTY needs its own 15-minute/5-minute history.",
                "Days to expiry are calendar days; the trade-count preset tests NIFTY and SENSEX only.",
                "HIGH_VOL rules: VIX is that day's close; an RBI/Budget before expiry blocks the spread here.",
                "The first signal of an index's day decides that day; live keeps scanning after a spread was refused.",
                "The 4H check test leaves out iron condors, which never use that check.",
                "Iron condor test: sideways days only, on 1H bars (built from 10-minute bars where no 1H bars are stored); "
                "one condor per index at a time, while live can hold more than one from different days; the portfolio "
                "limit is not applied. Setting 4 uses the day's closing prices and a regime that includes that day.",
                "Costs: the research cost model."]}


# --- background job --------------------------------------------------------------------------------

def status() -> dict:
    with _lock:
        return dict(_state)


def start_job(start: date, end: date, variants: list[dict] | None, split_date: date | None,
              symbols: list[str] | None = None) -> dict:
    with _lock:
        if _state["status"] == "running":
            return {"status": "busy"}
        _state.update(status="running", progress="starting", result=None, error=None)

    def progress(msg: str) -> None:
        with _lock:
            _state["progress"] = msg

    def body() -> None:
        try:
            res = run(start, end, variants, split_date, symbols=symbols, progress=progress)
            with _lock:
                _state.update(status="done", result=res, progress=None)
        except Exception as exc:  # report, don't crash the server
            log.exception("spread trigger backtest failed")
            with _lock:
                _state.update(status="error", error=f"{type(exc).__name__}: {exc}", progress=None)

    threading.Thread(target=body, name="spread-mtf-backtest", daemon=True).start()
    return {"status": "started"}
