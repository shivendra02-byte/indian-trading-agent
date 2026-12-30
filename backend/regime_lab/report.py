"""The scorecard: turns labelled signals into one report (Markdown and HTML)."""

from __future__ import annotations

import html
from collections import Counter

from backend.regime_lab.collect import GROUPS
from backend.regime_lab.labels import side
from backend.regime_lab.permissions import allowed, alternative, source
from backend.regime_lab.stats import (MATCH_TARGET, MIN_DAYS, MIN_TRADES, MIN_WATCH, checklist, drawdown, grouped, stats)

SMALL = 10                       # groups with fewer trades are counted, not listed
NAMES = {"journal": "Trade journal", "option_spreads": "Option spreads, live book", "option_spreads_shadow": "Option spreads, shadow books",
         "backtest:stock_futures_proxy": "Backtest, stock futures", "backtest:index_futures_proxy": "Backtest, index futures",
         "backtest:sweep_proxy": "Backtest, liquidity sweep"}
ALTERNATIVES = (("hysteresis", "2-day hysteresis, ADX exit 22"), ("min_slope", "Minimum EMA50 slope, 0.1 ATR"))
DETECTORS = (("label_2h", "2H spread label"), ("legacy", "Older NIFTY label"), ("trend", "Main label with High Vol ignored"))


def label(x) -> str:
    return "-" if x is None else str(x).replace("_", " ").title()


def num(x, sign=True) -> str:
    return "-" if x is None else f"{x:+.2f}" if sign else f"{x:.2f}"


def pct(x) -> str:
    return "-" if x is None else f"{100 * x:.1f}%"


def name(src: str) -> str:
    return NAMES.get(src, src)


def done(rows: list[dict]) -> list[dict]:
    """Closed trades with a result, each counted once, as {signal_ts, r, ...}."""
    return [{**r, "r": r["r_net"]} for r in rows if r["r_net"] is not None and not r["duplicate"]]


HEAD = ["Trades", "Days", "Win", "Avg R", "Profit factor", "Drawdown R", "95% range of avg R", "Verdict"]


def cells(s: dict) -> list[str]:
    if not s["n"]:
        return ["0", "0", "-", "-", "-", "-", "-", "no trades"]
    rng = f"{s['range'][0]:+.2f} to {s['range'][1]:+.2f}" if s["range"] else "too few days"
    return [str(s["n"]), str(s["days"]), f"{s['win_pct']:.0f}%", num(s["avg"]), num(s["pf"], False), num(s["drawdown"], False), rng, s["status"]]


class Doc:
    def __init__(self):
        self.parts: list[tuple] = []

    def h(self, level, text):
        self.parts.append(("h", level, text))

    def p(self, text):
        self.parts.append(("p", text))

    def ul(self, items):
        self.parts.append(("ul", list(items)))

    def table(self, head, rows):
        self.parts.append(("t", head, [[str(c) for c in r] for r in rows]))

    def groups(self, first, found: dict, fmt=label):
        shown = [(k, s) for k, s in found.items() if s["n"] >= SMALL]
        if shown:
            self.table([first, *HEAD], [[fmt(k), *cells(s)] for k, s in shown])
        small = [s["n"] for s in found.values() if 0 < s["n"] < SMALL]
        if small:
            self.p(f"{first}: {len(small)} small group{'s' if len(small) > 1 else ''} not listed (under {SMALL} trades each, {sum(small)} in all).")
        if not shown and not small:
            self.p(f"{first}: no closed trades yet.")

    def markdown(self) -> str:
        out = []
        esc = lambda c: c.replace("|", "/")          # noqa: E731
        for x in self.parts:
            if x[0] == "h":
                out.append(f"{'#' * x[1]} {x[2]}")
            elif x[0] == "p":
                out.append(x[1])
            elif x[0] == "ul":
                out.append("\n".join(f"- {i}" for i in x[1]))
            else:
                out.append("\n".join(["| " + " | ".join(map(esc, r)) + " |" for r in (x[1], ["---"] * len(x[1]), *x[2])]))
        return "\n\n".join(out) + "\n"

    def html(self) -> str:
        e, out = html.escape, []
        for x in self.parts:
            if x[0] == "h":
                out.append(f"<h{x[1]}>{e(x[2])}</h{x[1]}>")
            elif x[0] == "p":
                out.append(f"<p>{e(x[1])}</p>")
            elif x[0] == "ul":
                out.append("<ul>" + "".join(f"<li>{e(i)}</li>" for i in x[1]) + "</ul>")
            else:
                out.append("<div class=t><table><tr>" + "".join(f"<th>{e(c)}</th>" for c in x[1]) + "</tr>" + "".join(
                    "<tr>" + "".join(f"<td>{e(c)}</td>" for c in r) + "</tr>" for r in x[2]) + "</table></div>")
        return ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><title>Regime report</title>"
                "<style>body{font:16px/1.5 system-ui,sans-serif;max-width:1000px;margin:24px auto;padding:0 16px;color:#1b2733;background:#fff}"
                "h1,h2{color:#12507b}.t{overflow-x:auto;margin:12px 0}table{border-collapse:collapse;font-size:14px}"
                "th,td{padding:6px 10px;border-bottom:1px solid #d5dde4;text-align:left;white-space:nowrap}th{background:#eef3f7}</style>" + "\n".join(out))


