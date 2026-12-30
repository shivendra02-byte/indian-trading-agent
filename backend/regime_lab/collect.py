"""Past signals from the journal, the spread tables and stored backtests, each with its rebuilt labels.

Timing: ``decision`` is the close of the signal bar. Daily bars are used only up to the day before the
signal, as the live scans do; 1H and 4H bars only when they had closed by then.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from backend.decision.config import get_config
from backend.journal.dedupe import dedupe_same_trade
from backend.regime_lab import labels
from backend.regime_lab.reader import Reader
from tradingagents.utils.market_calendar import MCX, NSE

VERSIONS = Path(__file__).resolve().parents[2] / "config" / "regime_versions.json"
FUTURES = ("stock_futures", "index_futures", "mcx")
GROUPS = ("NSE futures", "MCX", "Option spreads")
INTRADAY_10M = ("orb", "fhm")                     # signal bar 10 minutes (or read as such: never too late)
CHART = ("trendline_bounce", "trendline_break", "triangle_breakout", "asc_triangle", "desc_triangle")
SENSEX_OWN_FROM = "2026-12-04"                    # SENSEX spreads read their own daily regime from this day
BACKTESTS = {"stock_futures_proxy": "stock_futures", "index_futures_proxy": "index_futures", "sweep_proxy": "stock_futures"}
RETIRED_EXIT = "retired"
OWN_REGIME = "trend_pullback"                     # NSE setup gated by, and saved with, the instrument's own daily regime
PASSED = ("shortlisted", "approved", "rejected_panel", "not_selected")     # journal: every rule and the minimum score passed


def stale(snap: dict | None, day: str, nse: bool) -> str:
    """Why a snapshot can't be trusted for ``day``: its last daily bar isn't the session before (MCX: over 4 days old)."""
    from datetime import date

    from tradingagents.utils.market_calendar import previous_trading_day
    if not snap:
        return "no bars"
    last, d = snap["bar"][:10], date.fromisoformat(day)
    old = last < previous_trading_day(d).isoformat() if nse else (d - date.fromisoformat(last)).days > 4
    return f"stale bars (last {last})" if old else ""


class Rules:
    """Which regime settings a rule version used. ``exact`` is False when only the date could tell."""

    def __init__(self, path: Path = VERSIONS):
        data = json.loads(path.read_text())
        self.eras, self.versions = data["eras"], data["versions"]
        cfg = get_config()
        mcx = cfg.instrument("mcx").model_extra or {}
        self.live = {"from": "live", "regime": cfg.global_.regime.model_dump(), "mcx_timeframe": mcx.get("regime_timeframe") or "day",
                     "mcx_high_vol_trend": bool(mcx.get("regime_high_vol_trend")), "regime_4h": mcx.get("regime_4h")}
        self.live_version = get_config().rule_version

    def find(self, version: str | None, day: str) -> tuple[dict, bool]:
        if version and version == self.live_version:
            return self.live, True
        if version in self.versions:
            return self.eras[self.versions[version]], True
        past = [e for e in self.eras if e["from"][:10] <= day[:10]]
        return (past[-1] if past else self.eras[0]), False


class Builder:
    def __init__(self, reader: Reader, rules: Rules | None = None):
        self.r, self.rules = reader, rules or Rules()
        mcx = get_config().instrument("mcx").model_extra or {}
        from backend.signals import mcx_engine
        self.mcx = mcx_engine.settings(mcx)
        self._memo: dict = {}

    def memo(self, key, make):
        if key not in self._memo:
            self._memo[key] = make()
        return self._memo[key]

    # --- bars and labels, cached because many signals share a day ---

    def daily(self, token: int | None, day: str, inclusive: bool = False) -> list[dict]:
        """Daily bars before ``day`` (through it when ``inclusive``)."""
        return self.r.bars(token, "day", f"{day}T23:59:59" if inclusive else day, 450, inclusive=True) if token else []

    def market(self, name: str, day: str) -> dict | None:
        """The index's daily snapshot at the open of ``day``."""
        return self.memo(("market", name, day), lambda: labels.snapshot(self.daily(self.r.spot_token(name), day)))

    def own_daily(self, token: int | None, day: str, high_vol_trend: bool = False) -> dict | None:
        return self.memo(("own", token, day, high_vol_trend), lambda: labels.snapshot(self.daily(token, day), high_vol_trend=high_vol_trend))

    def index_extra(self, name: str, at: datetime) -> dict:
        """The 2H label at ``at`` and the older 50/200 label at the open of the day."""
        day, token = at.date().isoformat(), self.r.spot_token(name)
        if not token:
            return {"label_2h": None, "legacy": None}
        nifty = self.r.spot_token("NIFTY")
        return {"label_2h": self.memo(("2h", name, at), lambda: labels.label_2h(
                    self.r.bars(token, "60minute", at.isoformat(), 700, inclusive=False), at)),
                "legacy": self.memo(("legacy", day), lambda: labels.legacy([b["close"] for b in self.r.bars(nifty, "day", day, 330)]) if nifty else None)}

    def mcx_4h(self, token: int, at: datetime) -> list[dict]:
        return self.memo(("4h", token, at), lambda: labels.closed_4h(self.r.mcx_hourly(token, at.isoformat()), at))

    # --- one signal ---

    def futures(self, rec: dict) -> dict:
        """Labels of a futures / MCX signal: what gated it, the instrument's own, and the rebuilt record."""
        setup, seg, ts, day = rec["setup"], rec["segment"], rec["signal_ts"], rec["signal_ts"][:10]
        era, exact = self.rules.find(rec.get("rule_version"), day)
        if ts[11:16] in ("15:30", "23:59"):                          # chart patterns: signalled after the close
            at = datetime.fromisoformat(ts)
        else:
            at = labels.bar_close(ts, 10 if setup in INTRADAY_10M else 60, MCX if seg == "mcx" else NSE)
        out = {"decision_ts": at.isoformat(timespec="seconds"), "exact_rules": exact, "era": era["from"][:10]}
        rebuilt = None
        if seg == "mcx":
            token = rec["instrument_token"]
            chart = setup in CHART
            daily = self.daily(token, day, inclusive=chart)
            h4 = self.mcx_4h(token, at)
            if setup == "fhm":
                rebuilt = labels.era_regime(daily[-300:], era)["regime"] if daily else None
            elif chart or era["mcx_timeframe"] != "4h":
                hv = True if chart else era["mcx_high_vol_trend"]
                rebuilt = labels.era_regime(daily[-300:], era, high_vol_trend=hv)["regime"] if daily else None
            elif h4:
                rebuilt = labels.era_regime(h4, era, four_hour=True, high_vol_trend=era["mcx_high_vol_trend"])["regime"]
            four = self.mcx["timeframe"] == "4h"
            gate = own = self.memo(("mcx", token, at), lambda: labels.snapshot(
                h4 if four else daily, four_hour=four, high_vol_trend=self.mcx["high_vol_trend"], over_4h=self.mcx["regime_4h"]))
            market = self.own_daily(token, day)
            out.update(label_2h=None, legacy=None)
        else:
            nifty = self.r.spot_token("NIFTY")
            gate = market = self.market("NIFTY", day)
            token = self.r.spot_token(rec["symbol"])
            mine = setup == OWN_REGIME                                # as fno.run_hourly_scan: own regime, High Vol keeps its trend
            own = self.own_daily(token, day, high_vol_trend=mine)
            source = self.daily(token, day) if mine or setup == "fhm" else self.daily(nifty, day)
            rebuilt = labels.era_regime(source[-300:], era, high_vol_trend=mine)["regime"] if source else None
            out.update(self.index_extra("NIFTY", at))
        nse = seg != "mcx"
        why = {n: w for n, v in (("regime", gate), ("own", own)) if (w := stale(v, day, nse))}
        if "regime" in why:                                           # reported as missing, never guessed
            gate = None
        if "own" in why:
            own = None
        if ("own" if nse and setup == OWN_REGIME else "regime") in why:
            rebuilt = None
        return {**out, "rebuilt": rebuilt, "gate": gate, "own": own, "market": market,
                "missing": ", ".join(f"{n}: {w}" for n, w in why.items())}

    def spread(self, rec: dict, shadow: bool) -> dict:
        day, name, ts = rec["signal_date"], rec["symbol"], rec.get("signal_ts")
        book = rec.get("book") or ""
        era, _ = self.rules.find(None, day)                           # spread rows don't store a rule version
        if ts:
            minutes = 60 if rec.get("direction") == "range" or book.startswith("mr") else 15
            at = labels.bar_close(ts, minutes, NSE)
        else:
            at = datetime.fromisoformat(f"{day}T15:30:00")            # the old evening entries
        src = name
        if name == "SENSEX":
            own = self.r.spot_token("SENSEX")
            if day < SENSEX_OWN_FROM or not own or len(self.daily(own, day)) < era["regime"]["min_daily_bars"]:
                src = "NIFTY"
        evening = not ts
        bars = self.daily(self.r.spot_token(src), day, inclusive=evening)
        gate = labels.snapshot(bars) if evening else self.market(src, day)
        timed = "NIFTY" if name == "SENSEX" else name
        extra = self.index_extra(timed, at)
        if shadow:
            rebuilt = extra["label_2h"] if "2h" in (rec.get("variant") or "") else None
        else:
            rebuilt = labels.era_regime(bars[-300:], era)["regime"] if bars else None
        why = stale(gate, day, True)
        if why:
            gate = None
            rebuilt = rebuilt if shadow else None
        return {"decision_ts": at.isoformat(timespec="seconds"), "exact_rules": False, "era": era["from"][:10], **extra,
                "rebuilt": rebuilt, "gate": gate, "own": gate, "market": gate, "missing": f"regime: {why}" if why else ""}


