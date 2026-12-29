"""The four stock strategies on daily bars: buys only (shares can't be held short overnight). Pure functions.

Every rule uses completed bars up to the signal day ``t`` only; the entry is the next session's open. A book's
rule that needs judgement is written here as an exact condition, so it is our reading of the book, not the book.

  first_touch    Brooks's "20 gap bars": at least ``gap_bars`` days entirely above the 20-day average, then the
                 first bar to touch it. Not after a very steep rise. Buy after a close above the previous high.
  second_entry   Brooks's "High 2": a dip from a new high in an uptrend. The first bar above the previous bar's
                 high is count 1; after another leg down the next one is count 2 and is bought.
  panic_retest   Coulling's buying climax and low-volume test: a long lower wick on very heavy volume after a
                 fall, then a return near that low on ordinary volume that closes up.
  breakout_dip   a strong candle on heavy volume out of a range, a dip that holds above the range, then a close
                 above the previous high.

Details read off the books' chart pictures are optional settings, off unless a rule sets them (Auto-Tune tests them):
  buy_stop          order at the signal day's high for the next session, not the next open (Brooks, Reversals fig. 22.2)
  target_top_min_r  target = the high before the dip, skipped when it is nearer than this many R (Brooks, Trends)
  min_close_pos     the signal day closes at least this far up its range (Brooks: a signal bar closing near its high)
  max_red_run       no second entry after more red days in a row than this (Brooks, Trading Ranges fig. 17.1)
  climax_days       heavy volume on any of the last n days up to the panic candle (Coulling fig. 6.17, 10.10)
  test_candle       the retest is a small body with a deep lower wick, any colour (Coulling fig. 5.12)
  clear_atr         the breakout closes this many ATR above the range ("clear water", Coulling fig. 7.16)
  max_dip_volume    average volume of the dip after a breakout, x normal (Coulling fig. 7.16)
"""

from __future__ import annotations

import zlib
from datetime import date

KEYS = ("first_touch", "second_entry", "panic_retest", "breakout_dip")
CONTROL_EVERY = 20               # ordinary days: one entry a stock every 20 sessions


def indicators(bars: list[dict]) -> dict:
    from backend.signals.indicators import atr, ema
    closes = [b["close"] for b in bars]
    vols = [float(b.get("volume") or 0) for b in bars]
    ratio: list[float | None] = []
    traded: list[float | None] = []
    total = money = 0.0
    for i, v in enumerate(vols):       # against the 50 bars before it
        ratio.append(v / (total / 50) if i >= 50 and total > 0 else None)
        total += v - (vols[i - 50] if i >= 50 else 0.0)
        money += v * closes[i] - (vols[i - 20] * closes[i - 20] if i >= 20 else 0.0)
        traded.append(money / 20 / 1e7 if i >= 19 else None)
    return {"ema20": ema(closes, 20), "ema50": ema(closes, 50), "atr": atr(bars, 14), "vol": ratio,
            "turnover_cr": traded}


def liquid(x: dict, t: int, cfg: dict) -> bool:
    """Average turnover of the last 20 days at least ``min_turnover_cr`` (Rs crore; unset = no floor)."""
    floor = cfg.get("min_turnover_cr")
    return not floor or (x["turnover_cr"][t] or 0) >= floor


def _uptrend(bars: list[dict], x: dict, t: int) -> bool:
    e20, e50 = x["ema20"][t], x["ema50"][t]
    before = x["ema50"][t - 10] if t >= 10 else None
    return None not in (e20, e50, before) and e20 > e50 > before and bars[t]["close"] > e50


def _sig(bars: list[dict], t: int, start: int, rank: float, why: str) -> dict:
    return {"t": t, "low": min(b["low"] for b in bars[start:t + 1]), "first": start, "rank": round(rank, 4), "why": why}


def _strong_close(b: dict, cfg: dict) -> bool:
    return b["close"] - b["low"] >= (cfg.get("min_close_pos") or 0) * (b["high"] - b["low"])


def _strength(bars: list[dict], t: int) -> float:
    """Return over about six months: which signals come first when an evening has too many."""
    k = max(0, t - 126)
    return bars[t]["close"] / bars[k]["close"] - 1


