"""Shadow multi-timeframe option spreads, v2 (agreed 4 Dec 2026). NIFTY and SENSEX weekly options.

Two variants run side by side, each its own book (``instruments.option_spreads.v2.variants``):

* ``2h`` — **2H regime → 1H confirmation → 15m entry**
* ``1h`` — **1H regime (2-bar buffer) → 15m confirmation → 5m entry**

Regime (on completed bars of the regime timeframe, ``regime_labels()``): EMA20 vs EMA50 with the
EMA50 slope, ADX and the ATR percentile (and ATR ≥ 1.3× its median) give TREND_UP / TREND_DOWN / RANGE / VOLATILE, or
TRANSITION in between. The label must hold ``confirm_bars`` bars. 2H bars are session-anchored at
09:15 and the 15:15–15:30 stub is folded into the last bar (09:15, 11:15, 13:15–15:30).

* Trend: the confirmation timeframe must agree (close beyond EMA20, EMA20 sloping the trade's way,
  RSI on the trade's side of 50, rising swing lows / falling swing highs); the entry timeframe needs
  a touch of its EMA20 within ``pullback_bars`` (closes held beyond EMA50) and then the first close
  beyond the last ``trigger_lookback`` bars. Invalidation = the last confirmed swing on the regime
  timeframe (checked on each 1H close).
* RANGE: iron condor on a range rejection on the confirmation timeframe (``spread_mtf.range_rejection``);
  both short strikes must sit outside that range.
* VOLATILE / TRANSITION: nothing.

Construction: expiry by trading days to expiry (``min_dte``–``max_dte``, holidays skipped) — credit
spreads and condors take the furthest eligible weekly (more overnight sessions, where option
sellers are paid), debit spreads the nearest; short legs by delta, wings as a % of spot rounded to
the strike step; credit vs debit from the ATM IV percentile (India VIX while there is too little
IV history); bid-ask check per leg; 1R = the loss at the stop ≤ 1% of capital and the worst case ≤
``max_loss_pct``; lot size from the instrument master (SENSEX 20 → 25 from the January 2027 expiries).

Exits on each 1H close: take profit / stop on live mids, the invalidation level, the regime turning
against the trade (``regime_flip_exit``), or the 15:15 1H close on the day before expiry.

Shadow: own table ``option_spreads_shadow`` — never alerted, never counted in ``max_open``, the
live AI budget or Today's P&L. Up to ``ai_reviews_per_day`` AI reviews a day of its own (no
Telegram); the verdict is stored with the trade so approved vs rejected can be compared later.
``backtest()`` replays both variants on stored bars and end-of-day chains with an overnight-gap
model for credit spreads.
"""

from __future__ import annotations

import bisect
import json
import logging
import os
import threading
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from typing import Callable, Sequence

from backend.db import get_db
from backend.signals.indicators import adx, atr, ema, rsi, swing_points

log = logging.getLogger(__name__)

NSE_OPEN, NSE_CLOSE = time(9, 15), time(15, 30)
TIMEFRAMES = {"2h": {"regime": "2h", "confirm": "1h", "entry": "15m"},
              "1h": {"regime": "1h", "confirm": "15m", "entry": "5m"}}
MINUTES = {"2h": 120, "1h": 60, "15m": 15, "5m": 5}
TREND = ("TREND_UP", "TREND_DOWN")

DEFAULTS = {
    "enabled": False, "variants": ["2h", "1h"], "symbols": ["NIFTY", "SENSEX"],
    "regime": {"ema_fast": 20, "ema_slow": 50, "slope_bars": 5, "adx_period": 14, "adx_trend": 22,
               "adx_range": 18, "atr_period": 14, "atr_pct_lookback": 120, "atr_pct_volatile": 90,
               "atr_vs_median": 1.3},
    "confirm_bars": {"2h": 1, "1h": 2}, "first_signal": "09:30", "last_signal": "14:45",
    "pullback_bars": 6, "pullback_touch_atr": 0.25, "trigger_lookback": 3, "range_bars": 30,
    "range_edge_pct": 20, "swing_bars": 2, "min_dte": 2, "max_dte": 13, "short_delta": [0.16, 0.20],
    "wing_pct": 0.75, "min_oi": 0, "min_credit_ratio": 0.15, "min_credit_ratio_single": 0.12,
    "take_profit_pct": 50, "stop_multiple": 2.0,
    "debit": {"long_delta": [0.40, 0.60], "max_debit_ratio": 0.6, "take_profit_pct": 100, "stop_pct": 50},
    "debit_below_iv_pct": 30, "debit_below_vix": 11, "iv_lookback": 252, "iv_min_history": 60,
    "max_vix": 24, "max_loss_pct": 3.0, "event_size_mult": 0.5, "max_leg_spread_pct": 5.0,
    "min_leg_spread_points": 1.0, "strike_range_pct": 8, "regime_flip_exit": True, "ai_reviews_per_day": 2,
}


def settings() -> dict:
    """The v2 block merged over the defaults, plus what it shares with the live spreads
    (capital, risk per trade, lot sizes, regime source, research costs)."""
    from backend.options import spreads
    live = spreads.settings()
    raw = dict(live.get("v2") or {})
    cfg = {**DEFAULTS, **raw}
    cfg["regime"] = {**DEFAULTS["regime"], **(raw.get("regime") or {})}
    cfg["debit"] = {**DEFAULTS["debit"], **(raw.get("debit") or {})}
    cfg["confirm_bars"] = {**DEFAULTS["confirm_bars"], **(raw.get("confirm_bars") or {})}
    cfg["variants"] = [v for v in cfg["variants"] if v in TIMEFRAMES]
    cfg.update(capital=live["capital"], risk_per_trade_pct=live["risk_per_trade_pct"],
               regime_source=live["regime_source"], lot_sizes={s: r.get("lot_size") for s, r in live["symbols"].items()})
    # spreads.legs_liquid / live_chain read these from cfg["intraday"]
    cfg["intraday"] = {k: cfg[k] for k in ("max_leg_spread_pct", "min_leg_spread_points", "strike_range_pct")}
    if not live["enabled"]:
        cfg["enabled"] = False
    return cfg


def enabled() -> bool:
    try:
        return bool(settings()["enabled"])
    except Exception:
        return False


def needs_5m() -> bool:
    try:
        cfg = settings()
        return cfg["enabled"] and "1h" in cfg["variants"]
    except Exception:
        return False


def trend_sources() -> list[str]:
    cfg = settings()
    return sorted({cfg["regime_source"].get(s, s) for s in cfg["symbols"]})


# --- bars ------------------------------------------------------------------------------------------