# --- outcomes after costs --------------------------------------------------------------------------

def futures_net(rec: dict) -> float | None:
    """R after the backtests' round-trip cost (charges and slippage)."""
    from backend.backtest.batch import cost_r
    from backend.research.config import cost_bps
    if rec.get("pnl_r") is None:
        return None
    return rec["pnl_r"] - (cost_r(rec.get("entry"), rec.get("stop"), cost_bps(rec["segment"])) or 0.0)


def spread_net(rec: dict) -> float | None:
    """R after the research cost model. Leg prices at the exit aren't stored, so the exit side is charged on the
    entry prices (slightly too dear)."""
    from backend.options.spread_research import cost_points, settings
    if rec.get("pnl_r") is None or rec.get("pnl_points") is None or not rec.get("legs"):
        return None
    if rec["pnl_r"]:
        one_r = abs(rec["pnl_points"] / rec["pnl_r"])
    else:
        from backend.options.spreads import one_r_points, settings as live
        one_r = one_r_points(rec, live())
    if not one_r:
        return None
    legs = {(l["strike"], l["type"]): l["price"] for l in rec["legs"]}
    return rec["pnl_r"] - cost_points({**rec, "lots": rec.get("lots") or 1}, legs, settings()["costs"]) / one_r


# --- everything ------------------------------------------------------------------------------------