def quality(rows: list[dict]) -> dict[str, dict]:
    """Match rate per source."""
    out = {}
    for src in dict.fromkeys(r["source"] for r in rows):
        mine = [r for r in rows if r["source"] == src]
        for group in GROUPS:
            rs = [r for r in mine if r["group"] == group]
            if not rs:
                continue
            tested = [r for r in rs if r["match"] is not None]
            hit = sum(r["match"] for r in tested)
            rate = hit / len(tested) if tested else None
            out[f"{src}|{group}"] = {"source": src, "group": group, "signals": len(rs), "checked": len(tested), "matched": hit, "rate": rate,
                                     "passed": rate is not None and rate >= MATCH_TARGET, "approximate": sum(not r["exact_rules"] for r in rs),
                                     "no_recorded": sum(r["recorded"] is None for r in rs), "missing": sum(bool(r["missing"]) for r in rs)}
    return out


def _quality_section(d: Doc, rows: list[dict], q: dict) -> None:
    d.h(2, "1. Data quality")
    d.p(f"Each rebuilt label is compared with the regime saved at the time. Under {MATCH_TARGET:.0%}, that data is shown but supports no conclusion.")
    d.table(["Data", "Signals", "Checked", "Matched", "Match rate", "Usable", "Approximate rules", "No saved regime", "Missing bars"],
            [[f"{name(v['source'])} ({v['group']})" if v["source"] == "journal" else name(v["source"]), v["signals"], v["checked"], v["matched"],
              pct(v["rate"]), "yes" if v["passed"] else "NO" if v["checked"] else "not checked", v["approximate"], v["no_recorded"], v["missing"]]
             for v in q.values()])
    d.p("Approximate rules: the rule version was not stored or not found, so the signal date chose the settings.")
    bad = [r for r in rows if r["match"] is False]
    if bad:
        d.h(3, "Mismatches by type")
        kinds = Counter((name(r["source"]), label(r["recorded"]), label(r["rebuilt"])) for r in bad)
        d.table(["Data", "Saved then", "Rebuilt now", "Signals"], [[*k, n] for k, n in kinds.most_common(20)])
        d.p(f"Every mismatch ({len(bad)}) is listed in mismatches.csv.")
    gaps = Counter((name(r["source"]), r["missing"]) for r in rows if r["missing"])
    if gaps:
        d.h(3, "Missing data")
        d.table(["Data", "Missing", "Signals"], [[*k, n] for k, n in gaps.most_common(10)])


