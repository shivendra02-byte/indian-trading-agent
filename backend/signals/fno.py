"""Hourly scans: NSE futures (stock + index) and MCX minis.

Runs after each completed 1h candle (scheduler jobs ``scan:nse_1h`` and
``scan:mcx_1h``). Entry TF 1h on the traded contract; context 4H (resampled
from 1h) and daily. Same rule engine, scoring and journal as cash swing, plus
the futures-specific hard filters:

* F&O ban (stock futures) — banned or unknown → no trade
* Liquidity — live bid-ask spread ≤ 0.1% from a Kite quote; unverifiable → no trade
* Daily trend must not be against the trade (4H is the scored higher timeframe)
* Sizing — if 1 lot risks more than 1% (₹10,000) → no trade
* Events — RBI/Budget/results within 3 trading days of entry (NSE); US CPI / FOMC
  (gold, silver) and US inventory windows (crude, gas) at entry (MCX)
* Timing — no signal whose entry window would start in the last 30 minutes

Entries: limit at the signal close, valid for the next 2 hourly bars.
Exits: target, stop, or the managed stop from the instrument config (breakeven at 1R, then a
1.5 ATR trailing stop since 30 Nov 2026, was 2 ATR); no time stop (agreed 23 Nov 2026). Never held past the session before expiry.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from backend.decision.config import get_config, lots_within_risk
from backend.journal.store import add_records as journal_add
from backend.journal.tracker import track_open_records
from backend.marketdata.candles import bars_for_timeframe, get_candles, resample_hours
from backend.marketdata import splits
from backend.marketdata.stitch import stitched_hourly
from backend.marketdata.instruments import active_future, ban_status, fno_universe, spot_instrument
from backend.signals import rel_strength
from backend.marketdata.store import MCX_UNDERLYINGS, SCANNED_INDICES
from backend.signals import events, expansion, liquidity_sweep, mcx_engine, mcx_trend, reversal, rsi_extreme
from backend.signals.cash_swing import (
    _finish_run, _save, _start_run, data_quality, ensure_scan_tables, expected_last_daily_bar,
)
from backend.signals.indicators import atr as _atr
from backend.signals.regime import current_regime
from backend.signals import funnel as scan_funnel
from backend.signals import near_miss
from backend.signals.selection import choose_shortlist, open_counts, second_trade
from backend.signals.setups import (
    _relative_strength_points, apply_blocked_setups, drop_duplicate_levels, evaluate, htf_trend, labelled_reasons, min_score, stage,
)
from backend.system_state import is_paused
from tradingagents.utils.market_calendar import IST, MCX, NSE, session_windows

GROUPS = {"nse": "fno_1h", "mcx": "mcx_1h"}
SEGMENTS = {"nse": ("stock_futures", "index_futures"), "mcx": ("mcx",)}


def _last_atr(daily: list[dict] | None) -> float | None:
    """Daily ATR(14) of the last stored bar (the book's ``min_stop_daily_atr`` floor)."""
    if not daily or len(daily) < 15:
        return None
    return _atr(daily, 14)[-1]


def _inst(segment: str):
    return get_config().instrument(segment)


def _x(segment: str, key: str, default):
    return (_inst(segment).model_extra or {}).get(key, default)


def risk_per_trade() -> float:
    g = get_config().global_
    return g.capital * g.risk.risk_per_trade_pct / 100


def breakdown_shorts(segment: str) -> dict | None:
    """MCX breakdown shorts (agreed 25 Nov 2026): ``instruments.<segment>.breakdown_shorts``
    in the YAML, or None when absent/disabled."""
    cfg = _x(segment, "breakdown_shorts", None)
    return cfg if cfg and cfg.get("enabled") else None


def mcx_value_per_point() -> dict[str, float]:
    """₹ value of a 1-point move per lot (MCX quotes per 10 g / kg / barrel / mmBtu)."""
    return _x("mcx", "value_per_point", {})


def _now() -> datetime:
    return datetime.now(IST).replace(tzinfo=None)


def exchange_days_after(exchange: str, start: date, n: int) -> list[date]:
    out, d = [], start
    while len(out) < n:
        d += timedelta(days=1)
        if session_windows(exchange, d):
            out.append(d)
    return out


def last_session_before(exchange: str, expiry: date, today: date) -> date:
    """Last trading session before ``expiry`` (futures are never held on/after expiry)."""
    d = expiry - timedelta(days=1)
    while d > today and not session_windows(exchange, d):
        d -= timedelta(days=1)
    return max(d, today)


def _last_scan_note(segment_key: str) -> str:
    from backend.signals.cash_swing import latest_run
    run = latest_run(segment=segment_key)
    return f" Last scan: {run['started_at'][:16].replace('T', ' ')} ({run['status']})." if run else ""


def closed_reason(exchange: str, now: datetime, segment_key: str) -> str:
    """Why "Run now" can't scan on a closed day (asked 24 Nov 2026). An hourly signal from the
    last session's final bar would have its entry window already over, so nothing is re-scanned."""
    from tradingagents.utils.market_calendar import holiday_name
    d, nxt = now.date(), now.date() + timedelta(days=1)
    while not session_windows(exchange, nxt):
        nxt += timedelta(days=1)
    first = datetime.combine(nxt, session_windows(exchange, nxt)[0][0]) + timedelta(hours=1)
    why = holiday_name(d) if d.weekday() < 5 else "weekend"
    return (f"{exchange} closed today ({why or 'holiday'}). An hourly scan needs a completed bar of today's "
            f"session; the next one is after the bar ending {first:%a %d %b %H:%M}.{_last_scan_note(segment_key)}")


def waiting_reason(exchange: str, now: datetime, segment_key: str) -> str:
    """No completed hourly bar yet today: say when the first one closes."""
    from backend.scheduler import CANDLE_BUFFER
    windows = session_windows(exchange, now.date())
    start, close = windows[0]
    first = min(datetime.combine(now.date(), start) + timedelta(hours=1), datetime.combine(now.date(), close))
    partial = " (morning session closed today)" if exchange == MCX and start >= time(17, 0) else ""
    return (f"no completed hourly bar yet{partial}; the first bar closes at {first:%H:%M}, "
            f"scan from about {first + CANDLE_BUFFER:%H:%M}.{_last_scan_note(segment_key)}")


def latest_hourly_bar_start(exchange: str, now: datetime) -> datetime | None:
    """Start time of the last completed 1h bar today (Kite stamps bars by start)."""
    from backend.scheduler import CANDLE_BUFFER, bar_ends
    ends = [e for e in bar_ends(exchange, "60minute", now.date()) if e + CANDLE_BUFFER <= now]
    if not ends:
        return None
    end = ends[-1]
    for open_t, close_t in session_windows(exchange, now.date()):
        start = datetime.combine(now.date(), open_t)
        while start + timedelta(hours=1) < end:
            start += timedelta(hours=1)
        if start < end <= datetime.combine(now.date(), close_t):
            return start
    return None


def hourly_quality(bars: list[dict], expected_start: datetime, exchange: str, need_oi: bool,
                   min_bars: int = 60) -> str | None:
    if len(bars) < min_bars:
        return f"only {len(bars)} hourly bars (need {min_bars})"
    last = datetime.fromisoformat(bars[-1]["ts"])
    if last != expected_start:
        return f"stale data: last hourly bar {last:%Y-%m-%d %H:%M}, expected {expected_start:%H:%M}"
    if not bars[-1].get("volume"):
        return "no volume on the last bar"
    if need_oi and not bars[-1].get("oi"):
        return "no open interest on the last bar"
    # No missing bars over the last 20: consecutive bars within a day are 1h apart.
    recent = [datetime.fromisoformat(b["ts"]) for b in bars[-20:]]
    for a, b in zip(recent, recent[1:]):
        if a.date() == b.date() and b - a != timedelta(hours=1):
            return f"missing hourly bar after {a:%Y-%m-%d %H:%M}"
    return None


def oi_signal(bars: list[dict], n: int = 3) -> dict:
    first, last = bars[-n - 1], bars[-1]
    oi_change = 100 * (last["oi"] / first["oi"] - 1) if first.get("oi") and last.get("oi") is not None else None
    return {"change_pct": round(oi_change, 2) if oi_change is not None else None,
            "price_change": last["close"] - first["close"]}


def check_spreads(client, tradingsymbols: list[str]) -> dict[str, float | None]:
    """Bid-ask spread % per 'EXCHANGE:SYMBOL' from one Kite quote call; None if unavailable."""
    if not tradingsymbols:
        return {}
    try:
        quotes = client.quote(tradingsymbols)
    except Exception:
        return {s: None for s in tradingsymbols}
    out = {}
    for sym in tradingsymbols:
        depth = (quotes.get(sym) or {}).get("depth") or {}
        try:
            bid = depth["buy"][0]["price"]
            ask = depth["sell"][0]["price"]
            mid = (bid + ask) / 2
            out[sym] = round(100 * (ask - bid) / mid, 4) if bid > 0 and ask > 0 else None
        except (KeyError, IndexError, TypeError, ZeroDivisionError):
            out[sym] = None
    return out


def _instruments(group: str, today: date) -> list[dict]:
    """(segment, symbol, contract row, spot row or None, value per point, ban)."""
    out = []
    if group == "nse":
        ban = ban_status(today)
        banned = set(ban["symbols"])
        for stock in fno_universe(today):
            fut = active_future(stock["symbol"], today=today)
            if not fut:
                continue
            out.append({"segment": "stock_futures", "symbol": stock["symbol"], "contract": fut,
                        "spot": spot_instrument(stock["symbol"]), "value_per_point": fut["lot_size"],
                        "ban": "unknown" if ban["status"] != "ok" else stock["symbol"] in banned})
        for name in SCANNED_INDICES:
            fut = active_future(name, today=today)
            if fut:
                out.append({"segment": "index_futures", "symbol": name, "contract": fut,
                            "spot": spot_instrument(name), "value_per_point": fut["lot_size"], "ban": False})
    else:
        for name in MCX_UNDERLYINGS:
            fut = active_future(name, segment="MCX-FUT", today=today)
            if fut:
                out.append({"segment": "mcx", "symbol": name, "contract": fut, "spot": None,
                            "value_per_point": mcx_value_per_point()[name], "ban": False})
    return out


def stock_rs_ranks(instruments: list[dict], nifty_daily: list[dict], cfg: dict) -> dict[str, dict]:
    """Relative-strength ranks of every stock-futures instrument of this scan (18 Dec 2026), on the
    stored spot daily bars (completed sessions only: today's daily bar is stored after the close)."""
    today = _now().date().isoformat()
    daily = {}
    for i in instruments:
        if i["segment"] == "stock_futures" and i.get("spot"):
            bars = get_candles(i["spot"]["instrument_token"], "day", limit=int(cfg["lookback_days"]) + 40)
            daily[i["symbol"]] = [b for b in bars if b["ts"][:10] < today]
    bench = [b for b in nifty_daily if b["ts"][:10] < today]
    return rel_strength.ranks_for_day(daily, bench, cfg)


def _min_daily_bars() -> int:
    from backend.marketdata.jobs import _min_daily_bars as need
    return need()


def usable_volume(segment: str, hourly: list[dict], contract: dict, spot_1h: list[dict] | None) -> list[dict]:
    """The contract's 1H bars with a volume that can be compared across a contract change (28 Dec 2026: right
    after one, normal volume looked 10-100x too high because the new contract had hardly traded before).
    Stocks: the share's own volume, as in the backtests. Index futures (the index has no volume): bars from before
    this contract became the traded one carry the volume of the contract that was traded then (1 Jan 2027: they had
    none, so for 4 sessions after each change the signal hour was compared with all hours of the day and a normal
    opening hour read 2.3x). A bar without a usable volume carries None; with fewer than 5 earlier bars of the
    signal's own hour its volume can't be judged and is None too, which fails a hard volume check."""
    if segment == "stock_futures":
        spot = {b["ts"]: b.get("volume") for b in spot_1h or []}
        return [{**b, "volume": spot.get(b["ts"])} for b in hourly]
    if not contract.get("expiry"):
        return hourly
    from backend.marketdata.instruments import front_since, index_front_volume
    first = front_since(date.fromisoformat(str(contract["expiry"])[:10])).isoformat()
    before = {b["ts"][:10] for b in hourly if b["ts"][:10] < first}
    old = index_front_volume(contract["name"], before) if before and contract.get("name") else {}
    bars = [b if b["ts"][:10] >= first else {**b, "volume": old.get(b["ts"])} for b in hourly]
    if bars and sum(1 for b in bars[:-1] if b["ts"][11:16] == bars[-1]["ts"][11:16] and b.get("volume")) < 5:
        bars[-1] = {**bars[-1], "volume": None}
    return bars


def run_hourly_scan(group: str, now: datetime | None = None, client=None, force: bool = False) -> dict:
    if group not in GROUPS:
        raise ValueError(group)
    segment_key = GROUPS[group]
    exchange = NSE if group == "nse" else MCX
    ensure_scan_tables()
    now = now or _now()
    tracked = track_open_records()
    lead = SEGMENTS[group][0]
    if not any(_inst(seg).enabled for seg in SEGMENTS[group]):
        return {"status": "skipped", "reason": f"{group} scans disabled in config", "tracking": tracked}
    if is_paused():
        return {"status": "skipped", "reason": "paused", "tracking": tracked}
    windows = session_windows(exchange, now.date())
    if not windows:
        return {"status": "skipped", "reason": closed_reason(exchange, now, segment_key), "tracking": tracked}
    bar_start = latest_hourly_bar_start(exchange, now)
    if bar_start is None:
        return {"status": "skipped", "reason": waiting_reason(exchange, now, segment_key), "tracking": tracked}
    signal_end = min(bar_start + timedelta(hours=1), datetime.combine(now.date(), windows[-1][1]))
    last_min = int(_x(lead, "no_entry_last_minutes", 30))
    first_min = int(_x(lead, "no_entry_first_minutes", 15))
    cutoff = datetime.combine(now.date(), windows[-1][1]) - timedelta(minutes=last_min)
    if signal_end >= cutoff and not force:
        return {"status": "skipped", "reason": f"entry window would start in the last {last_min} minutes",
                "tracking": tracked}
    if signal_end < datetime.combine(now.date(), windows[0][0]) + timedelta(minutes=first_min):
        return {"status": "skipped", "reason": f"inside the first {first_min} minutes", "tracking": tracked}

    run_id = _start_run(now.date().isoformat(), now, segment=segment_key)
    hold = exchange_days_after(exchange, now.date() - timedelta(days=1), _inst(lead).hold_trading_days)
    daily_expected = expected_last_daily_bar(now) if exchange == NSE else None

    regime_nse = None
    market_note = None
    nifty_daily: list[dict] = []
    if exchange == NSE:
        nifty = spot_instrument("NIFTY")
        nifty_daily = get_candles(nifty["instrument_token"], "day", limit=300) if nifty else []
        problem = data_quality(nifty_daily, daily_expected, need_volume=False) if nifty else "NIFTY instrument missing"
        if problem:
            return _finish_run(run_id, "blocked", {"reason": f"NIFTY data: {problem}", "tracking": tracked})
        market = events.market_events_between(hold[0], hold[-1], kinds=("RBI", "BUDGET"))
        if not market["verified"]:
            return _finish_run(run_id, "blocked", {"reason": "event calendar not verified for the holding window"})
        if market["events"]:
            names = ", ".join(f"{e['event']} {e['date']}" for e in market["events"])
            # 25 Nov 2026: like cash swing, NSE futures no longer stop for RBI/Budget inside the hold
            # (instruments.<x>.event_block: false); the event is named on every candidate instead.
            if any(_x(seg, "event_block", True) for seg in ("stock_futures", "index_futures")):
                return _finish_run(run_id, "blocked", {"reason": f"event inside the holding window: {names}",
                                                       "tracking": tracked})
            market_note = f"{names} inside the holding window"
        regime_nse = current_regime(nifty_daily)
    from backend.signals import volatility   # 9 Dec 2026: own + market volatility state (off live)
    vol_nifty = (volatility.current(get_candles(nifty["instrument_token"], "day", limit=450))
                 if exchange == NSE and nifty and any(volatility.applies(s_) for s_ in ("stock_futures", "index_futures"))
                 else None)

    instruments = [i for i in _instruments(group, now.date()) if _inst(i["segment"]).enabled]
    if not instruments:
        return _finish_run(run_id, "blocked", {"reason": "no active contracts (instrument master missing)"})
    repaired = None
    if exchange == MCX and any(len(get_candles(i["contract"]["instrument_token"], "day", limit=300))
                               < _min_daily_bars() for i in instruments):
        # 24 Nov 2026: short continuous daily history blocked every MCX contract — download it again
        try:
            from backend.marketdata.jobs import repair_continuous_job
            repaired = repair_continuous_job(client, exchanges=(MCX,))
        except Exception as exc:
            repaired = {"status": "error", "reason": type(exc).__name__}

    rs_cfg = rel_strength.settings(_inst("stock_futures").model_extra) if exchange == NSE else {"enabled": False}
    rs_ranks = stock_rs_ranks(instruments, nifty_daily, rs_cfg) if rs_cfg["enabled"] else {}
    rows: list[dict] = []
    levels: dict[tuple[str, str], int] = {}   # 10 Dec 2026: how far each instrument got (scan funnel)
    for inst in instruments:
        sym, contract, seg = inst["symbol"], inst["contract"], inst["segment"]
        levels[(seg, sym)] = 0
        icfg = _inst(seg)
        base = {"symbol": sym, "segment": seg, "token": contract["instrument_token"],
                "tradingsymbol": contract["tradingsymbol"]}

        def reject(reason: str) -> None:
            rows.append({**base, "valid": False, "reject_reason": reason,
                         "stages": [stage("eligibility", "fail", reason)]})

        if inst["ban"] is True:
            reject("in F&O ban")
            continue
        if inst["ban"] == "unknown":
            reject("F&O ban list not verified today")
            continue
        if seg == "stock_futures" and (why := splits.waiting(sym)):     # 31 Dec 2026
            reject(why)
            continue
        if seg == "mcx":   # 1 Dec 2026: earlier contracts stitched in front after a roll (marketdata/stitch.py)
            hourly_long = stitched_hourly(sym, contract, limit=1300)
            hourly = hourly_long[-400:]
        else:
            hourly_long = hourly = get_candles(contract["instrument_token"], "60minute", limit=400)
        problem = hourly_quality(hourly, bar_start, exchange, need_oi=True, min_bars=icfg.min_primary_bars)
        if problem:
            reject(problem)
            continue
        if exchange == NSE:
            daily = get_candles(inst["spot"]["instrument_token"], "day", limit=300) if inst["spot"] else []
            # Index spot has no volume on Kite; stocks' spot volume is still checked.
            problem = (data_quality(daily, daily_expected, need_volume=seg != "index_futures")
                       if inst["spot"] else "no spot instrument")
            regime = regime_nse
        else:
            daily = get_candles(contract["instrument_token"], "day", limit=300)
            need = _min_daily_bars()
            problem = None if len(daily) >= need else \
                f"only {len(daily)} daily bars of {contract.get('tradingsymbol') or sym} (need {need}; " \
                f"Kite's continuous daily history came back short)"
            if not problem and (now.date() - date.fromisoformat(daily[-1]["ts"][:10])).days > 4:
                problem = f"stale daily bars (last {daily[-1]['ts'][:10]})"
            mcx_st = mcx_engine.settings(icfg.model_extra)
            # the commodity's own daily regime (live) or its 4H regime (regime_timeframe: 4h, 1 Dec 2026)
            regime = mcx_engine.regime_for(mcx_st, daily, hourly_long) if not problem else None
        if problem:
            reject(f"daily data: {problem}")
            continue
        results_note = None
        if seg == "stock_futures":
            if _x(seg, "results_check", True):
                ok, why = events.results_clear(sym, hold[0], hold[-1], now.date())
                if not ok:
                    reject(why)
                    continue
            else:   # 25 Nov 2026: no results check for futures; the date is shown in the alert instead
                results_note = events.results_note(sym, hold[0], hold[-1])
        if seg == "mcx":
            blocked, why = events.mcx_event_block(sym, signal_end)
            if blocked:
                reject(why)
                continue
        eligibility = stage("eligibility", "pass")
        oi = oi_signal(hourly)
        spot_1h = get_candles(inst["spot"]["instrument_token"], "60minute", limit=400) if exchange == NSE else None
        if exchange == NSE:
            hourly = usable_volume(seg, hourly, contract, spot_1h)

        context = {"day": daily}
        token = contract["instrument_token"]

        def tf_bars(tf: str, _long=hourly_long, _token=token) -> list[dict]:
            if seg == "mcx" and tf in ("2h", "4h"):   # from the stitched 1H series (roll fix, 1 Dec 2026)
                return resample_hours(_long, exchange, int(tf[0]))[-300:]
            return bars_for_timeframe(_token, tf, exchange)

        htf_bars = tf_bars(icfg.scored_htf or "4h") if icfg.scored_htf not in context \
            else context[icfg.scored_htf]
        confirmations = {tf: tf_bars(tf) for tf in icfg.confirmation_tfs if tf != icfg.scored_htf}
        rs = None
        if seg == "stock_futures":
            rs = {d: _relative_strength_points(daily, nifty_daily, 1 if d == "long" else -1)
                  for d in ("long", "short")}
        context_bars = {tf: context.get(tf) or tf_bars(tf) for tf in icfg.context_must_not_oppose}
        must_not_oppose = {tf: htf_trend(b) or 0.0 for tf, b in context_bars.items()}
        candidates = evaluate(hourly, htf_bars, regime["regime"], directions=tuple(icfg.directions),
                              is_stock=seg == "stock_futures", rs_override=rs, oi=oi,
                              confirmations=confirmations, context=context_bars,
                              min_primary_bars=icfg.min_primary_bars,
                              stock_regime=current_regime(daily)["regime"] if daily else None,
                              breakdown_shorts=breakdown_shorts(seg),
                              # per-book strict / scored (2 Dec 2026: NSE futures scored, MCX strict)
                              selection_mode=(icfg.model_extra or {}).get("selection_mode"),
                              require_permission=bool((icfg.model_extra or {}).get("shortlist_requires_permission")),
                              book=seg, daily_atr=_last_atr(daily), htf_label=icfg.scored_htf or "4h")
        # setups no longer tracked in this book (stock futures, 28 Dec 2026); backtests still test them
        off = set((icfg.model_extra or {}).get("tracking_off") or ())
        candidates = [c for c in candidates if c["setup"] not in off]
        # per-book setup blocks, e.g. no breakout longs in a SIDEWAYS NIFTY (experiment, 2 Dec 2026)
        apply_blocked_setups(candidates, (icfg.model_extra or {}).get("blocked_setups"), regime["regime"], sym)
        if seg == "stock_futures":   # 18 Dec 2026: longs in the strongest stocks vs NIFTY, shorts in the weakest
            rel_strength.apply(candidates, rs_ranks.get(sym), rs_cfg)
        drop_duplicate_levels(candidates)   # 4 Dec 2026: the same order found by two setups counts once
        nm_cfg = near_miss.settings(seg)
        if nm_cfg["enabled"]:   # 7 Dec 2026: re-check with the context checks as score penalties
            relaxed = evaluate(hourly, htf_bars, regime["regime"], directions=tuple(icfg.directions),
                               is_stock=seg == "stock_futures", rs_override=rs, oi=oi,
                               confirmations=confirmations, context=context_bars,
                               min_primary_bars=icfg.min_primary_bars,
                               stock_regime=current_regime(daily)["regime"] if daily else None,
                               breakdown_shorts=breakdown_shorts(seg), selection_mode="scored",
                               require_permission=False, htf_mode="penalty", book=seg,
                               daily_atr=_last_atr(daily), htf_label=icfg.scored_htf or "4h")
            relaxed = [c for c in relaxed if c["setup"] not in off]
            apply_blocked_setups(relaxed, (icfg.model_extra or {}).get("blocked_setups"), regime["regime"], sym)
            if seg == "stock_futures":
                rel_strength.apply(relaxed, rs_ranks.get(sym), rs_cfg)
            drop_duplicate_levels(relaxed)
            candidates += near_miss.pick(candidates, relaxed, nm_cfg["min_score"])
        trend_cfg = mcx_trend.config_for(icfg.model_extra)
        if trend_cfg:   # 4H trend → 2H pullback → 1H trigger (MCX live; NSE futures shadow — 25 Nov 2026)
            # MCX: the commodity's own regime (as above). NSE: the stock / index's own daily regime.
            own = regime if seg == "mcx" else (current_regime(daily, high_vol_trend=True) if daily else
                                                 {"regime": "UNSTABLE"})
            found = mcx_trend.candidates(
                hourly, confirmations.get("2h") or tf_bars("2h"), htf_bars, own,
                must_not_oppose.get("day"), directions=tuple(icfg.directions), oi=oi, cfg=trend_cfg,
                min_primary_bars=icfg.min_primary_bars, setup_name=trend_cfg.get("setup_name", mcx_trend.SETUP))
            if seg == "mcx":   # 17 Dec 2026: blocks reach every live MCX setup (shadow on NSE: left as it was)
                apply_blocked_setups(found, (icfg.model_extra or {}).get("blocked_setups"), regime["regime"], sym)
            candidates += found
        rev_cfg = reversal.config_for(icfg.model_extra)
        if rev_cfg:   # stretch → exhaustion → 1H structure break, daily-stage filtered (shadow, 25 Nov 2026)
            own = regime["regime"] if regime else None
            candidates += reversal.candidates(hourly, daily, rev_cfg, directions=tuple(icfg.directions), regime=own)
        rsi_cfg = rsi_extreme.config_for(icfg.model_extra)
        if rsi_cfg:   # daily RSI extreme → 1H reversal, faded both ways (shadow, 6 Dec 2026)
            found = rsi_extreme.candidates(hourly, daily, rsi_cfg, directions=tuple(icfg.directions),
                                           regime=regime["regime"] if regime else None)
            if seg == "mcx":
                apply_blocked_setups(found, (icfg.model_extra or {}).get("blocked_setups"), regime["regime"], sym)
            candidates += found
        exp_cfg = expansion.config_for(icfg.model_extra) if seg == "mcx" else None
        if exp_cfg:   # coil → breakout with volume, only in an UNSTABLE 4H regime (live, 18 Dec 2026)
            found = expansion.candidates(hourly, exp_cfg, directions=tuple(icfg.directions),
                                         own_regime=regime["regime"] if regime else None)
            apply_blocked_setups(found, (icfg.model_extra or {}).get("blocked_setups"), regime["regime"], sym)
            candidates += found
        if seg == "mcx":   # 4H regime: the daily chart as background (block strongly against / half risk)
            mcx_engine.apply_daily_context(candidates, mcx_st, regime, daily)
        sweep_cfg = liquidity_sweep.config_for(icfg.model_extra)
        if sweep_cfg:   # liquidity sweep + reclaim (shadow, 14 Dec 2026; stock futures + MCX, no index futures)
            # range fade: the instrument's own regime (MCX: the commodity's, NSE: the stock's daily)
            own = regime["regime"] if seg == "mcx" else (current_regime(daily)["regime"] if daily else None)
            sweeps = liquidity_sweep.candidates(hourly, daily, sweep_cfg, directions=tuple(icfg.directions),
                                                volume_bars=spot_1h,
                                                own_regime=own, regime=regime["regime"] if regime else None,
                                                nse=exchange == NSE)
            for c in sweeps:   # its own exit (28 Dec 2026: no early exit), kept with the journal record
                c["exit_rule"] = liquidity_sweep.exit_rule(seg, sweep_cfg)
            candidates += sweeps
        vol_on = volatility.applies(seg)
        if vol_on:
            if exchange == NSE:   # the stock / index's own daily state; NIFTY's as the market
                own = volatility.current(get_candles(inst["spot"]["instrument_token"], "day", limit=450))
                market = vol_nifty
            else:                 # MCX: the commodity's own 4H state; its daily state as the market
                own = volatility.current(mcx_engine.completed(hourly_long, 4))
                market = volatility.current(get_candles(contract["instrument_token"], "day", limit=450))
            for c in candidates:
                if c.get("trackable"):
                    volatility.tag(c, own, market)
        for c in candidates:
            note = "; ".join(n for n in ((market_note if exchange == NSE else None), results_note,
                                        volatility.note(c) if vol_on else None) if n)
            if note:
                c["event_note"] = note
        trackable = []
        levels[(seg, sym)] = scan_funnel.best(candidates, lambda st, _s=seg: get_config().global_.is_shadow(_s, st))
        for c in candidates:
            c["stages"] = [eligibility, *c.get("stages", [])]
            if not c.get("trackable"):
                continue
            lot_risk = c["risk_per_unit"] * inst["value_per_point"]
            # daily trend against a 4H-regime trade, and (9 Dec 2026) the volatility state: sized as if
            # the lot risked 1/mult as much
            c["size_mult"] = volatility.combined_size_mult(c)
            lots, size_note = lots_within_risk(seg, lot_risk / (c["size_mult"] or 1.0), sym)
            if lots < 1 and size_note:      # per-symbol ₹ cap (SILVERM ₹15,000, agreed 26 Nov 2026)
                # never shortlisted or alerted, but journaled (1 lot) so the post-mortem shows what was skipped
                c.pop("near_miss", None)   # a near miss that can't be sized is a plain soft reject
                c.update(valid=False, reject_reason=f"skipped: {size_note}", lots=1,
                         lot_risk_pct=round(100 * lot_risk / get_config().global_.capital, 2))
                c["stages"].append(stage("sizing", "fail", c["reject_reason"]))
                trackable.append(c)
                continue
            if lots < 1:
                cap = _x(seg, "one_lot_max_risk_pct", None)
                limit = f"₹{risk_per_trade():,.0f}" + (f"; 1 lot allowed up to {cap:g}% = ₹{get_config().global_.capital * cap / 100:,.0f}"
                                                      if cap else "")
                c.update(trackable=False, valid=False,
                         reject_reason=f"1 lot risks ₹{lot_risk:,.0f}, more than the per-trade limit ({limit})")
                c["stages"].append(stage("construction", "fail", c["reject_reason"]))
                continue
            c["lots"] = lots
            c["lot_risk_pct"] = round(100 * lot_risk / get_config().global_.capital, 2)
            if size_note:
                c["size_note"] = size_note
            c["stages"].append(stage("sizing", "pass", lots=lots, **({"note": size_note} if size_note else {})))
            trackable.append(c)
        if trackable:
            for c in trackable:
                rows.append({**base, **c, "oi_change_pct": oi["change_pct"], "regime_timeframe": regime.get("timeframe"),
                             "value_per_point": inst["value_per_point"], "expiry": contract["expiry"],
                             "context": {tf: t for tf, t in must_not_oppose.items()}})
        else:
            reasons = labelled_reasons(candidates)
            rows.append({**base, "valid": False, "regime": regime["regime"], "reject_reason": reasons,
                         "stages": [eligibility]})

    # Liquidity: one quote call for every trackable contract; unverifiable spread → reject.
    tracked_rows = [r for r in rows if r.get("trackable")]
    if tracked_rows:
        from backend.brokers.kite import get_authenticated_client
        prefix = "MCX" if exchange == MCX else "NFO"
        try:
            client = client or get_authenticated_client()
            spreads = check_spreads(client, sorted({f"{prefix}:{r['tradingsymbol']}" for r in tracked_rows}))
        except Exception:
            spreads = {}
        for r in tracked_rows:
            spread = spreads.get(f"{prefix}:{r['tradingsymbol']}")
            r["spread_pct"] = spread
            max_spread = float(_x(r["segment"], "max_spread_pct", 0.1))
            if spread is None or spread > max_spread:
                r.update(trackable=False, valid=False,
                         reject_reason="liquidity not verified" if spread is None
                         else f"bid-ask spread {spread:.2f}% > {max_spread}%")
                r["stages"].append(stage("eligibility", "fail", r["reject_reason"]))
            else:
                r["stages"].append(stage("liquidity", "pass", spread_pct=spread))

    ranked = sorted((r for r in rows if r.get("valid") and r.get("trackable") and r["score"] >= min_score()),
                    key=lambda r: r["score"], reverse=True)
    shortlist_n = _inst(lead).shortlist_per_scan
    # 25 Nov 2026: shadow setups (the NSE trend pullback) are ranked on their own, so they never take a
    # live slot, and only live records count as open positions for the live ranking.
    g = get_config().global_
    shadow = [r for r in ranked if g.is_shadow(r["segment"], r.get("setup"))]
    live = [r for r in ranked if not g.is_shadow(r["segment"], r.get("setup"))]
    seg_of = lambda r: r["segment"]   # noqa: E731
    busy = (open_counts({r["segment"] for r in live}, live_only=True)
            if g.limits.one_open_trade_per_instrument else {})
    for r in live:   # 10 Dec 2026: a second trade on a symbol before the first reaches breakeven, smaller
        st = second_trade(r["segment"])
        if st and busy.get((r["segment"], r["symbol"])) == 1:
            mult = (r.get("size_mult") or 1.0) * st["size_mult"]
            lot_risk = r["risk_per_unit"] * r["value_per_point"]
            r["second_trade_lots"] = lots_within_risk(r["segment"], lot_risk / mult, r["symbol"])[0]
            r["second_trade_mult"] = mult
    shortlist = choose_shortlist(live, shortlist_n, seg_of, busy=busy)
    for r in shortlist:
        if r.get("second_trade"):
            r["lots"] = r["second_trade_lots"]
            r["size_mult"] = r["second_trade_mult"]
            note = f"second trade on {r['symbol']} at {second_trade(r['segment'])['size_mult']:g}x size (first not yet at breakeven)"
            r["size_note"] = "; ".join(x for x in (r.get("size_note"), note) if x)
            r["event_note"] = "; ".join(x for x in (r.get("event_note"), note) if x)
            r["stages"].append(stage("selection", "pass", note))
    choose_shortlist(shadow, None, seg_of)
    ranked_ids = {id(r) for r in ranked}
    for key in levels:   # after sizing, liquidity, ranking and selection
        mine = [r for r in rows if (r["segment"], r["symbol"]) == key and not g.is_shadow(r["segment"], r.get("setup"))]
        if levels[key] >= 6 and not any(r.get("valid") and r.get("trackable") for r in mine):
            levels[key] = 5
        if any(id(r) in ranked_ids for r in mine):
            levels[key] = 7
        if any(r.get("shortlisted") for r in mine):
            levels[key] = 8
    for r in rows:
        if r.get("trackable"):
            selected = bool(r.get("shortlisted"))
            r["stages"].append(stage("ai_panel", "pending" if selected else "not_sent"))
            r["stages"].append(stage("final_approval", "pending" if selected else "not_applicable"))
    _save(run_id, now.date().isoformat(), rows, segment=segment_key)

    fill_until = min(signal_end + timedelta(hours=_inst(lead).model_extra.get("entry_valid_bars", 2)), cutoff)
    journal_rows = []
    for r in rows:
        if not r.get("trackable"):
            continue
        expiry = date.fromisoformat(r["expiry"])
        if _inst(r["segment"]).time_stop:
            days = [d for d in hold if d < expiry] or [hold[0]]
            exit_by = days[-1]
        else:   # no time stop: target / stop / trailing stop, at the latest the session before expiry
            exit_by = last_session_before(exchange, expiry, now.date())
        own_exit = exit_by
        if r.get("max_hold_trading_days"):   # a setup's own hold limit (RSI fade: 3–5 sessions), never past exit_by
            own_exit = min(exit_by, exchange_days_after(exchange, now.date() - timedelta(days=1),
                                                        int(r["max_hold_trading_days"]))[-1])
        journal_rows.append(_journal_row(r, now.date(), bar_start, fill_until, own_exit, exchange))
    journal_add(journal_rows)
    from backend.journal.panel import review_after_scan
    panel = review_after_scan(now)    # AI review + Telegram alerts for the new shortlist
    near_rows = [r for r in rows if r.get("near_miss") and r.get("trackable")]
    try:   # 7 Dec 2026: watch-idea alerts for the best near misses (rules only); never fails the scan
        near_alerts = (near_miss.alert_new(SEGMENTS[group], bar_start.isoformat(timespec="seconds"), now.date(),
                                          busy=busy | {(r["segment"], r["symbol"]) for r in shortlist})
                       if near_rows else {"sent": []})
    except Exception as exc:
        near_alerts = {"sent": [], "error": f"{type(exc).__name__}: {exc}"[:200]}
    try:   # 11 Dec 2026: the best strong setup held back only by a soft check (rules only)
        soft_alerts = near_miss.soft_alerts(SEGMENTS[group], bar_start.isoformat(timespec="seconds"), now.date(),
                                            busy=busy | {(r["segment"], r["symbol"]) for r in shortlist})
    except Exception as exc:
        soft_alerts = {"sent": [], "error": f"{type(exc).__name__}: {exc}"[:200]}
    return _finish_run(run_id, "ok", {
        "ai_panel": panel, "daily_repair": repaired,
        "signal_bar": bar_start.isoformat(timespec="minutes"), "regime": regime_nse,
        "instruments": len(instruments), "valid_setups": sum(1 for r in rows if r.get("valid")),
        "above_60": len(ranked), "shortlisted": [r["symbol"] for r in shortlist],
        "skipped_open_trade": [r["symbol"] for r in ranked if r.get("selection_skip")],
        "near_misses": len(near_rows), "near_miss_reasons": near_miss.summary_of(near_rows),
        "funnel": scan_funnel.count(levels),
        "near_miss_alerts": near_alerts, "held_back_alerts": soft_alerts,
        "journal_records": len(journal_rows), "tracking": tracked, "rule_version": get_config().rule_version,
    })


def _journal_row(r: dict, day: date, bar_start: datetime, fill_until: datetime, time_stop: date,
                 exchange: str) -> dict:
    if r.get("near_miss"):   # 7 Dec 2026: failed only the context checks the near-miss pass relaxes
        decision = near_miss.DECISION
    elif not r.get("valid"):
        decision = "soft_rejected"
    elif r.get("shortlisted"):
        decision = "shortlisted"
    elif r["score"] >= min_score():
        decision = "not_selected"
    else:
        decision = "below_score"
    return {
        "segment": r["segment"], "symbol": r["symbol"], "instrument_token": r["token"],
        "exchange": "MCX" if exchange == MCX else "NFO", "signal_date": day.isoformat(),
        "signal_ts": bar_start.isoformat(timespec="seconds"), "setup": r["setup"], "direction": r["direction"],
        "regime": r.get("regime"), "score": r.get("score"), "factors": r.get("factors"),
        "soft_checks": r.get("soft_checks"), "decision": decision, "reject_reason": r.get("reject_reason"),
        "entry": r["entry"], "stop": r["stop"], "target": r["target"], "rr": r.get("rr"), "atr": r.get("atr"),
        "entry_date": day.isoformat(), "fill_until": fill_until.isoformat(timespec="seconds"),
        "time_stop_date": time_stop.isoformat(),
        "extra": {k: r.get(k) for k in ("tradingsymbol", "expiry", "lots", "value_per_point", "oi_change_pct",
                                         "spread_pct", "stop_atr", "stop_type", "pullback_touch", "lot_risk_pct", "size_note", "event_note", "next_level", "vol_ratio", "htf_trend",
                                         "rs_vs_nifty_pct", "risk_mult", "confirmations", "context", "pattern", "daily_stage",
                                         "daily_context", "context_risk_mult", "regime_timeframe",
                                         "vol", "vol_size_mult", "size_mult",
                                         "near_miss", "penalties", "score_before_penalties", "second_trade",
                                         "rs_rank")} | ({"exit_rule": r["exit_rule"]} if r.get("exit_rule") else {}),
        "stages": r.get("stages"), "rule_version": r.get("rule_version"),
    }