def _eligible(rec: dict) -> bool:
    """Every rule passed except, at most, the regime one: what a different regime label could have let through."""
    if rec.get("decision") == "near_miss":
        return False
    parts = [x for x in str(rec.get("reject_reason") or "").split("; ") if x]
    return all("not allowed in" in x or "(blocked_setups)" in x for x in parts)


def _row(source: str, group: str, rec: dict, lab: dict, r_net: float | None, **more) -> dict:
    recorded = rec.get("regime")
    match = None if recorded is None or lab["rebuilt"] is None else recorded == lab["rebuilt"]
    return {"source": source, "id": rec.get("id"), "group": group, "symbol": rec["symbol"], "segment": rec.get("segment"),
            "setup": more.pop("setup"), "direction": rec.get("direction"), "signal_ts": rec.get("signal_ts") or rec.get("signal_date"),
            "recorded": recorded, "match": match, "r_net": r_net, "eligible": _eligible(rec), "passed": True, **more, **lab}


def journal_rows(b: Builder) -> list[dict]:
    if not b.r.has("trade_journal"):
        return []
    recs = b.r.rows(f"SELECT * FROM trade_journal WHERE segment IN ({','.join('?' * len(FUTURES))}) ORDER BY signal_ts, id", FUTURES)
    recs = [r for r in recs if not r["setup"].startswith("opt_")]     # NIFTY option buying is not covered
    keep = {r["id"] for r in dedupe_same_trade(recs)}
    out = []
    for r in recs:
        done = r["track_status"] == "closed" and r.get("exit_reason") != RETIRED_EXIT and r["id"] in keep
        extra = r.get("extra") or {}
        out.append(_row("journal", "MCX" if r["segment"] == "mcx" else "NSE futures", r, b.futures(r), futures_net(r) if done else None,
                        setup=r["setup"], decision=r["decision"], htf=extra.get("htf_trend"), duplicate=r["id"] not in keep, passed=r["decision"] in PASSED))
    return out


def spread_rows(b: Builder) -> list[dict]:
    out = []
    for table, shadow in (("option_spreads", False), ("option_spreads_shadow", True)):
        if not b.r.has(table):
            continue
        for r in b.r.rows(f"SELECT * FROM {table} ORDER BY signal_date, id"):
            done = r["status"] != "open" and r.get("exit_reason") != RETIRED_EXIT
            lab = b.spread(r, shadow)
            if shadow and "2h" not in (r.get("variant") or ""):
                r = {**r, "regime": None}                             # mean-reversion books: no comparable label stored
            out.append(_row(table, "Option spreads", r, lab, spread_net(r) if done else None,
                            setup=r["strategy"] if not shadow else f"{r['book']}: {r['strategy']}",
                            decision=r.get("decision"), htf=None, duplicate=False))
    return out


