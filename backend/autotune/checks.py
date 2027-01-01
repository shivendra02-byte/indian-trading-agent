"""Results and the pass / fail checks (pure functions on trade rows)."""

from __future__ import annotations

import math
from collections import defaultdict


def stats(rows: list[dict]) -> dict:
    rs = [r["pnl_r"] for r in sorted(rows, key=lambda r: r["exit_date"])]
    if not rs:
        return {"trades": 0}
    wins, losses = [r for r in rs if r > 0], -sum(r for r in rs if r < 0)
    equity = peak = dd = 0.0
    for r in rs:
        equity += r
        peak = max(peak, equity)
        dd = max(dd, peak - equity)
    return {"trades": len(rs), "win_rate": round(100 * len(wins) / len(rs), 1), "avg_r": round(sum(rs) / len(rs), 3),
            "total_r": round(sum(rs), 2), "profit_factor": round(sum(wins) / losses, 2) if losses else None,
            "max_drawdown_r": round(dd, 2)}


def se_r(rows: list[dict]) -> float | None:
    """Standard error of the average R, a month of trades = one bet (1 Jan 2027, for the Setup Grades page)."""
    from backend.setup_grades import margin
    se = margin([(r["date"], r["pnl_r"]) for r in rows])
    return round(se, 4) if se is not None else None


def result(rows: list[dict], split: str) -> dict:
    """Headline numbers count every trade; ``train`` / ``test`` count first trades only, so add-ons on one
    big move can't carry a version through the checks."""
    first = [r for r in rows if r["first"]]
    test = [r for r in first if r["date"] >= split]
    by = defaultdict(list)
    for r in test:
        by[r["symbol"]].append(r["pnl_r"])
    years = defaultdict(list)
    for r in test:
        years[r["date"][:4]].append(r["pnl_r"])
    out = {"all": stats(rows), "first": {"trades": len(first), "se_r": se_r(first)}, "train": stats([r for r in first if r["date"] < split]), "test": stats(test)}
    if len(by) > 1:
        best = max(by, key=lambda s: sum(by[s]))
        out["test_without_best_symbol"] = {"left_out": best, **stats([r for r in test if r["symbol"] != best])}
    if len(years) > 1:
        best = max(years, key=lambda y: sum(years[y]))
        out["test_without_best_year"] = {"left_out": best, **stats([r for r in test if r["date"][:4] != best])}
    return out


def groups(rows: list[dict], split: str) -> dict[str, list[dict]]:
    """Where the live rules won and lost: first trades by setup, side, market, regime, exit and year, before
    and after the split. A field with one value, or more than 12 (about 200 stocks), says nothing and is left out."""
    first = [r for r in rows if r["first"]]
    out = {}
    for field, name in (("setup", "Setup"), (("setup", "direction"), "Setup and side"), ("direction", "Side"),
                        ("symbol", "Market"), ("regime", "Market regime"), ("exit", "How it ended"), ("year", "Year")):
        by = defaultdict(list)
        for r in first:
            parts = [r["date"][:4] if f == "year" else r.get(f) for f in ([field] if isinstance(field, str) else field)]
            if all(parts):
                by[" ".join(str(p).replace("_", " ") for p in parts)].append(r)
        if 1 < len(by) <= 12:
            out[name] = [{"name": k, "train": stats([r for r in v if r["date"] < split]),
                          "test": stats([r for r in v if r["date"] >= split]), "se_r": se_r(v)} for k, v in sorted(by.items())]
    if len(out.get("Setup", ())) == 0 or len(out.get("Side", ())) == 0:
        out.pop("Setup and side", None)          # the same table twice
    return out


def luck_r(rows: list[dict], split: str, tried: int) -> float | None:
    """The average R the best of ``tried`` versions could show after the split by luck alone if none had
    an edge: spread of one trade ÷ √trades × √(2 ln tried). A guide shown next to the result, not a check."""
    rs = [r["pnl_r"] for r in rows if r["first"] and r["date"] >= split]
    if len(rs) < 10 or tried < 2:
        return None
    mean = sum(rs) / len(rs)
    sd = math.sqrt(sum((r - mean) ** 2 for r in rs) / (len(rs) - 1))
    return round(sd / math.sqrt(len(rs)) * math.sqrt(2 * math.log(tried)), 3)


def _avg(res: dict | None, part: str):
    return ((res or {}).get(part) or {}).get("avg_r")


def pick(versions: list[dict], base: dict, min_train: int) -> dict | None:
    """The best version on the trades BEFORE the split. The later trades play no part in the choice."""
    ok = [v for v in versions if v.get("result") and (v["result"]["train"].get("trades") or 0) >= min_train]
    best = max(ok, key=lambda v: v["result"]["train"]["avg_r"], default=None)
    if best is None or _avg(base, "train") is None or best["result"]["train"]["avg_r"] <= _avg(base, "train"):
        return None
    return best


def judge(v: dict, versions: list[dict], base: dict, limits: dict) -> list[dict]:
    """[{check, ok, detail}] for the picked version."""
    res, test = v["result"], v["result"]["test"]
    n, avg = test.get("trades") or 0, test.get("avg_r")
    b_train, b_test = _avg(base, "train"), _avg(base, "test")
    fmt = lambda x: "no trades" if x is None else f"{x:+.3f}R"   # noqa: E731
    out = [
        {"check": f"At least {limits['min_test_trades']} later trades", "ok": n >= limits["min_test_trades"], "detail": f"{n}"},
        {"check": "Makes money on later trades, after costs", "ok": avg is not None and avg > limits["min_test_avg_r"],
         "detail": fmt(avg)},
        {"check": "Better than the live rules before the split", "ok": _avg(res, "train") > b_train,
         "detail": f"{fmt(_avg(res, 'train'))} against {fmt(b_train)}"},
        {"check": "Better than the live rules on later trades", "ok": avg is not None and avg > (b_test if b_test is not None else 0),
         "detail": f"{fmt(avg)} against {fmt(b_test)}"},
    ]
    for part, what in (("test_without_best_symbol", "its best instrument"), ("test_without_best_year", "its best year")):
        if part in res:
            x = res[part]
            out.append({"check": f"Still positive without {what}", "ok": (x.get("avg_r") or 0) > 0,
                        "detail": f"without {x['left_out']}: {fmt(x.get('avg_r'))}"})
        elif part == "test_without_best_symbol":
            out.append({"check": f"Still positive without {what}", "ok": False, "detail": "only one instrument traded"})
    if v.get("neighbour"):
        nb = next((x for x in versions if x["key"] == v["neighbour"]), None)
        nb_avg = _avg((nb or {}).get("result"), "test")
        out.append({"check": "The neighbouring setting also beats the live rules", "ok": nb_avg is not None and nb_avg > (b_test or 0),
                    "detail": f"{(nb or {}).get('label', v['neighbour'])}: {fmt(nb_avg)}"})
    return out