def _terciles(values: list[float]) -> tuple[float, float] | None:
    v = sorted(values)
    return (v[len(v) // 3], v[2 * len(v) // 3]) if len(v) >= 30 else None


def _performance_section(d: Doc, rows: list[dict], usable: set) -> None:
    d.h(2, "2. Results by regime, after costs")
    d.p("Every followed signal counts, including ones the system rejected. The label is today's rules applied to the bars known at the signal.")
    d.p("The RangeRatio, EMA gap and EMA50 slope tables count only trades that passed every rule: in a backtest the shortlisted trades of that run, "
        "in the journal the rules in force on the signal day.")
    for src in dict.fromkeys(r["source"] for r in rows):
        mine = done([r for r in rows if r["source"] == src and r["gate"] and r["own"]])
        if not mine:
            continue
        ok = all((src, g) in usable for g in {r["group"] for r in mine})
        d.h(3, name(src) + ("" if ok else " (match rate too low: no conclusions)"))
        d.groups("Regime", grouped(mine, lambda r: r[source(r)]["regime"]))
        d.groups("Setup and regime", grouped(mine, lambda r: f"{r['setup']} {r['direction'] or ''}: {label(r[source(r)]['regime'])}"), str)
        d.groups("Volatility state (instrument)", grouped(mine, lambda r: r["own"]["vol_state"]))
        d.groups("Regime age", grouped(mine, lambda r: r[source(r)]["status"]))
        passed = [r for r in mine if r["passed"]]
        d.groups("Rules", {"Passed every rule": stats(passed), "Rejected, only followed": stats([r for r in mine if not r["passed"]])}, str)
        for key, title in (("range_ratio", "RangeRatio"), ("ema_gap_atr", "EMA gap in ATR"), ("ema50_slope_atr", "EMA50 slope in ATR")):
            have = [r for r in passed if r["own"].get(key) is not None]
            t = _terciles([abs(r["own"][key]) for r in have])
            if t:
                def band(r, t=t, key=key):
                    v = abs(r["own"][key])
                    return f"1. low, under {t[0]:.2f}" if v < t[0] else f"2. middle, {t[0]:.2f} to {t[1]:.2f}" if v < t[1] else f"3. high, from {t[1]:.2f}"
                d.groups(title, grouped(have, band), str)
            else:
                d.p(f"{title}: {len(have)} trades passed every rule, too few to split (30 needed).")


def _disagreement_section(d: Doc, rows: list[dict]) -> None:
    d.h(2, "3. When the detectors disagree")
    d.p("Labels are reduced to up, down, range or none, then compared with the NIFTY or index label that gates NSE trades. Average R is after costs.")
    out = []
    for src in dict.fromkeys(r["source"] for r in rows):
        mine = [r for r in rows if r["source"] == src and r["gate"] and r["group"] != "MCX" and not r["duplicate"]]
        for key, title in DETECTORS:
            pairs = [(r, side(r["gate"]["regime"]), side(r["gate"]["trend"] if key == "trend" else r.get(key))) for r in mine]
            pairs = [p for p in pairs if p[2] is not None]
            if not pairs:
                continue
            same, other = done([r for r, a, b in pairs if a == b]), done([r for r, a, b in pairs if a != b])
            s, o = stats(same), stats(other)
            out.append([name(src), title, len(pairs), pct(sum(a != b for _, a, b in pairs) / len(pairs)),
                        f"{num(s.get('avg'))} ({s['n']})", f"{num(o.get('avg'))} ({o['n']}, {o['days']} days)"])
    if out:
        d.table(["Data", "Detector", "Signals", "Disagrees", "Avg R when agreeing (trades)", "Avg R when disagreeing"], out)
    else:
        d.p("No signals to compare.")


def _alternatives_section(d: Doc, rows: list[dict], usable: set, history: dict, old: list[dict]) -> list[dict]:
    d.h(2, "4. Today's rules against each alternative")
    d.p("Each alternative changes one thing. Only signals that passed every other rule count. "
        "Kept trades are the ones the regime rules would have allowed.")
    verdicts = []
    for src in dict.fromkeys(r["source"] for r in rows):
        mine = [r for r in done([r for r in rows if r["source"] == src and r["eligible"] and r["gate"] and r["own"]])
                if allowed(r, alternative(r, "regime")) is not None]
        if not mine:
            continue
        ok = all((src, g) in usable for g in {r["group"] for r in mine})
        d.h(3, name(src))
        table, checks = [], []
        for group in dict.fromkeys(r["group"] for r in mine):
            part = [r for r in mine if r["group"] == group]
            tag = f"{group}: " if len({r["group"] for r in mine}) > 1 else ""
            base = [r for r in part if allowed(r, alternative(r, "regime"))]
            table.append([tag + "Today's rules", "-", "-", *cells(stats(base))])
            for key, title in ALTERNATIVES:
                if all(alternative(r, key) is None for r in part):
                    continue
                alt = [r for r in part if allowed(r, alternative(r, key))]
                ids = {id(r) for r in base}
                added, kept = sum(id(r) not in ids for r in alt), sum(id(r) in ids for r in alt)
                table.append([tag + title, added, len(base) - kept, *cells(stats(alt))])
                checks.append((tag + title, checklist(alt, base, lambda r: r[source(r)]["trend"])))
            from backend.signals.volatility import size_mult
            sized = [{**r, "r": r["r"] * size_mult({"state": r["own"]["vol_state"]}, {"state": (r["market"] or {}).get("vol_state")})[0]} for r in base]
            if sized:
                table.append([tag + "Volatility states (smaller size)", 0, 0, *cells(stats(sized))])
                checks.append((tag + "Volatility states", checklist(sized, base, lambda r: r[source(r)]["trend"])))
        d.table(["Rules", "Trades added", "Trades dropped", *HEAD], table)
        if any("sweep" in (r["setup"] or "") for r in mine):
            d.p("Sweeps outside Sideways are never saved, so an alternative can only drop sweeps here, not add them.")
        for title, c in checks:
            failed = [k for k, v in c.items() if not v]
            verdict = "no conclusion, match rate too low" if not ok else "not enough trades yet" if "100+ trades" in failed else "passes every check: worth a proposal" if not failed else "fails: " + ", ".join(failed)
            verdicts.append({"data": name(src), "alternative": title, "verdict": verdict})
    if history.get("rules"):
        d.h(3, f"How NIFTY's label behaves ({history['from']} to {history['to']}, {history['days']} days)")
        titles = {"regime": "Today's rules", "hysteresis": ALTERNATIVES[0][1], "min_slope": ALTERNATIVES[1][1], "trend": "High Vol ignored"}
        d.table(["Rules", "Label changes a year", "Same label as today's rules", "Share of days"],
                [[titles[k], v["changes_per_year"], f"{v['same_as_current_pct']}%", ", ".join(f"{label(x)} {n:g}%" for x, n in v["share"].items())]
                 for k, v in history["rules"].items()])
    d.h(3, "Old experiment runs found in the database")
    if old:
        d.table(["Run", "Rule set", "Test", "Dates", "Trades", "Avg R", "Current run", "Its trades", "Its avg R"],
                [[o["id"], o["rule_set"], o["segment"], f"{o['start']} to {o['end']}", o["trades"], num(o["avg_r"]), o["current_id"] or "none",
                  (o["current"] or {}).get("trades", "-"), num((o["current"] or {}).get("avg_r"))] for o in old])
        d.p("Shortlisted trades after costs. Volatility-state runs are weighted by their position size.")
    else:
        d.p("None found.")
    return verdicts


def _mcx_section(d: Doc, rows: list[dict]) -> None:
    d.h(2, "5. MCX by commodity")
    mine = done([r for r in rows if r["group"] == "MCX" and r["own"]])
    d.groups("Commodity", grouped(mine, lambda r: r["symbol"]), str)
    d.groups("Commodity and regime", grouped(mine, lambda r: f"{r['symbol']}: {label(r['own']['regime'])}"), str)


def build(rows: list[dict], runs: list[dict], history: dict, old: list[dict], when: str) -> tuple[Doc, dict]:
    d, q = Doc(), quality(rows)
    usable = {(v["source"], v["group"]) for v in q.values() if v["passed"]}
    d.h(1, "Regime research report")
    d.p(f"Made {when}. Research only: no live rule was changed.")
    top = len(d.parts)
    _quality_section(d, rows, q)
    _performance_section(d, rows, usable)
    _disagreement_section(d, rows)
    verdicts = _alternatives_section(d, rows, usable, history, old)
    _mcx_section(d, rows)
    d.h(2, "How to read this")
    d.ul([f"Insufficient: under {MIN_WATCH} trades. Watch: under {MIN_TRADES} trades or under {MIN_DAYS} separate days. Evaluate: both reached.",
          "Evaluate means there is enough data to look at, not that the group is good.",
          "The 95% range resamples whole days. A range that includes zero is not evidence of an edge.",
          "With this many groups, some look good by chance. A result has to hold on new trades too.",
          "Costs are the backtests' round-trip rates. Spread exits are charged on entry prices.",
          *[f"Backtest used: run {r['id']} ({r['segment']}), {r['start_date']} to {r['end_date']}, {r['signals']} signals." for r in runs],
          "Passing every check only earns a proposal. Live rules change only after the owner approves it."])
    body, d.parts = d.parts[top:], d.parts[:top]
    d.h(2, "Verdict")
    failed = [name(v["source"]) + (f" ({v['group']})" if v["source"] == "journal" else "") for v in q.values() if not v["passed"]]
    if not rows:
        d.p("No signals found in the database.")
    if failed:
        d.p(f"Match rate under {MATCH_TARGET:.0%} or not checkable: {', '.join(failed)}.")
    if verdicts:
        d.table(["Data", "Alternative", "Result"], [[v["data"], v["alternative"], v["verdict"]] for v in verdicts])
    elif rows:
        d.p("No alternative has trades to judge yet.")
    d.parts += body
    return d, {"quality": q, "verdicts": verdicts, "history": history}


__all__ = ["build", "drawdown"]
