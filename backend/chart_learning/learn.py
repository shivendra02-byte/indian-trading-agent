"""Learn a rule from your confirmed marks, then test it on every lookalike in history.

1. Features of each mark's bar (``features.at``) and of every other bar of the same timeframe on the
   study's instruments (the baseline).
2. The rule: for a feature, your marks' band (``band_low``–``band_high`` quantiles). Features join one
   at a time, the one that leaves the fewest baseline bars first, while the rule still describes at
   least ``min_mark_coverage`` of your marks, each new one removes ``min_gain`` of what is left, and it
   keeps ordinary bars at most ``max_keep_ratio`` times as often as your charts (else it is noise).
3. Lookalikes: every baseline bar inside every band, at most one per instrument per ``cooldown_bars``,
   and none near your own marks (so your hand-picked winners never grade the rule).
4. One outcome model for your marks and the lookalikes: entry at the bar's close, stop the median of
   your stops in ATR (or ``default_stop_atr``), target ``target_r`` R, out after ``hold_bars``;
   stop first when a bar touches both; gaps fill at the open; costs from ``cost_bps``.

Your marks' own result is shown but labelled hindsight: you picked those after the move.
"""
from __future__ import annotations

import bisect
import logging
import statistics
import threading
from collections import defaultdict
from datetime import date, datetime

from backend.chart_learning import bars as B, features as F, store
from backend.chart_learning.settings import load as settings

log = logging.getLogger(__name__)
_lock = threading.Lock()
_running: dict = {"id": None}


