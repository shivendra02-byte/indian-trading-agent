"""Volatility state per instrument and per market (asked 9 Dec 2026), separate from the direction
regime: a market can be HIGH volatility and trending up. Config ``global.volatility`` (off live).

* **State per bar** (``series()``, point in time — bar ``i`` uses bars up to ``i`` only):
  ``rv_ratio`` = 20-bar realised volatility ÷ its average over the last ``rv_base_days`` bars;
  ``atr_ratio`` = ATR(14) ÷ its 50-bar average; ``atr_pct`` = ATR(14)'s percentile over 252 bars —
  ATR taken as a % of the close, so a rising price alone never looks like rising volatility.
  - **EXTREME** at once when ``rv_ratio >= extreme_rv_ratio`` or ``atr_pct >= extreme_atr_pct``.
  - **HIGH** after ``enter_bars`` bars in a row with ``rv_ratio >= enter_ratio`` (and, with
    ``require_atr_confirm``, ATR expansion or percentile as well); it ends only after
    ``exit_bars`` bars in a row with ``rv_ratio < exit_ratio`` and ``atr_ratio < exit_atr_ratio``
    (hysteresis, so the label does not flick on and off around 1.5).
  - else NORMAL.
* **Shock flags** (notes only, never a regime): the bar's true range ≥ ``shock_tr_atr`` × the
  previous ATR, or a gap ≥ ``shock_gap_pct`` % from the previous close.
* **Size** (``size_mult()``): the instrument's own state and its market's (NSE: NIFTY daily;
  MCX: the commodity's own 4H state with its daily state as the market) → either EXTREME:
  ``size.extreme`` (0 = no new trade); both HIGH: ``size.both_high``; one HIGH: ``size.one_high``.
* ``combined_size_mult(c)`` multiplies the MCX daily-context multiplier and this one — the one
  number the scans, the journal tracker and the backtests size with.
"""

from __future__ import annotations

import bisect
import math
from typing import Sequence

from backend.signals.indicators import atr as atr_series

NORMAL, HIGH, EXTREME = "NORMAL", "HIGH", "EXTREME"


def settings():
    from backend.decision.config import get_config
    return get_config().global_.volatility


def applies(segment: str) -> bool:
    cfg = settings()
    return bool(cfg.enabled) and segment in cfg.books


def series(bars: Sequence[dict], cfg=None) -> list[dict | None]:
    """State for every bar (None until there is enough history)."""
    cfg = cfg or settings()
    n = len(bars)
    out: list[dict | None] = [None] * n
    if n < cfg.rv_days + 2:
        return out
    closes = [b["close"] for b in bars]
    rets = [None] + [math.log(closes[i] / closes[i - 1]) if closes[i - 1] and closes[i] else 0.0 for i in range(1, n)]
    rv: list[float | None] = [None] * n
    for i in range(cfg.rv_days, n):
        w = rets[i - cfg.rv_days + 1:i + 1]
        m = sum(w) / len(w)
        rv[i] = math.sqrt(sum((x - m) ** 2 for x in w) / (len(w) - 1))
    # ATR as a % of the close: a raw ATR rises with price, so in any long uptrend it would sit at
    # its 252-bar high (percentile 100 = "EXTREME") with nothing unusual going on
    raw_atr = atr_series(list(bars), cfg.atr_period)
    atr = [a / closes[i] if a is not None and closes[i] else None for i, a in enumerate(raw_atr)]
    state, run_in, run_out = NORMAL, 0, 0
    rv_win: list[float] = []          # rolling windows kept in step with i (sums for speed)
    atr_win: list[float] = []
    pct_win: list[float] = []         # the last atr_pct_bars ATRs, in arrival order
    pct_sorted: list[float] = []      # the same values, sorted (bisect)
    rv_sum = atr_sum = 0.0
    for i in range(n):
        if rv[i] is not None:
            rv_win.append(rv[i])
            rv_sum += rv[i]
            if len(rv_win) > cfg.rv_base_days:
                rv_sum -= rv_win.pop(0)
        if atr[i] is not None:
            atr_win.append(atr[i])
            atr_sum += atr[i]
            if len(atr_win) > cfg.atr_avg_bars:
                atr_sum -= atr_win.pop(0)
            pct_win.append(atr[i])
            bisect.insort(pct_sorted, atr[i])
            if len(pct_win) > cfg.atr_pct_bars:
                old = pct_win.pop(0)
                del pct_sorted[bisect.bisect_left(pct_sorted, old)]
        # enough history for a meaningful baseline / percentile (else early bars read EXTREME)
        if rv[i] is None or atr[i] is None or len(rv_win) < min(cfg.rv_base_days, 60):
            continue
        mean_rv = rv_sum / len(rv_win)
        rv_ratio = rv[i] / mean_rv if mean_rv else 1.0
        atr_ratio = atr[i] / (atr_sum / len(atr_win)) if atr_sum else 1.0
        atr_pct = (100.0 * bisect.bisect_right(pct_sorted, atr[i]) / len(pct_sorted)
                   if len(pct_sorted) >= min(cfg.atr_pct_bars, 100) else None)
        pct = atr_pct if atr_pct is not None else 0.0
        high_now = rv_ratio >= cfg.enter_ratio and (not cfg.require_atr_confirm or atr_ratio >= cfg.atr_expansion
                                                    or pct >= cfg.atr_pct_high)
        calm_now = rv_ratio < cfg.exit_ratio and atr_ratio < cfg.exit_atr_ratio
        run_in = run_in + 1 if high_now else 0
        run_out = run_out + 1 if calm_now else 0
        if state == NORMAL and run_in >= cfg.enter_bars:
            state = HIGH
        elif state == HIGH and run_out >= cfg.exit_bars:
            state = NORMAL
        # a 95th-percentile ATR happens on ~5% of bars by definition, calm market or not, so by
        # default it counts as EXTREME only while realised volatility is also above enter_ratio
        extreme = rv_ratio >= cfg.extreme_rv_ratio or (
            pct >= cfg.extreme_atr_pct and (not cfg.extreme_pct_needs_rv or rv_ratio >= cfg.enter_ratio))
        out[i] = {"state": EXTREME if extreme else state, "rv_ratio": round(rv_ratio, 2),
                  "atr_ratio": round(atr_ratio, 2), "atr_pct": None if atr_pct is None else round(atr_pct, 1),
                  "shock": _shock(bars, raw_atr, i, cfg)}
    return out