def first_touch(bars: list[dict], x: dict, cfg: dict) -> list[dict]:
    out, run, steep = [], 0, []
    for k, b in enumerate(bars):
        avg, a = x["ema20"][k], x["atr"][k]
        if avg is None or not a:
            continue
        if b["low"] > avg:
            run += 1
            steep.append((b["close"] - avg) / a)
            continue
        gap, peak = run, max(steep[-int(cfg["gap_bars"]):], default=0.0)
        run, steep = 0, []
        if gap < cfg["gap_bars"] or peak > cfg["max_climax_atr"]:
            continue
        for t in range(k, min(len(bars), k + int(cfg["confirm_days"]) + 1)):
            if not _uptrend(bars, x, t):
                break
            if bars[t]["close"] > bars[t - 1]["high"] and bars[t]["close"] > bars[t]["open"] and _strong_close(bars[t], cfg):
                out.append({**_sig(bars, t, k, _strength(bars, t), f"first touch after {gap} days above the 20-day average"),
                            "top": max(b["high"] for b in bars[k - gap:k])})
                break
    return out


def second_entry(bars: list[dict], x: dict, cfg: dict) -> list[dict]:
    n, want = int(cfg["swing_bars"]), int(cfg["entry_number"])
    out = []
    for h in range(n, len(bars)):
        top = bars[h]["high"]
        if top <= max(b["high"] for b in bars[h - n:h]):
            continue
        count, down, red, longest = 0, False, 0, 0
        for t in range(h + 1, min(len(bars), h + 1 + int(cfg["max_pullback_bars"]))):
            b, prev = bars[t], bars[t - 1]
            if b["high"] > top or not _uptrend(bars, x, t):
                break
            red = red + 1 if b["close"] < b["open"] else 0
            longest = max(longest, red)
            if b["high"] <= prev["high"] and b["low"] < prev["low"]:
                down = True
            elif down and b["high"] > prev["high"]:
                count, down = count + 1, False
                if count < want:
                    continue
                s = _sig(bars, t, h + 1, _strength(bars, t), f"entry {want} of the pullback from {bars[h]['ts'][:10]}")
                a = x["atr"][t]
                if a and s["low"] <= x["ema20"][t] + cfg["touch_atr"] * a and b["close"] > b["open"] \
                        and _strong_close(b, cfg) and longest <= (cfg.get("max_red_run") or 99):
                    out.append({**s, "top": top})
                break
    return out


def _retest_candle(c: dict, cfg: dict) -> bool:
    if not cfg.get("test_candle"):
        return c["close"] > c["open"]
    size = c["high"] - c["low"]
    return size > 0 and abs(c["close"] - c["open"]) <= size / 3 and min(c["open"], c["close"]) - c["low"] >= size / 2


def panic_retest(bars: list[dict], x: dict, cfg: dict) -> list[dict]:
    out = []
    for k in range(50, len(bars)):
        b, a, v = bars[k], x["atr"][k - 1], x["vol"][k]
        size = b["high"] - b["low"]
        if v is not None and cfg.get("climax_days"):
            v = max(w or 0 for w in x["vol"][k - int(cfg["climax_days"]) + 1:k + 1])
        if not a or v is None or v < cfg["panic_volume"] or size <= 0:
            continue
        past = bars[k - 20:k]
        if b["low"] > min(p["low"] for p in past) or max(p["high"] for p in past) - b["low"] < cfg["fall_atr"] * a:
            continue
        if min(b["open"], b["close"]) - b["low"] < cfg["min_wick"] * size or b["close"] < b["low"] + size / 2:
            continue
        for t in range(k + 2, min(len(bars), k + 1 + int(cfg["retest_bars"]))):
            c = bars[t]
            if min(bars[t]["close"], bars[t - 1]["close"]) < b["low"]:
                break
            if c["low"] <= b["low"] + cfg["retest_atr"] * a and _retest_candle(c, cfg) \
                    and x["vol"][t] is not None and x["vol"][t] <= cfg["max_retest_volume"]:
                out.append(_sig(bars, t, k, v, f"retest of the {b['ts'][:10]} low ({v:.1f}x volume) on {x['vol'][t]:.1f}x"))
                break
    return out


