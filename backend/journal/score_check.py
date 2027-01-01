"""Do alerted trades scoring 80 or more beat the rest? (asked 1 Jan 2027; read-only, changes no rule)

In the journal up to 31 December 2026, eight approved trades at 80+ made money and ten below it lost. That was seen after
the fact, so only trades signalled from ``from`` on count here. Judged once, on the first closed trades that reach
``trades`` in all and ``min_side`` on each side; later ones don't change the verdict. The sheet "Score 80+ check" of the
journal Excel shows it. Settings: ``score_check`` in config/research.yaml, fixed before the first trade.
"""

from __future__ import annotations

from typing import Iterable


def settings() -> dict:
    from backend.research.config import load
    return dict(load()["score_check"])


def counted(rows: Iterable[dict], x: dict) -> list[dict]:
    """Alerted, closed trades in the order they closed; one order counts once, books closed on retirement don't."""
    from backend.journal.dedupe import dedupe_same_trade
    return sorted((r for r in dedupe_same_trade(rows)
                   if r.get("told") and r.get("track_status") == "closed" and "retired" not in str(r.get("exit_reason"))
                   and r.get("net_r") is not None and r.get("score") is not None
                   and str(r.get("signal_date") or r.get("signal_ts") or "")[:10] >= x["from"]),
                  key=lambda r: (str(r.get("exit_ts") or ""), r.get("id") or 0))


def _side(rows: list[dict]) -> dict:
    rs = [r["net_r"] for r in rows]
    n = len(rs)
    return {"trades": n, "win_pct": round(100 * sum(1 for v in rs if v > 0) / n, 1) if n else None,
            "avg_r": round(sum(rs) / n, 3) if n else None, "total_r": round(sum(rs), 2) if n else None}


def check(rows: Iterable[dict], x: dict | None = None) -> dict:
    """``{status: waiting | passed | failed, reason, judged, high, low}`` (R after charges)."""
    x = x or settings()
    trades, high = counted(rows, x), lambda r: r["score"] >= x["high"]
    judged = None
    for n in range(x["trades"], len(trades) + 1):
        above = sum(1 for r in trades[:n] if high(r))
        if min(above, n - above) >= x["min_side"]:
            judged = trades[:n]
            break
    used = trades if judged is None else judged
    up, down = _side([r for r in used if high(r)]), _side([r for r in used if not high(r)])
    out = {"judged": judged is not None, "high": up, "low": down, "counted": len(used), "later": len(trades) - len(used)}
    if judged is None:
        return {**out, "status": "waiting",
                "reason": f"{len(trades)} of {x['trades']} trades closed, {up['trades']} at {x['high']} or more and {down['trades']} below "
                          f"(at least {x['min_side']} each needed). Don't read the averages yet."}
    better, profit = up["avg_r"] > down["avg_r"], up["avg_r"] > 0
    if better and profit:
        why = f"trades at {x['high']} or more did better and made money after charges. {len(used)} trades can't prove it."
    else:
        why = " and ".join([*([] if better else [f"trades at {x['high']} or more did no better than the rest"]),
                            *([] if profit else [f"trades at {x['high']} or more made no money after charges"])]) + "."
    return {**out, "status": "passed" if better and profit else "failed", "reason": why}


def sheet(rows: Iterable[dict], x: dict | None = None) -> list[list]:
    """The check as rows for the journal Excel."""
    x = x or settings()
    got = check(rows, x)
    return [["Score", "Trades", "Win %", "Avg R after charges", "Total R after charges"],
            *[[name, s["trades"], s["win_pct"], s["avg_r"], s["total_r"]]
              for name, s in ((f"{x['high']} or more", got["high"]), (f"Below {x['high']}", got["low"]))],
            ["Result", got["status"]], ["Why", got["reason"]],
            ["What counts", f"Trades you were alerted on, signalled from {x['from']} on and closed. Judged once, on the first "
                            f"{x['trades']} or more with at least {x['min_side']} on each side; {got['later']} later ones not counted."]]
