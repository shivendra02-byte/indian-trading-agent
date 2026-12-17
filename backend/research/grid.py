"""Grid + martingale test (asked 17 Dec 2026). BACKTEST ONLY, settings ``grid_test`` in config/research.yaml.

A basket opens with one lot at a day's open. Each time the price moves one step (``step_atr`` daily ATR at the
start) against it, the next lots of the version are added. The whole basket closes one step in profit, measured
from its average price, or ``stop_steps`` steps from the first price (versions with ``stop: false`` never stop).
The next basket opens at the next day's open. "One lot, no grid" is the control: the same trade without adding.

Daily bars don't show the order of prices inside a day, so the bad side counts first: on a day that added lots, the
profit target only counts when the close is beyond it. A day that opens beyond a level fills at the open.

Every version runs twice. Once with unlimited money, for the trades and for ``money_needed`` (the capital that would
have covered margin and open loss on the worst day). Once as an account with the paper capital: lots it has no
margin for are not added, and when the account falls below the margin of its position the basket is closed there.
"""

from __future__ import annotations

from backend.research import config as rcfg
from backend.signals.indicators import atr, sma

SIDES = {"long": "Buy side", "short": "Sell side", "trend": "With the trend"}


def simulate(bars: list[dict], side: str, lots: list[int], p: dict, *, stop: bool, pv: float, margin: float,
             bps: float, roll_bps: float, capital: float | None = None) -> dict:
    """One version on one market and one unbroken stretch of daily bars. ``capital`` None = unlimited money."""
    atrs, avg = atr(bars, p["atr_period"]), sma([b["close"] for b in bars], p["trend_sma"])
    baskets, pos, done = [], None, 0.0          # done = closed profit so far
    needed, called, blown = 0.0, None, None

    def add(n: int, price: float) -> None:
        pos["cost"] += price * n * pv * bps / 1e4
        pos["avg"] = (pos["avg"] * pos["lots"] + price * n) / (pos["lots"] + n)
        pos["lots"] += n

    def value(price: float) -> float:
        return pos["s"] * (price - pos["avg"]) * pos["lots"] * pv - pos["cost"]

    def close(price: float, day: str, why: str) -> None:
        nonlocal pos, done
        pnl = value(price) - price * pos["lots"] * pv * bps / 1e4
        done += pnl
        baskets.append({"entry": pos["day"], "exit": day, "why": why, "lots": pos["lots"], "pnl": pnl})
        pos = None

    for i in range(p["trend_sma"], len(bars)):
        b, day, opened = bars[i], bars[i]["ts"][:10], bars[i]["open"]
        if pos is None:
            if not atrs[i - 1]:
                continue
            if capital is not None and capital + done < margin * opened * pv * lots[0]:
                blown = day                      # not enough left for one lot
                break
            s = (1 if bars[i - 1]["close"] > avg[i - 1] else -1) if side == "trend" else 1 if side == "long" else -1
            pos = {"s": s, "day": day, "first": opened, "step": p["step_atr"] * atrs[i - 1], "next": 1, "avg": opened,
                   "lots": 0, "cost": 0.0}
            add(lots[0], opened)
        elif day[:7] != bars[i - 1]["ts"][:7]:
            pos["cost"] += opened * pos["lots"] * pv * roll_bps / 1e4
        s, step = pos["s"], pos["step"]
        bad, good = (b["low"], b["high"]) if s > 0 else (b["high"], b["low"])
        if s * (opened - (pos["avg"] + s * step)) >= 0:
            close(opened, day, "target")
            continue
        added = False
        stop_at = pos["first"] - s * p["stop_steps"] * step
        gone = stop and s * (opened - stop_at) <= 0          # opened beyond the stop: no adding first
        while not gone and pos["next"] < len(lots):
            level = pos["first"] - s * pos["next"] * step
            if s * (bad - level) > 0:
                break
            price, n = (opened if s * (opened - level) < 0 else level), lots[pos["next"]]
            if capital is not None and capital + done + value(price) < margin * price * pv * (pos["lots"] + n):
                break
            add(n, price)
            pos["next"] += 1
            added = True
        stopped = stop and s * (bad - stop_at) <= 0
        low_point = (opened if gone else stop_at) if stopped else bad
        held = margin * low_point * pv * pos["lots"]
        if capital is None:
            needed = max(needed, held - done - value(low_point))
        elif capital + done + value(low_point) < held:       # margin call before the stop was reached
            unit = pos["lots"] * pv
            price = (s * pos["avg"] * unit - (capital + done - pos["cost"])) / ((s - margin) * unit)
            price = max(low_point, min(opened, price)) if s > 0 else min(low_point, max(opened, price))
            called = called or day
            close(price, day, "margin call")
            continue
        if stopped:
            close(low_point, day, "stop")
        else:
            target = pos["avg"] + s * step
            if s * ((b["close"] if added else good) - target) >= 0:
                close(target, day, "target")
    if pos is not None:
        close(bars[-1]["close"], bars[-1]["ts"][:10], "end of the data")
    return {"baskets": baskets, "needed": needed, "called": called, "blown": blown, "pnl": done}