def _quantile(vals: list[float], q: float) -> float:
    s = sorted(vals)
    if len(s) == 1:
        return s[0]
    pos = q * (len(s) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def _inside(feat: dict | None, rule: dict) -> bool:
    if not feat:
        return False
    v = feat.get(rule["key"])
    return v is not None and rule["low"] <= v <= rule["high"]


def learn_rule(marks: list[dict], baseline: list[dict], cfg: dict) -> dict:
    """``marks`` / ``baseline``: feature dicts. Returns the rule and how much it narrows things down."""
    lo_q, hi_q = float(cfg.get("band_low", 0.1)), float(cfg.get("band_high", 0.9))
    min_cov, min_gain = float(cfg.get("min_mark_coverage", 0.6)), float(cfg.get("min_gain", 0.05))
    max_ratio = float(cfg.get("max_keep_ratio", 0.5))
    min_removed = int(cfg.get("min_bars_removed", 10))
    bands = []
    for key in F.KEYS:
        vals = [m[key] for m in marks if m.get(key) is not None]
        if len(vals) < max(2, 0.8 * len(marks)):
            continue
        bands.append({"key": key, "label": F.LABELS[key], "low": round(_quantile(vals, lo_q), 4),
                      "high": round(_quantile(vals, hi_q), 4)})
    for b in bands:
        b["marks_inside_pct"] = round(100 * sum(_inside(m, b) for m in marks) / len(marks))
        b["bars_inside_pct"] = round(100 * sum(_inside(f, b) for f in baseline) / len(baseline), 1) if baseline else None
    chosen: list[dict] = []
    left_marks, left_base = list(marks), list(baseline)
    while len(chosen) < int(cfg.get("max_rules", 5)) and left_base:
        best = None
        for b in bands:
            if b in chosen:
                continue
            m_keep = [m for m in left_marks if _inside(m, b)]
            if len(m_keep) < min_cov * len(marks):
                continue
            b_keep = sum(1 for f in left_base if _inside(f, b))
            removed = 1 - b_keep / len(left_base)
            # a feature that keeps ordinary bars about as often as your charts says nothing about them
            if removed < min_gain or len(left_base) - b_keep < min_removed \
                    or (b_keep / len(left_base)) > max_ratio * (len(m_keep) / len(left_marks)):
                continue
            if best is None or b_keep < best[1]:
                best = (b, b_keep, m_keep)
        if best is None:
            break
        b, _, m_keep = best
        chosen.append(b)
        left_marks = m_keep
        left_base = [f for f in left_base if _inside(f, b)]
    return {"rules": chosen, "bands": bands,
            "marks_covered_pct": round(100 * len(left_marks) / len(marks)) if marks else 0,
            "bars_passing_pct": round(100 * len(left_base) / len(baseline), 2) if baseline else None}


def simulate(bars: list[dict], i: int, direction: str, stop_dist: float, target_r: float, hold: int) -> dict | None:
    """Entry at bar ``i``'s close. None when there aren't ``hold`` bars after it yet (still open)."""
    if stop_dist <= 0 or i + 1 >= len(bars):
        return None
    d = 1 if direction == "long" else -1
    entry = bars[i]["close"]
    stop, target = entry - d * stop_dist, entry + d * target_r * stop_dist
    best = 0.0
    for j in range(i + 1, min(len(bars), i + 1 + hold)):
        b = bars[j]
        if d > 0:
            if b["open"] <= stop:
                return _out(entry, b["open"], d, stop_dist, "stop (gap)", j - i, best)
            if b["low"] <= stop:
                return _out(entry, stop, d, stop_dist, "stop", j - i, best)
            if b["open"] >= target:
                return _out(entry, b["open"], d, stop_dist, "target (gap)", j - i, max(best, target_r))
            if b["high"] >= target:
                return _out(entry, target, d, stop_dist, "target", j - i, target_r)
            best = max(best, (b["high"] - entry) / stop_dist)
        else:
            if b["open"] >= stop:
                return _out(entry, b["open"], d, stop_dist, "stop (gap)", j - i, best)
            if b["high"] >= stop:
                return _out(entry, stop, d, stop_dist, "stop", j - i, best)
            if b["open"] <= target:
                return _out(entry, b["open"], d, stop_dist, "target (gap)", j - i, max(best, target_r))
            if b["low"] <= target:
                return _out(entry, target, d, stop_dist, "target", j - i, target_r)
            best = max(best, (entry - b["low"]) / stop_dist)
    if i + hold >= len(bars):
        return None
    return _out(entry, bars[i + hold]["close"], d, stop_dist, "time", hold, best)


def _out(entry, exit_, d, stop_dist, reason, held, mfe) -> dict:
    return {"entry": entry, "exit": exit_, "r_gross": round(d * (exit_ - entry) / stop_dist, 3),
            "exit_reason": reason, "bars_held": held, "mfe_r": round(mfe, 2)}


def stats(rs: list[float]) -> dict:
    if not rs:
        return {"n": 0}
    wins = [r for r in rs if r > 0]
    loss = -sum(r for r in rs if r <= 0)
    eq = peak = dd = 0.0
    for r in rs:
        eq += r
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    return {"n": len(rs), "win_pct": round(100 * len(wins) / len(rs)), "avg_r": round(sum(rs) / len(rs), 3),
            "total_r": round(sum(rs), 2), "pf": round(sum(wins) / loss, 2) if loss > 0 else None,
            "max_drawdown_r": round(dd, 2)}


# --- the study ---------------------------------------------------------------------------------------

def _turnover(daily: list[dict]) -> float:
    last = daily[-20:]
    return sum(b["close"] * (b.get("volume") or 0) for b in last) / len(last) if last else 0.0


def universe(market: str, mark_symbols: list[str]) -> list[str]:
    """Instruments the lookalikes are searched on (your marks' symbols always included)."""
    from backend.marketdata.candles import get_candles
    from backend.marketdata.store import MCX_UNDERLYINGS
    cfg = settings()["universe"]
    if market == "mcx":
        return sorted(set(MCX_UNDERLYINGS) | set(mark_symbols))
    names: list[tuple[str, int]] = []
    if market == "nse_futures":
        from backend.marketdata.instruments import fno_universe
        names = [(s["symbol"], s["spot_token"]) for s in fno_universe() if s.get("spot_token")]
        size = int(cfg.get("nse_futures_symbols", 60))
    else:
        from backend.marketdata.cash_universe import cash_universe
        names = [(s["symbol"], s["spot_token"]) for s in cash_universe() if s.get("spot_token")]
        size = int(cfg.get("cash_symbols", 200))
    ranked = sorted(((_turnover(get_candles(tok, "day", limit=25)), sym) for sym, tok in names), reverse=True)
    return list(dict.fromkeys(list(mark_symbols) + [sym for _, sym in ranked[:size]]))


def _stop_atr(marks: list[dict], cfg: dict) -> tuple[float, str]:
    """Median of your stops, in ATR of the marked bar (clamped), else the default."""
    out = [m["stop_atr"] for m in marks if m.get("stop_atr")]
    lo, hi = float(cfg.get("min_stop_atr", 0.5)), float(cfg.get("max_stop_atr", 4.0))
    if out:
        return round(min(hi, max(lo, statistics.median(out))), 2), f"median of your {len(out)} stops"
    return float(cfg.get("default_stop_atr", 1.5)), "default (your charts gave no stop)"


def run_study(params: dict, progress=lambda msg: None) -> dict:
    """``params``: direction, timeframe, market (mcx / nse), tag (optional)."""
    cfg = settings()
    direction, tf, market_in, tag = params["direction"], params["timeframe"], params["market"], params.get("tag")
    tcfg, ocfg, lcfg = cfg["timeframes"][tf], cfg["outcome"], cfg["learn"]
    study_mkt = B.study_market(market_in, tf)
    all_marks = [m for m in store.list_marks("confirmed")
                 if m["direction"] == direction and m["timeframe"] == tf and m.get("market") == market_in
                 and (not tag or (m.get("tag") or "") == tag)]
    if not all_marks:
        raise ValueError("no confirmed charts for this direction / timeframe / market")
    symbols = universe(study_mkt, sorted({m["symbol"] for m in all_marks}))
    raw_by_sym: dict[str, dict] = {}
    for n, sym in enumerate(symbols, 1):
        progress(f"reading bars {n}/{len(symbols)}: {sym}")
        try:
            s = B.series(sym, tf)
        except Exception as exc:   # one instrument never stops the study
            log.warning("chart learning: %s skipped (%s)", sym, exc)
            continue
        if len(s["bars"]) >= int(tcfg.get("min_history_bars", 120)):
            raw_by_sym[sym] = {"raw": F.compute(s["bars"], s["htf"], s["daily"], s["htf_is_daily"]), "bars": s["bars"]}
    # your marks: features + their own outcome (hindsight)
    marks_used, skipped = [], []
    for m in all_marks:
        series_ = raw_by_sym.get(m["symbol"])
        if not series_:
            skipped.append({"id": m["id"], "reason": "not enough stored bars"})
            continue
        ts = [b["ts"] for b in series_["bars"]]
        i = bisect.bisect_left(ts, m["bar_ts"])
        if i >= len(ts) or ts[i] != m["bar_ts"]:
            skipped.append({"id": m["id"], "reason": "its bar is no longer stored"})
            continue
        feat = F.at(series_["raw"], i, direction)
        if not feat:
            skipped.append({"id": m["id"], "reason": "too early in the stored history (warm-up)"})
            continue
        atr_i = series_["raw"]["atr"][i]
        stop_atr = None
        if m.get("stop_price") and atr_i:
            dist = (series_["bars"][i]["close"] - m["stop_price"]) * (1 if direction == "long" else -1)
            stop_atr = dist / atr_i if dist > 0 else None
        marks_used.append({"id": m["id"], "symbol": m["symbol"], "i": i, "bar_ts": m["bar_ts"], "features": feat,
                           "stop_atr": stop_atr})
    if not marks_used:
        raise ValueError("none of the confirmed charts could be read on stored bars: " +
                         "; ".join(f"#{s['id']} {s['reason']}" for s in skipped))
    progress("finding what your charts have in common")
    cooldown = int(tcfg.get("cooldown_bars", 10))
    near_mark = defaultdict(list)
    for m in marks_used:
        near_mark[m["symbol"]].append(m["i"])
    baseline, where = [], []
    for sym, s in raw_by_sym.items():
        for i in range(F.WARMUP, len(s["bars"])):
            f = F.at(s["raw"], i, direction)
            if f:
                baseline.append(f)
                where.append((sym, i))
    rule = learn_rule([m["features"] for m in marks_used], baseline, lcfg)
    stop_atr, stop_from = _stop_atr(marks_used, ocfg)
    target_r, hold = float(ocfg.get("target_r", 2.0)), int(tcfg.get("hold_bars", 20))
    bps = float((ocfg.get("cost_bps") or {}).get(study_mkt, 4))
    progress("testing every lookalike in history")
    starts = [s["bars"][F.WARMUP]["ts"][:10] for s in raw_by_sym.values() if len(s["bars"]) > F.WARMUP]
    ends = [s["bars"][-1]["ts"][:10] for s in raw_by_sym.values() if s["bars"]]
    first, last = (min(starts), max(ends)) if starts and ends else (None, None)
    split = None
    if first and last:
        d0, d1 = date.fromisoformat(first), date.fromisoformat(last)
        split = date.fromordinal(d0.toordinal() + int((d1 - d0).days * float(lcfg.get("split_fraction", 0.7)))).isoformat()

    def outcome(sym: str, i: int) -> dict | None:
        s = raw_by_sym[sym]
        a = s["raw"]["atr"][i]
        if not a:
            return None
        res = simulate(s["bars"], i, direction, stop_atr * a, target_r, hold)
        if res is None:
            return None
        cost = 2 * bps / 1e4 * res["entry"] / (stop_atr * a)
        return {**res, "cost_r": round(cost, 3), "r": round(res["r_gross"] - cost, 3)}

    looks, last_at = [], {}
    if rule["rules"]:
        for (sym, i), f in zip(where, baseline):
            if not all(_inside(f, r) for r in rule["rules"]):
                continue
            if i - last_at.get(sym, -10**9) < cooldown:
                continue
            if any(abs(i - k) < cooldown for k in near_mark.get(sym, ())):
                continue
            last_at[sym] = i
            res = outcome(sym, i)
            if res:
                looks.append({"symbol": sym, "bar_ts": raw_by_sym[sym]["bars"][i]["ts"], **res})
    mark_rows = []
    for m in marks_used:
        res = outcome(m["symbol"], m["i"])
        mark_rows.append({"id": m["id"], "symbol": m["symbol"], "bar_ts": m["bar_ts"],
                          "inside_rule": all(_inside(m["features"], r) for r in rule["rules"]) if rule["rules"] else None,
                          **(res or {"exit_reason": "still open"})})

    def group(rows, key):
        g = defaultdict(list)
        for r in rows:
            g[key(r)].append(r["r"])
        return {k: stats(v) for k, v in sorted(g.items())}

    before = [r for r in looks if split and r["bar_ts"][:10] < split]
    after = [r for r in looks if split and r["bar_ts"][:10] >= split]
    out = {
        "params": {**params, "study_market": study_mkt}, "marks_total": len(all_marks), "marks_used": len(marks_used),
        "marks_skipped": skipped, "min_marks": int(lcfg.get("min_marks", 30)),
        "too_few_marks": len(marks_used) < int(lcfg.get("min_marks", 30)),
        "rule": rule, "instruments": len(raw_by_sym), "bars_checked": len(baseline),
        "history": {"from": first, "to": last, "split": split},
        "outcome_model": {"stop_atr": stop_atr, "stop_from": stop_from, "target_r": target_r, "hold_bars": hold,
                          "cost_bps_per_side": bps},
        "your_marks": {"note": "hindsight: you picked these after the move", "stats": stats([r["r"] for r in mark_rows if "r" in r]),
                       "rows": mark_rows},
        "lookalikes": {"all": stats([r["r"] for r in looks]), "before_split": stats([r["r"] for r in before]),
                       "after_split": stats([r["r"] for r in after]),
                       "before_costs": stats([r["r_gross"] for r in looks]),
                       "by_symbol": group(looks, lambda r: r["symbol"]),
                       "by_year": group(looks, lambda r: r["bar_ts"][:4]),
                       "by_exit": group(looks, lambda r: r["exit_reason"]),
                       "rows": looks[-300:]},
    }
    out["verdict"] = verdict(out)
    return out


def verdict(out: dict) -> str:
    after = out["lookalikes"]["after_split"]
    if not out["rule"]["rules"]:
        return "No rule: nothing separated your charts from ordinary bars. Add more charts of one kind of trade."
    if out["too_few_marks"]:
        lead = f"Only {out['marks_used']} charts (needs {out['min_marks']}): treat this as a first look. "
    else:
        lead = ""
    if (after.get("n") or 0) < 30:
        return lead + f"Too few lookalikes after {out['history']['split']} ({after.get('n') or 0}) to judge."
    if (after.get("avg_r") or 0) > 0 and (out["lookalikes"]["before_split"].get("avg_r") or 0) > 0:
        return lead + "Lookalikes made money before and after the split, after costs: worth a shadow test."
    return lead + "Lookalikes did not make money in both periods after costs: the pattern on your charts doesn't hold up."


def start(params: dict) -> int:
    with _lock:
        if _running["id"]:
            raise RuntimeError(f"study #{_running['id']} is still running")
        sid = store.create_study(params)
        _running["id"] = sid

    def work():
        try:
            result = run_study(params, progress=lambda msg: store.update_study(sid, progress=msg))
            store.update_study(sid, status="done", progress="done", result=result,
                               finished_at=datetime.now().isoformat(timespec="seconds"))
        except Exception as exc:
            log.warning("chart learning study %s failed: %s", sid, exc)
            store.update_study(sid, status="error", progress=f"{type(exc).__name__}: {exc}"[:300],
                               finished_at=datetime.now().isoformat(timespec="seconds"))
        finally:
            with _lock:
                _running["id"] = None

    threading.Thread(target=work, name=f"chart-study-{sid}", daemon=True).start()
    return sid


def running() -> int | None:
    return _running["id"]