def backtest_rows(b: Builder) -> tuple[list[dict], list[dict]]:
    """Trades of the longest finished ``current`` run of each futures backtest: (rows, runs used)."""
    out, used = [], []
    if not b.r.has("rule_backtests"):
        return out, used
    for segment, seg in BACKTESTS.items():
        runs = b.r.rows("SELECT id, segment, rule_set, rule_version, start_date, end_date, created_at FROM rule_backtests "
                        "WHERE segment = ? AND rule_set = 'current' AND status = 'done' AND trades IS NOT NULL "
                        "ORDER BY julianday(end_date) - julianday(start_date) DESC, id DESC LIMIT 1", (segment,))
        if not runs:
            continue
        run = runs[0]
        trades = json.loads(b.r.rows("SELECT trades FROM rule_backtests WHERE id = ?", (run["id"],))[0]["trades"] or "[]")
        n = 0
        for i, t in enumerate(trades):
            if t.get("stacked_all") or not t.get("signal_ts") or len(t["signal_ts"]) < 16:
                continue
            rec = {**t, "id": i, "segment": seg, "rule_version": run["rule_version"]}
            out.append(_row(f"backtest:{segment}", "NSE futures", rec, b.futures(rec),
                            futures_net(rec) if t.get("status") == "closed" else None,
                            setup=t["setup"], decision=t.get("decision"), htf=t.get("htf_trend"), duplicate=False, passed=bool(t.get("shortlisted"))))
            n += 1
        used.append({**run, "signals": n})
    return out, used


OLD_SETS = ("regime_hysteresis", "regime_min_slope", "vol_states", "vol_states_block", "vol_states_confirm", "regime_hv_trend_nse")


def old_experiments(r: Reader) -> list[dict]:
    """Finished runs of the regime experiments next to the ``current`` run of the same test and dates."""
    if not r.has("rule_backtests"):
        return []

    def result(row: dict) -> dict:
        ts = [t for t in json.loads(row["trades"] or "[]") if t.get("status") == "closed" and t.get("shortlisted")
              and not t.get("stacked_all") and not t.get("shadow_setup")]
        seg = BACKTESTS.get(row["segment"], "stock_futures")
        net = [futures_net({**t, "segment": seg}) * float(t.get("size_mult") or 1.0) for t in ts if t.get("pnl_r") is not None]
        return {"trades": len(net), "avg_r": sum(net) / len(net) if net else None}

    out = []
    for row in r.rows(f"SELECT * FROM rule_backtests WHERE status = 'done' AND rule_set IN ({','.join('?' * len(OLD_SETS))}) ORDER BY id", OLD_SETS):
        base = r.rows("SELECT * FROM rule_backtests WHERE status = 'done' AND rule_set = 'current' AND segment = ? AND start_date = ? "
                      "AND end_date = ? ORDER BY abs(id - ?) LIMIT 1", (row["segment"], row["start_date"], row["end_date"], row["id"]))
        out.append({"id": row["id"], "rule_set": row["rule_set"], "segment": row["segment"], "start": row["start_date"],
                    "end": row["end_date"], **result(row), "current_id": base[0]["id"] if base else None,
                    "current": result(base[0]) if base else None})
    return out


def label_history(b: Builder, days: int = 750) -> dict:
    """How NIFTY's daily label would have behaved under each rule: label changes a year and days per label."""
    from backend.signals.regime import _family
    token = b.r.spot_token("NIFTY")
    bars = b.r.bars(token, "day", "9999", days + 450) if token else []
    keys = ("regime", "hysteresis", "min_slope", "trend")
    seen: dict[str, list[str]] = {k: [] for k in keys}
    first = max(200, len(bars) - days)
    for i in range(first, len(bars)):
        s = labels.snapshot(bars[max(0, i - 449):i + 1])
        for k in keys:
            seen[k].append(s[k])
    n = len(seen["regime"])
    if n < 60:
        return {"days": n}
    out = {"days": n, "from": bars[first]["ts"][:10], "to": bars[-1]["ts"][:10], "rules": {}}
    for k, ls in seen.items():
        changes = sum(_family(x) != _family(y) for x, y in zip(ls, ls[1:]))
        out["rules"][k] = {"changes_per_year": round(250 * changes / n, 1), "same_as_current_pct": round(100 * sum(x == y for x, y in zip(ls, seen["regime"])) / n, 1),
                           "share": {x: round(100 * ls.count(x) / n, 1) for x in sorted(set(ls))}}
    return out