def breakout_dip(bars: list[dict], x: dict, cfg: dict) -> list[dict]:
    n, out = int(cfg["range_bars"]), []
    for k in range(max(n, 50), len(bars)):
        b, a, v = bars[k], x["atr"][k - 1], x["vol"][k]
        if not a or v is None or v < cfg["breakout_volume"]:
            continue
        top = max(p["high"] for p in bars[k - n:k])
        if b["close"] <= top + (cfg.get("clear_atr") or 0) * a or top - min(p["low"] for p in bars[k - n:k]) > cfg["max_range_atr"] * a:
            continue
        if b["close"] - b["open"] < cfg["min_body"] * (b["high"] - b["low"]):
            continue
        dipped = False
        for t in range(k + 1, min(len(bars), k + 1 + int(cfg["dip_bars"]))):
            if bars[t]["low"] < top - cfg["hold_atr"] * a:
                break
            if dipped and bars[t]["close"] > bars[t - 1]["high"]:
                quiet = [w or 0 for w in x["vol"][k + 1:t]]
                if cfg.get("max_dip_volume") and sum(quiet) / len(quiet) > cfg["max_dip_volume"]:
                    break
                out.append(_sig(bars, t, k + 1, _strength(bars, t),
                                f"dip after the {b['ts'][:10]} breakout above {top:.2f} on {v:.1f}x volume"))
                break
            dipped = dipped or bars[t]["low"] < bars[t - 1]["low"]
    return out


FIND = {"first_touch": first_touch, "second_entry": second_entry, "panic_retest": panic_retest, "breakout_dip": breakout_dip}


def find(key: str, bars: list[dict], x: dict, cfg: dict) -> list[dict]:
    """Every signal, oldest first, at most one a day."""
    seen: dict[int, dict] = {}
    for s in FIND[key](bars, x, cfg):
        seen.setdefault(s["t"], s)
    return [seen[t] for t in sorted(seen)]


def ordinary(key: str, symbol: str, bars: list[dict], x: dict) -> list[dict]:
    """The control: ordinary days of the same stock in the same situation (an uptrend; for the panic setup a
    4 ATR fall), without the pattern. Answers whether the pattern adds anything to just buying then. The backtest
    gives them the stop distances of the pattern's own trades."""
    out, last = [], -CONTROL_EVERY + zlib.crc32(symbol.encode()) % CONTROL_EVERY
    for t in range(60, len(bars)):
        a = x["atr"][t]
        if t - last < CONTROL_EVERY or not a:
            continue
        ok = max(b["high"] for b in bars[t - 20:t]) - bars[t]["close"] >= 4 * a if key == "panic_retest" else _uptrend(bars, x, t)
        if ok:
            last = t
            out.append({"t": t, "low": bars[t]["close"] - 2 * a, "first": t, "rank": 0.0, "why": "ordinary day"})
    return out


def plan(sig: dict, bars: list[dict], atr: float, cfg: dict) -> dict:
    """Everything a trade needs to be followed later. Stored with the trade, so a later rule change never
    touches it."""
    from backend.research.config import cost_bps
    acc = cfg["account"]
    return {"signal_date": bars[sig["t"]]["ts"][:10], "signal_close": bars[sig["t"]]["close"], "low": sig["low"],
            "pattern_from": bars[sig["first"]]["ts"][:10],
            "atr": atr, "why": sig["why"], "rank": sig["rank"], "cost_bps": cost_bps("cash"),
            "gap_days": acc["max_entry_gap_days"], "one_r": acc["capital"] * acc["risk_pct"] / 100,
            "max_value": acc["capital"] * acc["max_position_pct"] / 100,
            **({"buy_above": bars[sig["t"]]["high"]} if cfg.get("buy_stop") else {}),
            **({"top": sig["top"], "target_top_min_r": cfg["target_top_min_r"]} if cfg.get("target_top_min_r") and sig.get("top") else {}),
            **{k: cfg[k] for k in ("stop_buffer_atr", "min_stop_atr", "max_stop_pct", "target_r", "max_hold_days", "exit")}}