def _stats(rows: list[dict]) -> dict:
    won, lost = [r["pnl"] for r in rows if r["pnl"] > 0], [r["pnl"] for r in rows if r["pnl"] <= 0]
    return {"baskets": len(rows), "pnl": round(sum(won) + sum(lost)),
            "win_rate": round(100 * len(won) / len(rows), 1) if rows else None,
            "avg_win": round(sum(won) / len(won)) if won else None, "avg_loss": round(sum(lost) / len(lost)) if lost else None,
            "worst": round(min((r["pnl"] for r in rows), default=0)),
            "profit_factor": round(sum(won) / -sum(lost), 2) if sum(lost) else None}


def market(symbol: str, bars: list[dict], pv: float, p: dict, capital: float) -> list[dict]:
    """Every version and side on one market."""
    from backend.research.data import kind_of, segments
    kind = kind_of(symbol)
    margin = p["margin_pct"]["energy" if symbol in p["energy"] else "mcx" if kind == "mcx" else "index"] / 100
    parts = [x for x in segments(bars, p["max_gap_days"]) if len(x) > p["trend_sma"] + 20]
    if not parts:
        return []
    out = []
    for side in SIDES:
        for key, v in p["versions"].items():
            common = {"stop": v.get("stop", True), "pv": pv, "margin": margin, "bps": rcfg.cost_bps(kind),
                      "roll_bps": rcfg.cost_bps("roll")}
            rows, needed, before = [], 0.0, 0.0
            money, called, blown = capital, None, None
            for bars_ in parts:
                free = simulate(bars_, side, v["lots"], p, **common)
                rows += free["baskets"]
                needed, before = max(needed, free["needed"] - before), before + free["pnl"]
                if not blown:
                    own = simulate(bars_, side, v["lots"], p, capital=money, **common)
                    money, called, blown = money + own["pnl"], called or own["called"], own["blown"]
            out.append({"symbol": symbol, "side": side, "version": key, "from": parts[0][p["trend_sma"]]["ts"][:10],
                        "to": bars[-1]["ts"][:10], "rows": rows, **_stats(rows), "money_needed": round(needed),
                        "account_end": round(money), "margin_call": called, "blown": blown})
    return out


def judge(cell: dict, single: dict, bar: dict) -> list[str]:
    """What a version misses of the pass bar (fixed before the first run)."""
    b, a = cell["before"], cell["after"]
    checks = [(b["pnl"] > 0 and a["pnl"] > 0, "does not make money in both periods"),
              ((a["profit_factor"] or 0) >= bar["min_profit_factor"], f"profit factor after the split under {bar['min_profit_factor']:g}"),
              (100 * cell["markets_up"] >= bar["min_markets_pct"] * cell["markets"], "makes money in too few markets"),
              ((a["profit_factor"] or 0) > (single["after"]["profit_factor"] or 0), "no better than one lot without a grid"),
              (not cell["margin_calls"], f"margin call in {cell['margin_calls']} of {cell['markets']} accounts")]
    return [text for ok, text in checks if not ok]


def run(load=None) -> dict:
    """``load(symbol)`` → (daily bars, ₹ per point); the stored research history by default."""
    from backend.research.data import daily_bars, point_value
    p, capital = rcfg.load()["grid_test"], rcfg.capital()
    split = str(p["split"])
    load = load or (lambda s: (daily_bars(s), point_value(s)[0]))
    cells, skipped = [], []
    for s in p["symbols"]:
        bars, pv = load(s)
        got = market(s, bars, pv, p, capital) if bars and pv else []
        if got:
            cells += got
        else:
            skipped.append(s)
    table = []
    for side in SIDES:
        for key, v in p["versions"].items():
            mine = [c for c in cells if c["side"] == side and c["version"] == key]
            if not mine:
                continue
            rows = [r for c in mine for r in c["rows"]]
            table.append({"side": side, "version": key, "label": v["label"], **_stats(rows),
                          "before": _stats([r for r in rows if r["entry"] < split]),
                          "after": _stats([r for r in rows if r["entry"] >= split]),
                          "markets": len(mine), "markets_up": sum(c["pnl"] > 0 for c in mine),
                          "margin_calls": sum(bool(c["margin_call"] or c["blown"]) for c in mine)})
    for t in table:
        if t["version"] != "single":
            t["misses"] = judge(t, next(x for x in table if x["side"] == t["side"] and x["version"] == "single"), p["pass"])
    for c in cells:
        del c["rows"]
    return {"split": split, "capital": capital, "sides": SIDES, "table": table, "markets": cells, "skipped": skipped,
            "from": min((c["from"] for c in cells), default=None), "to": max((c["to"] for c in cells), default=None)}