def bar_end(bar: dict, tf: str) -> datetime:
    start = datetime.fromisoformat(bar["ts"])
    close = datetime.combine(start.date(), NSE_CLOSE)
    if tf == "2h" and start.time() >= time(13, 15):
        return close                         # 13:15–15:30 (the 15:15 stub folded in)
    return min(start + timedelta(minutes=MINUTES[tf]), close)


def completed(bars: Sequence[dict], tf: str, now: datetime) -> list[dict]:
    return [b for b in bars if bar_end(b, tf) <= now]


def resample_2h(h1: Sequence[dict]) -> list[dict]:
    """1H bars → 2H bars at 09:15 / 11:15 / 13:15; the 15:15 bar joins the 13:15 bar."""
    out: list[dict] = []
    key = None
    for b in h1:
        t = datetime.fromisoformat(b["ts"])
        mins = (t.hour * 60 + t.minute) - (9 * 60 + 15)
        if mins < 0:
            continue
        idx = min(2, mins // 120)
        k = (t.date(), idx)
        if k != key:
            start = datetime.combine(t.date(), NSE_OPEN) + timedelta(minutes=120 * idx)
            out.append({"ts": start.isoformat(timespec="seconds"), "open": b["open"], "high": b["high"],
                        "low": b["low"], "close": b["close"], "volume": b.get("volume") or 0})
            key = k
        else:
            cur = out[-1]
            cur["high"] = max(cur["high"], b["high"])
            cur["low"] = min(cur["low"], b["low"])
            cur["close"] = b["close"]
            cur["volume"] += b.get("volume") or 0
    return out


def frames(h1: Sequence[dict], m15: Sequence[dict], m5: Sequence[dict], variant: str) -> dict:
    """Regime / confirmation / entry series of a variant (not yet cut to completed bars)."""
    series = {"2h": resample_2h(h1), "1h": list(h1), "15m": list(m15), "5m": list(m5)}
    tfs = TIMEFRAMES[variant]
    return {role: series[tf] for role, tf in tfs.items()}


# --- regime ----------------------------------------------------------------------------------------

def regime_labels(bars: Sequence[dict], rc: dict) -> list[str | None]:
    """Point-in-time label of every bar (indicators only look back)."""
    n = len(bars)
    out: list[str | None] = [None] * n
    if n < rc["ema_slow"] + rc["slope_bars"] + 1:
        return out
    closes = [b["close"] for b in bars]
    ef, es = ema(closes, rc["ema_fast"]), ema(closes, rc["ema_slow"])
    ax, at = adx(bars, rc["adx_period"]), atr(bars, rc["atr_period"])
    look = rc["atr_pct_lookback"]
    for i in range(n):
        if ef[i] is None or es[i] is None or ax[i] is None or at[i] is None or i < rc["slope_bars"] \
                or es[i - rc["slope_bars"]] is None:
            continue
        past = [a for a in at[max(0, i - look):i] if a is not None]
        median = sorted(past)[len(past) // 2] if past else None
        if (len(past) >= 20 and 100 * sum(1 for a in past if a < at[i]) / len(past) >= rc["atr_pct_volatile"]
                and at[i] >= rc.get("atr_vs_median", 1.0) * median):
            out[i] = "VOLATILE"
            continue
        slope = es[i] - es[i - rc["slope_bars"]]
        if ax[i] >= rc["adx_trend"] and closes[i] > ef[i] > es[i] and slope > 0:
            out[i] = "TREND_UP"
        elif ax[i] >= rc["adx_trend"] and closes[i] < ef[i] < es[i] and slope < 0:
            out[i] = "TREND_DOWN"
        elif ax[i] < rc["adx_range"]:
            out[i] = "RANGE"
        else:
            out[i] = "TRANSITION"
    return out


def confirmed_labels(labels: Sequence[str | None], k: int) -> list[str]:
    """A label counts once it held ``k`` bars in a row; otherwise TRANSITION."""
    out = []
    for i in range(len(labels)):
        window = labels[max(0, i - k + 1):i + 1]
        lab = labels[i]
        out.append(lab if lab and len(window) == k and all(w == lab for w in window) else "TRANSITION")
    return out


def regime_now(bars: Sequence[dict], cfg: dict, variant: str) -> str:
    if not bars:
        return "TRANSITION"
    return confirmed_labels(regime_labels(bars, cfg["regime"]), int(cfg["confirm_bars"].get(variant, 1)))[-1]


def direction_of(label: str) -> str | None:
    return {"TREND_UP": "up", "TREND_DOWN": "down"}.get(label)


# --- confirmation and entry ------------------------------------------------------------------------

def _s(d: str) -> int:
    return 1 if d == "up" else -1


def confirm(bars: Sequence[dict], d: str, cfg: dict) -> tuple[bool, str]:
    rc = cfg["regime"]
    if len(bars) < rc["ema_slow"] + 5:
        return False, f"only {len(bars)} completed confirmation bars"
    closes = [b["close"] for b in bars]
    e20 = ema(closes, rc["ema_fast"])
    r = rsi(closes, 14)[-1]
    s = _s(d)
    if not s * (closes[-1] - e20[-1]) > 0:
        return False, f"close {closes[-1]:.0f} on the wrong side of EMA{rc['ema_fast']} {e20[-1]:.0f}"
    if e20[-4] is None or not s * (e20[-1] - e20[-4]) > 0:
        return False, f"EMA{rc['ema_fast']} not sloping {'up' if s > 0 else 'down'}"
    if r is None or not s * (r - 50) > 0:
        return False, f"RSI {r or 0:.0f} on the wrong side of 50"
    highs, lows = swing_points(bars, cfg["swing_bars"])
    pts = lows if s > 0 else highs
    if len(pts) >= 2 and s * (pts[-1][1] - pts[-2][1]) <= 0:
        return False, f"no {'higher lows' if s > 0 else 'lower highs'} ({pts[-2][1]:.0f} → {pts[-1][1]:.0f})"
    return True, "confirmation agrees"


def entry_trigger(bars: Sequence[dict], d: str, cfg: dict) -> tuple[dict | None, str]:
    rc, n, k = cfg["regime"], cfg["pullback_bars"], cfg["trigger_lookback"]
    if len(bars) < rc["ema_slow"] + n + 2:
        return None, f"only {len(bars)} completed entry bars"
    s = _s(d)
    closes = [b["close"] for b in bars]
    e20, e50, a = ema(closes, rc["ema_fast"]), ema(closes, rc["ema_slow"]), atr(bars, 14)

    def fires(i: int) -> bool:
        prior = bars[i - k:i]
        edge = max(b["high"] for b in prior) if s > 0 else min(b["low"] for b in prior)
        bar = bars[i]
        return (s * (bar["close"] - edge) > 0 and s * (bar["close"] - bar["open"]) > 0
                and e20[i] is not None and s * (bar["close"] - e20[i]) > 0)

    last = len(bars) - 1
    window = range(last - n, last)
    if not all(e50[i] is not None and s * (closes[i] - e50[i]) > 0 for i in window):
        return None, f"entry closes not held beyond EMA{rc['ema_slow']}"
    touched = [i for i in window if a[i] is not None and e20[i] is not None and
               (bars[i]["low"] <= e20[i] + cfg["pullback_touch_atr"] * a[i] if s > 0
                else bars[i]["high"] >= e20[i] - cfg["pullback_touch_atr"] * a[i])]
    if not touched:
        return None, f"no pullback to EMA{rc['ema_fast']} in the last {n} entry bars"
    if not fires(last):
        return None, "waiting for the entry trigger"
    if fires(last - 1):
        return None, "trigger already fired on the previous bar"
    extreme = min(b["low"] for b in bars[touched[0]:]) if s > 0 else max(b["high"] for b in bars[touched[0]:])
    return {"kind": "pullback", "pullback_extreme": round(extreme, 2)}, f"close {closes[-1]:.0f} beyond the last {k} bars"


def invalid_level(regime_bars: Sequence[dict], d: str, cfg: dict) -> float:
    """The last confirmed swing on the regime timeframe on the other side (a swing low for longs)."""
    highs, lows = swing_points(regime_bars, cfg["swing_bars"])
    s = _s(d)
    last = regime_bars[-1]["close"]
    pts = [p for p in (lows if s > 0 else highs) if s * (last - p[1]) > 0]
    if pts:
        return round(pts[-1][1], 2)
    tail = regime_bars[-10:]
    return round(min(b["low"] for b in tail) if s > 0 else max(b["high"] for b in tail), 2)


def evaluate(variant: str, label: str, regime_bars: Sequence[dict], confirm_bars: Sequence[dict],
             entry_bars: Sequence[dict], now: datetime, cfg: dict) -> dict:
    """Completed bars in, the alignment of each timeframe and — when everything agrees — a signal."""
    from backend.options.spread_mtf import range_rejection
    tfs = TIMEFRAMES[variant]
    out = {"variant": variant, "regime": label, "confirm": None, "entry": None, "signal": None,
           "at": now.isoformat(timespec="minutes")}
    first, last = time.fromisoformat(cfg["first_signal"]), time.fromisoformat(cfg["last_signal"])

    def in_window(bars: Sequence[dict], tf: str) -> bool:
        if not bars:
            return False
        end = bar_end(bars[-1], tf)
        return end.date() == now.date() and first <= end.time() <= last

    if label == "RANGE":
        setup, why = range_rejection(confirm_bars, {"range_bars": cfg["range_bars"], "range_edge_pct": cfg["range_edge_pct"]})
        out["confirm"] = {"ok": bool(setup), "note": why}
        out["entry"] = {"ok": None, "note": f"condor enters on the {tfs['confirm']} close"}
        if setup and in_window(confirm_bars, tfs["confirm"]):
            out["signal"] = {"direction": "range", **setup, "signal_ts": confirm_bars[-1]["ts"]}
        else:
            out["reason"] = (f"outside the entry window ({cfg['first_signal']}–{cfg['last_signal']} bar end)"
                             if setup else why)
        return out
    d = direction_of(label)
    if not d:
        out["reason"] = f"no spread in a {label} regime"
        return out
    ok, why = confirm(confirm_bars, d, cfg)
    out["confirm"] = {"ok": ok, "note": why}
    setup, why_e = entry_trigger(entry_bars, d, cfg)
    out["entry"] = {"ok": bool(setup), "note": why_e}
    if not ok:
        out["reason"] = f"{tfs['confirm']}: {why}"
    elif not setup:
        out["reason"] = f"{tfs['entry']}: {why_e}"
    elif not in_window(entry_bars, tfs["entry"]):
        out["reason"] = f"outside the entry window ({cfg['first_signal']}–{cfg['last_signal']} bar end)"
    else:
        out["signal"] = {"direction": d, **setup, "invalid": invalid_level(regime_bars, d, cfg),
                         "signal_ts": entry_bars[-1]["ts"], "trigger_close": entry_bars[-1]["close"]}
    return out


def regime_flipped(label: str, direction: str) -> bool:
    """Exit rule: a trend trade closes when the regime turns to the other trend or VOLATILE; a
    condor when any trend or VOLATILE appears. TRANSITION never closes (avoids whipsaw)."""
    if direction == "range":
        return label in TREND + ("VOLATILE",)
    other = "TREND_DOWN" if direction == "up" else "TREND_UP"
    return label in (other, "VOLATILE")


# --- construction ----------------------------------------------------------------------------------

def trading_days_to(day: date, expiry: str) -> int:
    from tradingagents.utils.market_calendar import is_trading_day
    end, d, n = date.fromisoformat(expiry), day + timedelta(days=1), 0
    while d <= end:
        n += is_trading_day(d)
        d += timedelta(days=1)
    return n


def eligible_expiries(day: date, expiries: Sequence[str], cfg: dict) -> list[str]:
    return [e for e in sorted(expiries) if cfg["min_dte"] <= trading_days_to(day, e) <= cfg["max_dte"]]


def pick_expiry(eligible: Sequence[str], debit: bool) -> str | None:
    """Credit spreads / condors: the furthest eligible expiry; debit spreads: the nearest."""
    if not eligible:
        return None
    return eligible[0] if debit else eligible[-1]


def strike_step(chain: Sequence[dict]) -> float:
    ks = sorted({float(r["strike"]) for r in chain})
    diffs = [b - a for a, b in zip(ks, ks[1:]) if b - a > 0]
    return min(diffs) if diffs else 50.0


def wing_points(spot: float, chain: Sequence[dict], cfg: dict) -> float:
    step = strike_step(chain)
    return max(step, round(spot * cfg["wing_pct"] / 100 / step) * step)


def build(chain: list[dict], strategy: str, spot: float, cfg: dict, rng: dict | None = None) -> tuple[dict | None, str]:
    from backend.options import spreads
    wing = wing_points(spot, chain, cfg)
    built, why = spreads.build(chain, strategy, {"wing": wing}, cfg)
    if not built:
        return None, why
    if strategy == "iron_condor" and rng:
        shorts = {l["type"]: l["strike"] for l in built["legs"] if l["side"] == "short"}
        if shorts.get("PE", 0) >= rng["below"] or shorts.get("CE", 1e12) <= rng["above"]:
            return None, f"short strikes {shorts.get('PE', 0):g}/{shorts.get('CE', 0):g} inside the range " \
                         f"{rng['below']:.0f}–{rng['above']:.0f}"
    return built, ""


def intrinsic(leg: dict, spot: float) -> float:
    return max(0.0, spot - leg["strike"]) if leg["type"] == "CE" else max(0.0, leg["strike"] - spot)


def gap_exit_value(sp: dict, spot_open: float, cfg: dict) -> float | None:
    """Overnight-gap model for credit spreads: if the index opens where the spread's intrinsic value
    is already at or past the stop, the exit is at that intrinsic value (capped at the width), not
    at the stop price. None = the gap does not reach the stop."""
    from backend.options import spreads
    if spreads.is_debit(sp["strategy"]):
        return None
    val = spreads.value(sp["legs"], {(l["strike"], l["type"]): intrinsic(l, spot_open) for l in sp["legs"]})
    stop = sp["credit"] * cfg["stop_multiple"]
    if val is None or val < stop:
        return None
    return round(min(val, sp["width"]), 2)


def size(c: dict, lot_size: int, cfg: dict) -> tuple[int, str]:
    from backend.options import spreads
    return spreads.size(c["credit"], c["width"], lot_size, cfg, c["strategy"])


# --- book --------------------------------------------------------------------------------------------

def ensure_table() -> None:
    with get_db() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS option_spreads_shadow (
            id INTEGER PRIMARY KEY AUTOINCREMENT, book TEXT NOT NULL, variant TEXT NOT NULL,
            symbol TEXT NOT NULL, signal_date TEXT NOT NULL, signal_ts TEXT NOT NULL, expiry TEXT NOT NULL,
            strategy TEXT NOT NULL, legs TEXT NOT NULL, credit REAL, width REAL, lot_size INTEGER, lots INTEGER,
            regime TEXT, direction TEXT, setup TEXT, invalid TEXT, iv_pct REAL, vix REAL, spot REAL, dte INTEGER,
            exit_by TEXT, event_note TEXT,
            decision TEXT NOT NULL DEFAULT 'shortlisted', panel_decision TEXT, panel TEXT,
            status TEXT NOT NULL DEFAULT 'open', last_value REAL, last_check_at TEXT, exit_date TEXT,
            exit_value REAL, exit_reason TEXT, pnl_points REAL, pnl_r REAL, pnl_inr REAL, alert TEXT DEFAULT 'off',
            created_at TEXT DEFAULT (datetime('now', 'localtime')),
            UNIQUE (book, symbol, signal_ts))""")


def book_name(variant: str) -> str:
    return f"v2_{variant}"


def spreads(status: str | None = None) -> list[dict]:
    ensure_table()
    q, args = "SELECT * FROM option_spreads_shadow", ()
    if status:
        q, args = q + " WHERE status = ?", (status,)
    with get_db() as conn:
        rows = conn.execute(q + " ORDER BY id DESC LIMIT 300", args).fetchall()
    out = []
    for r in rows:
        item = dict(r)
        item["legs"] = json.loads(item["legs"])
        item["panel"] = json.loads(item["panel"]) if item["panel"] else None
        item["invalid"] = json.loads(item["invalid"]) if item.get("invalid") else None
        out.append(item)
    return out


def record() -> dict:
    from backend.options.spreads import _stats
    rows = spreads("closed")
    out = {"all": _stats(rows)}
    for b in sorted({r["book"] for r in rows}):
        mine = [r for r in rows if r["book"] == b]
        out[b] = {"all": _stats(mine), "ai_approved": _stats([r for r in mine if r["decision"] == "approved"]),
                  "ai_rejected": _stats([r for r in mine if r["decision"] == "rejected_panel"])}
    return out


def evaluations_today(today: date) -> int:
    ensure_table()
    with get_db() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM option_spreads_shadow WHERE panel_decision IN ('approve', 'reject') "
            "AND substr(json_extract(panel, '$.evaluated_at'), 1, 10) = ?", (today.isoformat(),)).fetchone()[0]


def _update(sid: int, panel_decision: str, panel: dict, decision: str | None) -> None:
    with get_db() as conn:
        conn.execute("UPDATE option_spreads_shadow SET panel_decision=?, panel=?, decision=COALESCE(?, decision) "
                     "WHERE id=?", (panel_decision, json.dumps(panel), decision, sid))


def build_prompt(sp: dict, cfg: dict) -> str:
    from backend.options.spreads import is_debit
    tfs = TIMEFRAMES[sp["variant"]]
    plan = {k: sp.get(k) for k in ("symbol", "strategy", "expiry", "dte", "credit", "width", "lots", "lot_size",
                                   "regime", "direction", "invalid", "iv_pct", "vix", "spot", "signal_ts", "exit_by")}
    plan["legs"] = sp["legs"]
    if is_debit(sp["strategy"]):
        plan["debit"] = plan.pop("credit")
        d = cfg["debit"]
        exits = (f"take profit at +{d['take_profit_pct']}% of the debit, stop when it has lost {d['stop_pct']}%")
    else:
        exits = f"take profit at {cfg['take_profit_pct']}% of the credit, stop when it costs {cfg['stop_multiple']:g}× the credit"
    event = f"Event risk: {sp['event_note']} (opened at reduced size).\n" if sp.get("event_note") else ""
    return (
        "You review one index option spread for a SHADOW paper book (research only; nothing is placed or "
        "alerted). The rules already chose it; you can only approve or reject, not change it.\n"
        f"Entry: {tfs['regime']} regime = {sp['regime']}, {tfs['confirm']} confirmation and a {tfs['entry']} "
        "trigger agreed (iron condor: a range rejection). Exits on each 1H close: " + exits +
        f", or a 1H close beyond the invalidation level, or the regime turning against the trade; otherwise "
        f"the 15:15 1H close on {sp['exit_by']} (day before expiry).\n" + event +
        f"Plan (live mids at {sp.get('signal_ts')}):\n{json.dumps(plan, indent=1)}\n"
        'Answer with JSON only: {"decision": "approve" | "reject", "confidence": 0-100, '
        '"reasons": [up to 3 short strings], "risks": [up to 2 short strings]}')


def _review_new(new: list[dict], today: date, cfg: dict, llm_call) -> list[dict]:
    """The best new candidate of the scan gets an AI review while the day's v2 budget lasts; the
    rest are tracked as not_sent. Never sends Telegram."""
    from backend.decision.config import get_config
    from backend.journal import panel as journal_panel
    from backend.options.spreads import is_debit
    if not new:
        return []
    g = get_config().global_
    if llm_call is None and os.environ.get("TRADINGAGENTS_AI_PANEL", "").lower() == "off":
        return [{"id": c["id"], "decision": "shortlisted", "reason": "AI panel off (env)"} for c in new]

    def rank(c):
        r = c["credit"] / c["width"] if c.get("width") else 0
        return -(1 - r if is_debit(c["strategy"]) else r)
    new = sorted(new, key=rank)
    out = []
    for i, c in enumerate(new):
        if i > 0:
            _update(c["id"], "not_sent", {"evaluated_at": None, "skipped": "lower rank in the same scan"}, None)
            out.append({"id": c["id"], "decision": "not_sent"})
            continue
        if not g.ai_panel.enabled or evaluations_today(today) >= int(cfg["ai_reviews_per_day"]):
            why = "AI panel off" if not g.ai_panel.enabled else f"v2 AI budget used ({cfg['ai_reviews_per_day']} a day)"
            _update(c["id"], "not_sent", {"evaluated_at": None, "skipped": why}, None)
            out.append({"id": c["id"], "decision": "not_sent", "reason": why})
            continue
        now = datetime.now().isoformat(timespec="seconds")
        try:
            text, model = (llm_call or journal_panel._default_llm_call)(build_prompt(c, cfg))
            verdict = journal_panel.parse_reply(text)
        except Exception as exc:
            _update(c["id"], "error", {"evaluated_at": now, "error": f"{type(exc).__name__}: {exc}"[:200]}, None)
            out.append({"id": c["id"], "decision": "error"})
            continue
        approved = verdict["decision"] == "approve" and verdict["confidence"] >= g.ai_panel.min_confidence
        _update(c["id"], verdict["decision"], {**verdict, "evaluated_at": now, "model": model},
                "approved" if approved else "rejected_panel")
        out.append({"id": c["id"], "decision": "approved" if approved else "rejected_panel"})
    return out


# --- live scan and follow ----------------------------------------------------------------------------

_last_scan: dict = {}


def source_bars(name: str, now: datetime, with_5m: bool) -> dict:
    from backend.marketdata.candles import get_candles
    from backend.marketdata.instruments import spot_instrument
    spot = spot_instrument(name)
    if not spot:
        return {"h1": [], "m15": [], "m5": []}
    tok = spot["instrument_token"]
    m15 = get_candles(tok, "15minute", limit=400)
    m5 = get_candles(tok, "5minute", limit=600) if with_5m else []
    if not m15 and m5:
        from backend.options.mtf_backtest import resample_15
        m15 = resample_15(m5)
    return {"h1": get_candles(tok, "60minute", limit=700), "m15": m15, "m5": m5}


def evaluate_now(variant: str, b: dict, now: datetime, cfg: dict) -> dict:
    f = frames(b["h1"], b["m15"], b["m5"], variant)
    tfs = TIMEFRAMES[variant]
    reg = completed(f["regime"], tfs["regime"], now)
    con = completed(f["confirm"], tfs["confirm"], now)
    ent = completed(f["entry"], tfs["entry"], now)
    label = regime_now(reg, cfg, variant)
    ev = evaluate(variant, label, reg, con, ent, now, cfg)
    ev["last_regime_bar"] = reg[-1]["ts"] if reg else None
    ev["last_entry_bar"] = ent[-1]["ts"] if ent else None
    return ev


def alignment(now: datetime | None = None) -> dict:
    cfg = settings()
    now = now or datetime.now()
    out: dict = {}
    if not cfg["enabled"]:
        return {"enabled": False, "variants": {}}
    with_5m = "1h" in cfg["variants"]
    cache = {src: source_bars(src, now, with_5m) for src in trend_sources()}
    for v in cfg["variants"]:
        out[v] = {}
        for symbol in cfg["symbols"]:
            src = cfg["regime_source"].get(symbol, symbol)
            ev = evaluate_now(v, cache[src], now, cfg)
            ev["source"] = src
            out[v][symbol] = ev
    return {"enabled": True, "at": now.isoformat(timespec="minutes"), "variants": out}


def _lot_size(symbol: str, expiry: str, cfg: dict) -> int | None:
    from backend.marketdata.instruments import option_contracts
    for c in option_contracts(symbol, expiry):
        if c.get("lot_size"):
            return int(c["lot_size"])
    return cfg["lot_sizes"].get(symbol)


def scan(now: datetime | None = None, client=None, llm_call=None, manual: bool = False) -> dict:
    """After each completed entry bar: every (variant, index) without an open v2 spread is checked;
    a full agreement builds the spread from the live chain and records it in the shadow book."""
    from backend.marketdata.instruments import option_expiries
    from backend.options import spreads as live
    from backend.options import store
    from backend.system_state import is_paused

    ensure_table()
    cfg = settings()
    now = now or datetime.now()
    day, iso = now.date(), now.date().isoformat()
    if not cfg["enabled"]:
        return {"status": "skipped", "reason": "v2 spreads disabled in config"}
    if is_paused():
        return {"status": "skipped", "reason": "paused"}
    if manual and not live._nse_open(now):
        return {"status": "skipped", "reason": "NSE is closed — the v2 scan runs after each entry bar in market hours"}
    open_now = spreads("open")
    held = {(s["book"], s["symbol"]) for s in open_now}
    with_5m = "1h" in cfg["variants"]
    bars = {src: source_bars(src, now, with_5m) for src in trend_sources()}
    results: dict = {}
    new: list[dict] = []
    chains: dict = {}
    for v in cfg["variants"]:
        book = book_name(v)
        results[book] = {}
        for symbol in cfg["symbols"]:
            src = cfg["regime_source"].get(symbol, symbol)
            ev = evaluate_now(v, bars[src], now, cfg)
            if (book, symbol) in held:
                results[book][symbol] = "spread already open"
                continue
            sig = ev.get("signal")
            if not sig:
                results[book][symbol] = ev.get("reason") or "no signal"
                continue
            res = _open(book, v, symbol, sig, ev["regime"], now, cfg, client, chains, option_expiries, store)
            if isinstance(res, str):
                results[book][symbol] = res
                if res.startswith("Kite:"):
                    _last_scan.update(at=now.isoformat(timespec="minutes"), results=results)
                    return {"status": "error", "reason": res, "results": results}
                continue
            client = res.pop("_client", client)
            new.append(res)
            held.add((book, symbol))
            results[book][symbol] = f"{res['strategy']} recorded (shadow)"
    reviews = _review_new(new, day, cfg, llm_call)
    _last_scan.update(at=now.isoformat(timespec="minutes"), results=results, manual=manual)
    return {"status": "ok", "at": now.isoformat(timespec="minutes"), "results": results,
            "new": [f"{c['book']} {c['symbol']}" for c in new], "reviews": reviews}


def _open(book: str, variant: str, symbol: str, sig: dict, label: str, now: datetime, cfg: dict, client,
          chains: dict, option_expiries, store) -> dict | str:
    from backend.options import spreads as live
    day, iso = now.date(), now.date().isoformat()
    with get_db() as conn:
        if conn.execute("SELECT 1 FROM option_spreads_shadow WHERE book=? AND symbol=? AND signal_ts=?",
                        (book, symbol, sig["signal_ts"])).fetchone():
            return "already recorded for this bar"
    eligible = eligible_expiries(day, option_expiries(symbol, day), cfg)
    if not eligible:
        return f"no expiry {cfg['min_dte']}–{cfg['max_dte']} trading days out"
    if client is None:
        try:
            from backend.brokers.kite import get_authenticated_client
            client = get_authenticated_client()
        except Exception as exc:
            return f"Kite: {type(exc).__name__}: {exc}"[:200]

    def chain_for(expiry):
        if (symbol, expiry) not in chains:
            chains[(symbol, expiry)] = live.live_chain(client, symbol, expiry, day, cfg)
        return chains[(symbol, expiry)]

    try:
        far = pick_expiry(eligible, debit=False)
        chain, spot, vix_live = chain_for(far)
        if not chain:
            return "no live quote for the index"
        vix = vix_live or store.vix_on(iso)
        iv_pct = live.iv_percentile(symbol, day, live.atm_iv(chain), cfg)
        if sig["direction"] == "range":
            strategy = "iron_condor"
        else:
            strategy = live.by_iv("bull_put" if sig["direction"] == "up" else "bear_call", iv_pct, vix, cfg)
        expiry = pick_expiry(eligible, live.is_debit(strategy))
        if expiry != far:
            chain, spot, _ = chain_for(expiry)
            if not chain:
                return "no live quote for the index"
    except Exception as exc:
        return f"live chain failed: {type(exc).__name__}"
    if vix is not None and vix > cfg["max_vix"]:
        return f"India VIX {vix:.1f} > {cfg['max_vix']:g}"
    blocked = live._blocked(day, expiry)
    event_note, size_cfg = None, cfg
    if blocked and blocked.startswith("event before expiry") and cfg.get("event_size_mult"):
        mult = float(cfg["event_size_mult"])
        event_note = f"{blocked[len('event before expiry: '):]} before expiry — {mult:g}× size"
        size_cfg = {**cfg, "risk_per_trade_pct": cfg["risk_per_trade_pct"] * mult,
                    "max_loss_pct": cfg["max_loss_pct"] * mult}
    elif blocked:
        return blocked
    built, why = build(chain, strategy, spot, cfg, sig.get("invalid") if sig["direction"] == "range" else None)
    if not built:
        return why
    lot = _lot_size(symbol, expiry, cfg)
    if not lot:
        return "lot size unknown"
    lots, why = size(built, lot, size_cfg)
    if not lots:
        return why
    why = live.legs_liquid(built["legs"], chain, cfg)
    if why:
        return why
    c = {**built, "book": book, "variant": variant, "symbol": symbol, "signal_date": iso,
         "signal_ts": sig["signal_ts"], "expiry": expiry, "lot_size": lot, "lots": lots, "regime": label,
         "direction": sig["direction"], "setup": sig["kind"], "invalid": sig.get("invalid"), "iv_pct": iv_pct,
         "vix": round(vix, 2) if vix else None, "spot": spot, "dte": trading_days_to(day, expiry),
         "exit_by": live.last_trading_day_before(expiry), "event_note": event_note}
    with get_db() as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO option_spreads_shadow (book, variant, symbol, signal_date, signal_ts, expiry, "
            "strategy, legs, credit, width, lot_size, lots, regime, direction, setup, invalid, iv_pct, vix, spot, dte, "
            "exit_by, event_note, last_check_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (book, variant, symbol, iso, c["signal_ts"], expiry, c["strategy"], json.dumps(c["legs"]), c["credit"],
             c["width"], lot, lots, label, c["direction"], c["setup"], json.dumps(c["invalid"]), iv_pct, c["vix"],
             spot, c["dte"], c["exit_by"], event_note, now.isoformat(timespec="seconds")))
        if not cur.rowcount:
            return "already recorded for this bar"
        c["id"] = cur.lastrowid
    c["_client"] = client
    return c


def follow(now: datetime | None = None, client=None) -> dict:
    """On each 1H close: value every open v2 spread from live quotes and close it on take profit /
    stop, the 1H close beyond the invalidation level, the regime turning against it, or the 15:15
    1H close on the exit day."""
    from backend.options import spreads as live
    from backend.options.spread_mtf import invalidated
    from backend.system_state import is_paused

    ensure_table()
    cfg = settings()
    now = now or datetime.now()
    iso = now.date().isoformat()
    if not cfg["enabled"]:
        return {"status": "skipped", "reason": "v2 spreads disabled"}
    if is_paused():
        return {"status": "skipped", "reason": "paused"}
    open_sp = spreads("open")
    if not open_sp:
        return {"status": "ok", "followed": 0, "closed": []}
    if client is None:
        try:
            from backend.brokers.kite import get_authenticated_client
            client = get_authenticated_client()
        except Exception as exc:
            return {"status": "error", "reason": f"Kite: {type(exc).__name__}: {exc}"[:200]}
    keys = {sp["id"]: live._leg_keys(sp) for sp in open_sp}
    try:
        quotes = client.quote(sorted({k for m in keys.values() for k in m.values()})) or {}
    except Exception as exc:
        return {"status": "error", "reason": f"quote failed: {type(exc).__name__}"}
    cache: dict = {}
    exit_time = time(15, 15)
    closed, followed = [], 0
    for sp in open_sp:
        prices = {lk: m for lk, key in keys[sp["id"]].items()
                  if (m := live._mid(quotes.get(key) or {})[0]) is not None}
        val = live.value(sp["legs"], prices, live.is_debit(sp["strategy"]))
        if val is None:
            continue
        followed += 1
        src = cfg["regime_source"].get(sp["symbol"], sp["symbol"])
        if src not in cache:
            cache[src] = source_bars(src, now, "1h" in cfg["variants"])
        b = cache[src]
        h1 = completed(b["h1"], "1h", now)
        close_1h = h1[-1]["close"] if h1 and h1[-1]["ts"][:10] == iso else None
        last_day = sp["exit_by"] if now.time() >= exit_time else "9999-12-31"
        reason = live.exit_check(sp, val, iso, last_day, cfg)
        if not reason and invalidated(sp.get("invalid"), sp.get("direction"), close_1h):
            reason = "invalidated"
        if not reason and cfg["regime_flip_exit"]:
            f = frames(b["h1"], b["m15"], b["m5"], sp["variant"])
            label = regime_now(completed(f["regime"], TIMEFRAMES[sp["variant"]]["regime"], now), cfg, sp["variant"])
            if regime_flipped(label, sp["direction"]):
                reason = "regime_flip"
        with get_db() as conn:
            if reason:
                p = live.pnl(sp, val, cfg)
                conn.execute("UPDATE option_spreads_shadow SET status='closed', last_value=?, exit_date=?, exit_value=?, "
                             "exit_reason=?, pnl_points=?, pnl_r=?, pnl_inr=?, last_check_at=? WHERE id=?",
                             (round(val, 2), iso, round(val, 2), reason, p["pnl_points"], p["pnl_r"], p["pnl_inr"],
                              now.isoformat(timespec="seconds"), sp["id"]))
                closed.append({"book": sp["book"], "symbol": sp["symbol"], "reason": reason})
            else:
                conn.execute("UPDATE option_spreads_shadow SET last_value=?, last_check_at=? WHERE id=?",
                             (round(val, 2), now.isoformat(timespec="seconds"), sp["id"]))
    return {"status": "ok", "followed": followed, "closed": closed}


def last_scan() -> dict:
    return dict(_last_scan)


# --- backtest ----------------------------------------------------------------------------------------

_bt = {"status": "idle", "progress": None, "result": None, "error": None}
_bt_lock = threading.Lock()


class _View:
    def __init__(self, bars: list[dict], tf: str):
        self.bars, self.ends = bars, [bar_end(b, tf) for b in bars]

    def upto(self, now: datetime, keep: int) -> list[dict]:
        k = bisect.bisect_right(self.ends, now)
        return self.bars[max(0, k - keep):k]


def _history(name: str) -> dict:
    from backend.marketdata.candles import get_candles
    from backend.marketdata.instruments import spot_instrument
    from backend.options.mtf_backtest import resample_15
    inst = spot_instrument(name)
    if not inst:
        return {"h1": [], "m15": [], "m5": [], "daily": []}
    tok = inst["instrument_token"]
    m5 = get_candles(tok, "5minute")
    m15 = get_candles(tok, "15minute")
    if m5 and (not m15 or m5[0]["ts"] < m15[0]["ts"]):
        m15 = resample_15(m5)
    return {"h1": get_candles(tok, "60minute"), "m15": m15, "m5": m5, "daily": get_candles(tok, "day")}


def backtest(start: date, end: date, variants: list[str] | None = None, split_date: date | None = None,
             symbols: list[str] | None = None, progress: Callable[[str], None] | None = None,
             data: dict | None = None, cfg: dict | None = None) -> dict:
    """Replay both variants bar by bar on stored index bars; price on the signal day's end-of-day
    chain with the v2 construction rules; follow on daily closes (take profit / stop, with the
    overnight-gap model for credit spreads), on that day's 1H closes (invalidation) and regime-bar
    closes (regime flip), exiting at the day's close value."""
    from backend.options import spreads as live
    from backend.options import store
    from backend.options.spread_mtf import invalidated
    from backend.options.spread_research import cost_points, settings as research_settings
    from tradingagents.utils.market_calendar import is_trading_day

    cfg = cfg or settings()
    variants = [v for v in (variants or cfg["variants"]) if v in TIMEFRAMES]
    symbols = symbols or list(cfg["symbols"])
    costs = research_settings()["costs"]
    srcs = {s: cfg["regime_source"].get(s, s) for s in symbols}
    data = data or {src: _history(src) for src in set(srcs.values())}
    results = []
    for vi, v in enumerate(variants):
        tfs = TIMEFRAMES[v]
        trades, skipped, signals = [], defaultdict(int), 0
        for symbol in symbols:
            src = srcs[symbol]
            d_ = data[src]
            f = frames(d_["h1"], d_["m15"], d_["m5"], v)
            if not f["entry"]:
                skipped[f"{symbol}: no {tfs['entry']} history"] += 1
                continue
            reg_view, con_view, ent_view = (_View(f["regime"], tfs["regime"]), _View(f["confirm"], tfs["confirm"]),
                                            _View(f["entry"], tfs["entry"]))
            labels = confirmed_labels(regime_labels(f["regime"], cfg["regime"]), int(cfg["confirm_bars"].get(v, 1)))
            h1_by_day = defaultdict(list)
            for b in d_["h1"]:
                h1_by_day[b["ts"][:10]].append(b)
            daily = {b["ts"][:10]: b for b in d_["daily"]}
            daily_days = sorted(daily)
            reg_by_day = defaultdict(list)
            for i, b in enumerate(f["regime"]):
                reg_by_day[b["ts"][:10]].append(labels[i])
            book = None
            d = max(start, date.fromisoformat(f["entry"][0]["ts"][:10]))
            while d <= end:
                iso = d.isoformat()
                if not is_trading_day(d):
                    d += timedelta(days=1)
                    continue
                if progress:
                    progress(f"{v} · {symbol} · {iso} ({vi + 1}/{len(variants)})")
                if book and iso > book["signal_date"]:
                    chain = store.chain(symbol, iso, book["expiry"])
                    prices = live._prices(chain)
                    reason, val = None, None
                    bar, k = daily.get(iso), bisect.bisect_left(daily_days, iso)
                    prev = daily.get(daily_days[k - 1]) if k > 0 else None
                    if bar and prev and book.get("last_spot"):
                        spot_open = book["last_spot"] * bar["open"] / prev["close"]
                        gv = gap_exit_value(book, spot_open, cfg)
                        if gv is not None:
                            reason, val = "gap_stop", gv
                    if not reason:
                        val = live.value(book["legs"], prices, live.is_debit(book["strategy"]))
                        reason = live.exit_check(book, val, iso, book["exit_by"], cfg)
                        if not reason and val is not None and any(
                                invalidated(book["invalid"], book["direction"], b["close"]) for b in h1_by_day[iso]):
                            reason = "invalidated"
                        if not reason and val is not None and cfg["regime_flip_exit"] and any(
                                regime_flipped(lab, book["direction"]) for lab in reg_by_day[iso]):
                            reason = "regime_flip"
                    if reason and val is not None:
                        cost = cost_points(book, prices or None, costs)
                        res = live.pnl(book, val, cfg)
                        one_r = live.one_r_points(book, cfg)
                        net = res["pnl_points"] - cost
                        trades.append({**book, "exit_date": iso, "exit_value": round(val, 2), "exit_reason": reason,
                                       "pnl_points": round(net, 2), "pnl_r": round(net / one_r, 3) if one_r else 0.0,
                                       "pnl_inr": round(net * book["lot_size"] * book["lots"], 0)})
                        book = None
                    elif chain:
                        book["last_spot"] = next((r.get("underlying") for r in chain if r.get("underlying")),
                                                 book.get("last_spot"))
                if book:
                    d += timedelta(days=1)
                    continue
                lo = bisect.bisect_left(ent_view.ends, datetime.combine(d, time(0, 0)))
                hi = bisect.bisect_right(ent_view.ends, datetime.combine(d, time(23, 59)))
                fired = None
                for kk in range(lo, hi):
                    now = ent_view.ends[kk] + timedelta(minutes=1)
                    reg = reg_view.upto(now, 400)
                    if not reg:
                        continue
                    label = labels[bisect.bisect_right(reg_view.ends, now) - 1]
                    if label not in TREND + ("RANGE",):
                        continue
                    ev = evaluate(v, label, reg, con_view.upto(now, 300), ent_view.upto(now, 200), now, cfg)
                    if ev.get("signal"):
                        fired, fired_label = ev["signal"], label
                        break
                if not fired:
                    d += timedelta(days=1)
                    continue
                signals += 1
                c = _backtest_candidate(symbol, d, fired, fired_label, cfg, store, live)
                if isinstance(c, str):
                    skipped[live._skip_key(c, None)] += 1
                else:
                    book = c
                d += timedelta(days=1)
            if book:
                skipped["still open at the end"] += 1
        results.append({"variant": v, "signals": signals, "trades": trades, "skipped": dict(skipped)})

    def stats(rows):
        s = live._stats(rows)
        if not rows:
            return s
        gains = sum(x["pnl_r"] for x in rows if x["pnl_r"] > 0)
        losses = -sum(x["pnl_r"] for x in rows if x["pnl_r"] < 0)
        return {**s, "profit_factor": round(gains / losses, 2) if losses else None,
                "total_inr": round(sum(x["pnl_inr"] for x in rows), 0)}

    rows = []
    for r in results:
        t = r["trades"]
        row = {"variant": r["variant"], "label": " → ".join(TIMEFRAMES[r["variant"]].values()),
               "signal_days": r["signals"], "all": stats(t),
               "by_symbol": {s: stats([x for x in t if x["symbol"] == s]) for s in symbols},
               "by_strategy": {s: stats([x for x in t if x["strategy"] == s]) for s in sorted({x["strategy"] for x in t})},
               "by_regime": {s: stats([x for x in t if x["regime"] == s]) for s in sorted({x["regime"] for x in t})},
               "by_exit": {s: stats([x for x in t if x["exit_reason"] == s]) for s in sorted({x["exit_reason"] for x in t})},
               "skipped": dict(sorted(r["skipped"].items(), key=lambda kv: -kv[1])),
               "trades": [{k: x.get(k) for k in ("symbol", "signal_ts", "strategy", "regime", "dte", "credit", "width",
                                                 "exit_date", "exit_reason", "pnl_r", "pnl_inr")} for x in t][-80:]}
        if split_date:
            cut = split_date.isoformat()
            row["by_period"] = {"train": stats([x for x in t if x["signal_date"] < cut]),
                                "test": stats([x for x in t if x["signal_date"] >= cut])}
        rows.append(row)
    coverage = {src: {k: (d_[k][0]["ts"][:10] if d_[k] else None) for k in ("h1", "m15", "m5")} for src, d_ in data.items()}
    return {"status": "ok", "start": start.isoformat(), "end": end.isoformat(),
            "split_date": split_date.isoformat() if split_date else None, "coverage": coverage, "variants": rows,
            "limitations": [
                "Entries are priced on the signal day's closing option prices (no intraday chains are stored); no "
                "bid-ask check.",
                "Take profit and stop are checked on daily closes; invalidation on that day's 1H closes and the regime "
                "flip on that day's regime bars, exiting at the day's close value.",
                "Overnight gaps (credit spreads only): when the index opens where the spread's intrinsic value is "
                "already past the stop, the exit is at that value instead of the stop. SENSEX's open is NIFTY's gap "
                "applied to SENSEX's previous close.",
                "The 1h variant needs 5-minute history (from the NIFTY options history download); days without it "
                "can't signal — see coverage.",
                "SENSEX is timed on NIFTY's bars (as live). Costs: the research cost model."]}


def _backtest_candidate(symbol: str, d: date, sig: dict, label: str, cfg: dict, store, live) -> dict | str:
    iso = d.isoformat()
    exps = store.expiries(symbol, iso)
    eligible = eligible_expiries(d, exps, cfg)
    if not eligible:
        return "no expiry in the window" if exps else "no option file that day"
    far = pick_expiry(eligible, debit=False)
    chain = store.chain(symbol, iso, far)
    vix = store.vix_on(iso)
    iv_pct = live.iv_percentile(symbol, d, live.atm_iv(chain), cfg)
    if sig["direction"] == "range":
        strategy = "iron_condor"
    else:
        strategy = live.by_iv("bull_put" if sig["direction"] == "up" else "bear_call", iv_pct, vix, cfg)
    expiry = pick_expiry(eligible, live.is_debit(strategy))
    if expiry != far:
        chain = store.chain(symbol, iso, expiry)
    spot = next((r.get("underlying") for r in chain if r.get("underlying")), None) or \
        next((r.get("forward") for r in chain if r.get("forward")), None)
    if not chain or not spot:
        return "no chain or spot"
    if vix is not None and vix > cfg["max_vix"]:
        return f"India VIX above {cfg['max_vix']:g}"
    blocked = live._blocked(d, expiry)
    size_cfg = cfg
    if blocked and blocked.startswith("event before expiry") and cfg.get("event_size_mult"):
        mult = float(cfg["event_size_mult"])
        size_cfg = {**cfg, "risk_per_trade_pct": cfg["risk_per_trade_pct"] * mult, "max_loss_pct": cfg["max_loss_pct"] * mult}
    elif blocked:
        return blocked
    built, why = build(chain, strategy, spot, cfg, sig.get("invalid") if sig["direction"] == "range" else None)
    if not built:
        return f"{strategy}: {why}"
    lot = next((int(r["lot_size"]) for r in chain if r.get("lot_size")), None) or cfg["lot_sizes"].get(symbol)
    lots, why = size(built, lot, size_cfg)
    if not lots:
        return why
    return {**built, "symbol": symbol, "signal_date": iso, "signal_ts": sig["signal_ts"], "expiry": expiry,
            "lot_size": lot, "lots": lots, "regime": label, "direction": sig["direction"],
            "invalid": sig.get("invalid"), "iv_pct": iv_pct, "vix": vix, "dte": trading_days_to(d, expiry),
            "exit_by": live.last_trading_day_before(expiry), "last_spot": spot}


def backtest_status() -> dict:
    with _bt_lock:
        return dict(_bt)


def start_backtest(start: date, end: date, variants: list[str] | None, split_date: date | None) -> dict:
    with _bt_lock:
        if _bt["status"] == "running":
            return {"status": "busy"}
        _bt.update(status="running", progress="starting", result=None, error=None)

    def progress(msg: str) -> None:
        with _bt_lock:
            _bt["progress"] = msg

    def body() -> None:
        try:
            res = backtest(start, end, variants, split_date, progress=progress)
            with _bt_lock:
                _bt.update(status="done", result=res, progress=None)
        except Exception as exc:
            log.exception("v2 spread backtest failed")
            with _bt_lock:
                _bt.update(status="error", error=f"{type(exc).__name__}: {exc}", progress=None)

    threading.Thread(target=body, name="spread-v2-backtest", daemon=True).start()
    return {"status": "started"}