def follow(p: dict, bars: list[dict], splits: list[int]) -> dict:
    """The trade behind plan ``p`` on ``bars`` (the stock's whole series): waiting / not_entered / open / closed /
    void. R and rupees are after costs."""
    from backend.journal.simulate import simulate
    i = next((n for n in range(len(bars) - 1, -1, -1) if bars[n]["ts"][:10] <= p["signal_date"]), None)
    if i is None or bars[i]["ts"][:10] != p["signal_date"]:
        return {"status": "void", "exit_reason": "price history changed"}
    hold = int(p["max_hold_days"])
    path = bars[i + 1:i + 1 + hold]
    if not path:
        return {"status": "waiting"}
    start = next((n for n in range(i, -1, -1) if bars[n]["ts"][:10] <= p["pattern_from"]), 0)
    if any(start < s <= i + len(path) for s in splits):
        return {"status": "void", "exit_reason": "split or bonus"}
    day = path[0]["ts"][:10]
    if (date.fromisoformat(day) - date.fromisoformat(p["signal_date"])).days > p["gap_days"]:
        return {"status": "not_entered", "exit_reason": "hole in the prices"}
    entry = path[0]["open"]
    if p.get("buy_above"):
        if path[0]["high"] <= p["buy_above"]:
            return {"status": "not_entered", "exit_reason": "never traded above the signal day's high"}
        entry = max(entry, p["buy_above"])
    stop = p["low"] - p["stop_buffer_atr"] * p["atr"]
    if entry <= stop:
        return {"status": "not_entered", "exit_reason": "opened below the stop"}
    stop = min(stop, entry - p["min_stop_atr"] * p["atr"])
    if p.get("stop_atr"):              # the control: the distance of one of the pattern's own trades
        stop = entry - p["stop_atr"] * p["atr"]
    risk = entry - stop
    if stop <= 0 or 100 * risk / entry > p["max_stop_pct"]:
        return {"status": "not_entered", "exit_reason": "stop too far away"}
    qty = int(min(p["one_r"] / risk, p["max_value"] / entry))
    if qty < 1:
        return {"status": "not_entered", "exit_reason": "one share is over the size limit"}
    target = entry + p["target_r"] * risk
    if p.get("top"):
        target = p["top"]
        if target < entry + p["target_top_min_r"] * risk:
            return {"status": "not_entered", "exit_reason": "the old high is too close"}
    out = simulate(direction="long", entry=entry, stop=stop, target=target, atr=p["atr"], bars=path,
                   fill_until=f"{day}T23:59:59", exit_rule=p["exit"], entry_type="stop" if p.get("buy_above") else "limit",
                   time_stop_date=path[-1]["ts"][:10] if len(path) == hold else "9999-12-31")
    cost = 2 * p["cost_bps"] / 1e4 * entry / risk
    closed = out["status"] == "closed"
    gross = out["pnl_r"] if closed else (path[-1]["close"] - entry) / risk
    r = round(gross - cost, 4)
    return {"status": "closed" if closed else "open", "entry_date": day, "entry_price": round(entry, 2), "stop": round(stop, 2),
            "target": round(target, 2), "qty": qty, "exit_date": str(out["exit_ts"])[:10] if closed else None,
            "exit_price": out.get("exit_price") if closed else None, "exit_reason": out.get("exit_reason") if closed else None,
            "pnl_r": r, "pnl_rupees": round(r * risk * qty, 0),
            "extra": {"cost_r": round(cost, 3), "mfe_r": out.get("mfe_r"), "mae_r": out.get("mae_r"),
                      **({} if closed else {"last_price": path[-1]["close"], "last_day": path[-1]["ts"][:10],
                                            "stop_now": out.get("trail_stop")})}}


def pick(candidates: list[dict], held: list[dict], day: str, account: dict) -> list[dict]:
    """The evening's signals that fit the account. ``held``: {symbol, until} of earlier picks (until = exit day,
    None while open). Used the same way by the backtest and the paper journal."""
    busy = {h["symbol"] for h in held if h["until"] is None or h["until"] > day}
    room = min(int(account["max_new_per_day"]), int(account["max_open"]) - len(busy))
    out = []
    for c in sorted(candidates, key=lambda c: (-c["rank"], c["symbol"])):
        if len(out) >= room:
            break
        if c["symbol"] not in busy:
            busy.add(c["symbol"])
            out.append(c)
    return out
