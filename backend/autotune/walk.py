"""Walk-forward (17 Dec 2026): would re-tuning have beaten the live rules over time? Pure, on trade rows.

Round by round: the best version is chosen on trades that had already CLOSED before the test period starts,
then only its trades entered in that period count. The test periods together are the result, next to the
live rules over the same periods. The live rules are kept in a round when nothing beats them. AI suggestions
stay out: the AI has already seen results from the earlier years. Shown for information, not one of the checks.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from datetime import date, timedelta

from backend.autotune.checks import stats


def _months(d: date, n: int) -> date:
    """First day of the month ``n`` months after ``d``'s month."""
    m = d.year * 12 + d.month - 1 + n
    return date(m // 12, m % 12 + 1, 1)


def periods(first: date, end: date, train_months: int, test_months: int) -> list[tuple[date, date]]:
    """Test periods (from, to), both inclusive. The last one counts once three quarters of it have passed."""
    out, a = [], _months(first, train_months)
    while a <= end:
        b = _months(a, test_months) - timedelta(days=1)
        if (min(b, end) - a).days + 1 < 0.75 * ((b - a).days + 1):
            break
        out.append((a, min(b, end)))
        a = b + timedelta(days=1)
    return out


def _plan(first: date, spans: list, enough: list, live: list[dict], months: dict, need: int) -> dict:
    """The timeline for the page: every finished test period, then the next ones until there are enough."""
    folds = [{"from": a.isoformat(), "to": b.isoformat(), "status": "counted" if (a, b) in enough else "few",
              "trades": sum(a.isoformat() <= r["date"] <= b.isoformat() for r in live)} for a, b in spans]
    for i in range(len(spans), len(spans) + max(0, need - len(enough))):
        a = _months(first, months["train_months"] + i * months["test_months"])
        folds.append({"from": a.isoformat(), "to": (_months(a, months["test_months"]) - timedelta(days=1)).isoformat(),
                      "status": "coming", "trades": sum(r["date"] >= a.isoformat() for r in live) if i == len(spans) else 0})
    return {"began": first.isoformat(), "folds": folds}


def _illusion(rounds: list[dict]) -> dict | None:
    """What the choice looked like on the trades it was made on, next to what came after. Every round weighs by its
    later trades on both sides. The live rules are the yardstick: if they dropped as much, the market changed,
    not the tuning. promised / delivered = the advantage over the live rules before and after."""
    use = [r for r in rounds if r["tuned"]["trades"] and r["live_past"]["trades"]]
    n = sum(r["tuned"]["trades"] for r in use)
    if not n:
        return None
    mean = {k: sum(r[k]["avg_r"] * r["tuned"]["trades"] for r in use) / n for k in ("past", "live_past", "tuned", "live")}
    out = {"before": mean["past"], "after": mean["tuned"], "live_before": mean["live_past"], "live_after": mean["live"],
           "promised": mean["past"] - mean["live_past"], "delivered": mean["tuned"] - mean["live"]}
    return {k: round(v, 3) for k, v in out.items()}


def _beyond_luck(tuned: list[dict], live: list[dict], z: float = 1.64) -> bool:
    """Is the monthly gap in R between the two larger than its own noise? Without a real advantage this says
    yes about 1 time in 20 or less."""
    gap: dict[str, float] = defaultdict(float)
    for trades, sign in ((tuned, 1), (live, -1)):
        for r in trades:
            gap[r["date"][:7]] += sign * r["pnl_r"]
    d = list(gap.values())
    if len(d) < 6:
        return False
    mean = sum(d) / len(d)
    sd = math.sqrt(sum((x - mean) ** 2 for x in d) / (len(d) - 1))
    return mean > 0 and mean > z * sd / math.sqrt(len(d))


def walk(rows: dict[str, list[dict]], labels: dict[str, str], start: date, end: date, months: dict, limits: dict) -> dict:
    """``rows``: version key → trades ("" = the live rules), the fixed versions only. First trades only, as in
    the checks."""
    first = {k: [r for r in v if r["first"]] for k, v in rows.items()}
    live = first[""]
    need, least = limits["min_periods"], limits["min_trades"]
    out = {"enough": False, "needed": need, "min_trades": least, "rounds": []}
    began = max(start.isoformat(), min((r["date"] for r in live), default=end.isoformat()))
    spans = periods(date.fromisoformat(began), end, months["train_months"], months["test_months"])

    def entered(trades, a, b):
        return [r for r in trades if a.isoformat() <= r["date"] <= b.isoformat()]
    good = [s for s in spans if len(entered(live, *s)) >= least]
    out.update(_plan(date.fromisoformat(began), spans, good, live, months, need))
    if len(good) < need:
        few = len(spans) - len(good)
        return {**out, "text": f"Not enough history yet: {len(good)} of {need} test periods"
                               + (f" ({few} more had under {least} trades)" if few else "") + "."}
    tuned_all, live_all = [], []
    for a, b in good:
        past = {k: stats([r for r in v if r["exit_date"] < a.isoformat()]) for k, v in first.items()}
        ok = [k for k, s in past.items() if k and s["trades"] >= limits["min_train_trades"]]
        pick = max(ok, key=lambda k: past[k]["avg_r"], default="")
        if not past[""]["trades"] or (pick and past[pick]["avg_r"] <= past[""]["avg_r"]):
            pick = ""
        tuned, base = entered(first[pick], a, b), entered(live, a, b)
        tuned_all += tuned
        live_all += base
        out["rounds"].append({"from": a.isoformat(), "to": b.isoformat(), "pick": pick, "label": labels[pick],
                              "past_trades": past[pick]["trades"], "past": past[pick], "live_past": past[""],
                              "tuned": stats(tuned), "live": stats(base)})
    t, v = stats(tuned_all), stats(live_all)
    n = len(good)
    better = sum((r["tuned"].get("avg_r") or 0) > r["live"]["avg_r"] for r in out["rounds"])
    usual, times = Counter(r["pick"] for r in out["rounds"]).most_common(1)[0]
    ahead = (t.get("avg_r") or 0) > v["avg_r"] and (t.get("total_r") or 0) > v["total_r"] and better * 3 >= n * 2
    won = ahead and _beyond_luck(tuned_all, live_all)
    text = ("Re-tuning beat the live rules by more than normal luck" if won else
            "Re-tuning did better, but the gap is small enough to be luck" if ahead else
            "Re-tuning did not beat the live rules") + f": better in {better} of {n} test periods. "
    text += ("No version won more than one round, which suggests luck." if times == 1 else
             "The live rules stayed the choice in every round." if usual == "" and times == n else
             f"Most frequent choice: {labels[usual]} ({times} of {n} rounds).")
    if won and (t.get("avg_r") or 0) <= 0:
        text += " It still lost money after costs."
    return {**out, "enough": True, "won": won, "better": better, "tuned": t, "live": v, "text": text,
            "illusion": _illusion(out["rounds"]), "same_choice": {"label": labels[usual], "rounds": times}}