def _shock(bars, atr, i, cfg) -> list[str]:
    if i < 1 or atr[i - 1] is None:
        return []
    b, prev = bars[i], bars[i - 1]["close"]
    flags = []
    tr = max(b["high"] - b["low"], abs(b["high"] - prev), abs(b["low"] - prev))
    if atr[i - 1] and tr >= cfg.shock_tr_atr * atr[i - 1]:
        flags.append(f"shock bar: range {tr / atr[i - 1]:.1f}x ATR")
    if prev and abs(b["open"] / prev - 1) * 100 >= cfg.shock_gap_pct:
        flags.append(f"gap {100 * (b['open'] / prev - 1):+.1f}%")
    return flags


def current(bars: Sequence[dict], cfg=None) -> dict | None:
    """The state of the last bar (uses enough history for the hysteresis to settle)."""
    cfg = cfg or settings()
    need = cfg.atr_pct_bars + cfg.rv_base_days + 20
    s = series(list(bars)[-need:], cfg)
    return s[-1] if s else None


def size_mult(own: dict | None, market: dict | None, cfg=None) -> tuple[float, str | None]:
    cfg = cfg or settings()
    a, m = (own or {}).get("state"), (market or {}).get("state")
    if EXTREME in (a, m):
        who = "instrument" if a == EXTREME else "market"
        return cfg.size.extreme, f"extreme volatility ({who})"
    if a == HIGH and m == HIGH:
        return cfg.size.both_high, "high volatility (instrument and market)"
    if HIGH in (a, m):
        return cfg.size.one_high, f"high volatility ({'instrument' if a == HIGH else 'market'})"
    return 1.0, None


def tag(c: dict, own: dict | None, market: dict | None, cfg=None) -> None:
    """Record both states on a candidate and its size multiplier; at multiplier 0 (EXTREME with
    ``size.extreme: 0``) the candidate is no longer valid (still journaled / tracked)."""
    cfg = cfg or settings()
    mult, note = size_mult(own, market, cfg)
    c["vol"] = {"own": (own or {}).get("state"), "market": (market or {}).get("state"),
                "own_rv_ratio": (own or {}).get("rv_ratio"), "own_atr_pct": (own or {}).get("atr_pct"),
                "shock": (own or {}).get("shock") or [], "note": note}
    c["vol_size_mult"] = mult
    if note and mult:
        c["vol"]["note"] = f"{note}: risk x {mult:g}"
    if mult == 0 and c.get("valid"):
        c["valid"] = False
        c["reject_reason"] = f"{note}: no new trade"
        stages = c.setdefault("stages", [])
        stages.append({"stage": "sizing", "decision": "fail", "reason": c["reject_reason"]})


def note(c: dict) -> str | None:
    v = c.get("vol") or {}
    parts = [p for p in ([v.get("note")] + list(v.get("shock") or [])) if p]
    return "; ".join(parts) or None


def combined_size_mult(c: dict) -> float:
    """MCX daily context × volatility state. (The permission matrix's ``risk_mult`` — HIGH_VOL
    pullbacks 0.5 — is recorded on candidates but has never sized trades; left as it is.)"""
    m = 1.0
    for k in ("context_risk_mult", "vol_size_mult"):
        v = c.get(k)
        if v is not None:
            m *= float(v)
    return m
