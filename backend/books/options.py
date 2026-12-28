"""The two option strategies on stored end-of-day chains of NIFTY and SENSEX (closing prices only).

  iron_butterfly   sell the at-the-money call and put of the weekly expiry, buy one of each further out
  calendar_spread  sell the at-the-money weekly call, buy the same strike in a monthly expiry

Both only on a sideways day. The regime is the one known before the entry day; strikes and prices are that day's
close, so an entry could really be made near the close. Checked once a day on closing prices: a move inside the
day that would have hit the stop is not seen, and an overnight gap can lose more than the stop.
"""

from __future__ import annotations

import bisect
import calendar as _cal
from datetime import date

KEYS = ("iron_butterfly", "calendar_spread")
SIGN = {"long": 1, "short": -1}


class Data:
    """Stored chains, volatility and regimes of one run, cached."""

    def __init__(self, end: str | None = None):
        from backend.decision.config import get_config
        from backend.options import spread_research, spreads, store
        from backend.options.spread_v2 import _RepairedStore
        self.store = _RepairedStore(store, get_config().global_.option_data.risk_free_rate)
        self.costs = spread_research.settings()["costs"]
        self.spreads, self.scfg = spreads, spreads.settings()
        self.end, self._regimes, self._iv, self._bars, self._expiries = end, {}, {}, {}, {}

    def days(self, symbol: str, first: str, last: str) -> list[str]:
        from backend.db import get_db
        with get_db() as conn:
            return [r["trade_date"] for r in conn.execute(
                "SELECT DISTINCT trade_date FROM option_eod WHERE symbol = ? AND trade_date BETWEEN ? AND ? ORDER BY 1",
                (symbol, first, last))]

    def expiries(self, symbol: str, day: str) -> list[str]:
        key = (symbol, day)
        if key not in self._expiries:
            self._expiries[key] = self.store.expiries(symbol, day)
        return self._expiries[key]

    def chain(self, symbol: str, day: str, expiry: str) -> list[dict]:
        return self.store.chain(symbol, day, expiry)

    def regime(self, symbol: str, day: str) -> str:
        """The index's daily regime from bars before ``day``."""
        from backend.signals.regime import label_series, regime_at
        self.spreads._regime_on(symbol, day, self.scfg, self._bars)           # fills the cache with the daily bars
        src = self.spreads.regime_source(symbol, self.scfg, self._bars)
        if src not in self._regimes:
            bars = self._bars.get(src) or []
            self._regimes[src] = ([b["ts"][:10] for b in bars], label_series(bars) if bars else [])
        days, labels = self._regimes[src]
        i = bisect.bisect_left(days, day) - 1
        return regime_at(labels, i) if i >= 0 else "UNSTABLE"

    def iv_pct(self, symbol: str, day: str) -> float | None:
        """Where the at-the-money volatility stands against the year before ``day`` (0-100)."""
        if symbol not in self._iv:
            from backend.options import store
            from datetime import timedelta
            end = (date.fromisoformat(self.end or day) + timedelta(days=1)).isoformat()
            self._iv[symbol] = store.atm_iv_history(symbol, end, days=5000)
        rows = self._iv[symbol]
        i = bisect.bisect_right([d for d, _ in rows], day)
        if not i or rows[i - 1][0] != day:
            return None
        past = [v for _, v in rows[max(0, i - 253):i - 1]]
        return round(100 * sum(v <= rows[i - 1][1] for v in past) / len(past), 1) if len(past) >= 60 else None

    def vix(self, day: str) -> float | None:
        return self.store.vix_on(day)

    def event(self, day: str, expiry: str) -> str | None:
        return self.spreads._blocked(date.fromisoformat(day), expiry)

    def last_day(self, expiry: str) -> str:
        return self.spreads.last_trading_day_before(expiry)

    def cost_points(self, pos: dict, exit_prices: list[float] | None) -> float:
        """Costs per unit, leg by leg (a calendar holds the same strike twice)."""
        from backend.options.spread_research import cost_points
        total = 0.0
        for n, leg in enumerate(pos["legs"]):
            one = {"legs": [leg], "symbol": pos["symbol"], "lots": pos["lots"], "lot_size": pos["lot_size"],
                   "signal_date": pos["entry_date"]}
            total += cost_points(one, None if exit_prices is None else {(leg["strike"], leg["type"]): exit_prices[n]}, self.costs)
        return total


def _days_between(a: str, b: str) -> int:
    return (date.fromisoformat(b) - date.fromisoformat(a)).days


def monthly(expiries: list[str]) -> list[str]:
    """The last listed expiry of each calendar month, in the last ten days of that month."""
    last: dict[str, str] = {}
    for e in sorted(expiries):
        last[e[:7]] = e
    return [e for m, e in last.items() if int(e[8:10]) > _cal.monthrange(int(m[:4]), int(m[5:7]))[1] - 10]


def _leg(row: dict, side: str, expiry: str) -> dict:
    return {"side": side, "type": row["opt_type"], "strike": row["strike"], "expiry": expiry, "price": row["close"]}


def entry(key: str, symbol: str, day: str, cfg: dict, data: Data) -> tuple[dict | None, str]:
    """(position, "") or (None, why not)."""
    regime = data.regime(symbol, day)
    if regime not in cfg["regimes"]:
        return None, f"regime {regime}"
    from backend.books.config import skipped
    if skipped(cfg, symbol=symbol, regime=regime):
        return None, "left out by a rule"
    listed = data.expiries(symbol, day)
    near = next((e for e in listed if cfg["min_days"] <= _days_between(day, e) <= cfg["max_days"]), None)
    if not near:
        return None, "no weekly expiry in the entry window"
    vix = data.vix(day)
    if vix is None or vix > cfg["max_vix"]:
        return None, "India VIX unknown" if vix is None else "India VIX too high"
    iv = None
    if cfg.get("min_iv_pct") is not None or cfg.get("max_iv_pct") is not None:
        iv = data.iv_pct(symbol, day)
        if iv is None:
            return None, "not enough volatility history"
        if cfg.get("min_iv_pct") is not None and iv < cfg["min_iv_pct"]:
            return None, "options too cheap to sell"
        if cfg.get("max_iv_pct") is not None and iv > cfg["max_iv_pct"]:
            return None, "options not cheap enough"
    if cfg.get("avoid_events") and (why := data.event(day, near)):
        return None, why.split(":")[0]
    chain = [r for r in data.chain(symbol, day, near) if r.get("close")]
    traded = {(r["strike"], r["opt_type"]): r for r in chain
              if r.get("priced_by") == "trade" and (r.get("volume") or 0) >= cfg["account"]["min_volume"]}
    centre = next((r["forward"] for r in chain if r.get("forward")), None) or next((r["underlying"] for r in chain if r.get("underlying")), None)
    if not centre:
        return None, "no option prices"
    strikes = sorted({k for k, t in traded if t == "CE"} & {k for k, t in traded if t == "PE"})
    if key == "iron_butterfly":
        if not strikes:
            return None, "at-the-money options not traded"
        mid = min(strikes, key=lambda k: abs(k - centre))
        gap = centre * cfg["wing_pct"] / 100
        up = min((k for k, t in traded if t == "CE" and k > mid), key=lambda k: abs(k - mid - gap), default=None)
        dn = min((k for k, t in traded if t == "PE" and k < mid), key=lambda k: abs(mid - k - gap), default=None)
        if up is None or dn is None or not all(0.5 * gap <= d <= 1.5 * gap for d in (up - mid, mid - dn)):
            return None, "no traded option far enough out"
        legs = [_leg(traded[(mid, "CE")], "short", near), _leg(traded[(mid, "PE")], "short", near),
                _leg(traded[(up, "CE")], "long", near), _leg(traded[(dn, "PE")], "long", near)]
        base = -sum(SIGN[g["side"]] * g["price"] for g in legs)
        worst = max(up - mid, mid - dn) - base
    else:
        far = next((e for e in monthly(listed) if _days_between(near, e) >= cfg["far_min_days"]), None)
        if not far:
            return None, "no monthly expiry far enough out"
        later = {r["strike"]: r for r in data.chain(symbol, day, far) if r["opt_type"] == "CE" and r.get("close")
                 and r.get("priced_by") == "trade" and (r.get("volume") or 0) >= cfg["account"]["min_volume"]}
        both = [k for k in strikes if k in later]
        if not both:
            return None, "no strike traded in both expiries"
        mid = min(both, key=lambda k: abs(k - centre))
        legs = [_leg(traded[(mid, "CE")], "short", near), _leg(later[mid], "long", far)]
        base = sum(SIGN[g["side"]] * g["price"] for g in legs)
        worst = base
    if abs(mid - centre) > 0.01 * centre:
        return None, "at-the-money options not traded"
    if base <= 0 or worst <= 0:
        return None, "prices don't make sense"
    acc, lot = cfg["account"], int(next((r["lot_size"] for r in chain if r.get("lot_size")), 0) or 0)
    risk = min(base * cfg["stop_pct"] / 100, worst)
    if not lot:
        return None, "lot size unknown"
    lots = int(min(acc["capital"] * acc["risk_pct"] / 100 / (risk * lot), acc["capital"] * acc["max_loss_pct"] / 100 / (worst * lot)))
    if lots < 1:
        if risk * lot > acc["capital"] * acc["one_lot_max_risk_pct"] / 100 or worst * lot > acc["capital"] * acc["max_loss_pct"] / 100:
            return None, "one lot risks too much"
        lots = 1
    return {"symbol": symbol, "signal_date": day, "entry_date": day, "legs": legs, "expiry": near, "base": round(base, 2),
            "risk": round(risk, 2), "worst": round(worst, 2), "target": round(base * cfg["take_profit_pct"] / 100, 2),
            "stop_at_loss": round(base * cfg["stop_pct"] / 100, 2), "last_day": data.last_day(near), "lots": lots, "lot_size": lot,
            "regime": regime, "vix": vix, "iv_pct": iv, "credit": key == "iron_butterfly"}, ""


def _mark(pos: dict, day: str, data: Data) -> list[float] | None:
    out = []
    for leg in pos["legs"]:
        row = next((r for r in data.chain(pos["symbol"], day, leg["expiry"])
                    if r["strike"] == leg["strike"] and r["opt_type"] == leg["type"]), None)
        if not row or not row.get("close"):
            return None
        out.append(row["close"])
    return out


def follow(pos: dict, days: list[str], data: Data) -> dict:
    """Check the position on every stored day after the entry. R = result after costs / the planned loss at the stop."""
    unit = pos["lots"] * pos["lot_size"]

    def result(prices: list[float], day: str, reason: str | None) -> dict:
        gross = sum(SIGN[g["side"]] * (p - g["price"]) for g, p in zip(pos["legs"], prices))
        cost = data.cost_points(pos, prices)
        net = gross - cost
        return {"status": "closed" if reason else "open", "entry_date": pos["entry_date"], "entry_price": pos["base"],
                "stop": None, "target": None, "qty": pos["lots"], "exit_date": day if reason else None,
                "exit_price": round(pos["base"] + (-gross if pos["credit"] else gross), 2) if reason else None,
                "exit_reason": reason, "pnl_r": round(net / pos["risk"], 4), "pnl_rupees": round(net * unit, 0),
                "extra": {"cost_r": round(cost / pos["risk"], 3), "lot_size": pos["lot_size"], "expiry": pos["expiry"],
                          "vix": pos["vix"], "last_day": day, "gross_points": round(gross, 2),
                          "closing_prices": [round(p, 2) for p in prices]}}

    last = result([g["price"] for g in pos["legs"]], pos["entry_date"], None)
    for day in days:
        if day <= pos["entry_date"]:
            continue
        if day >= pos["expiry"]:       # no usable price on the planned exit day
            return {**last, "status": "void", "exit_reason": "no option prices on the exit day", "exit_date": day}
        prices = _mark(pos, day, data)
        if prices is None:
            continue
        gross = sum(SIGN[g["side"]] * (p - g["price"]) for g, p in zip(pos["legs"], prices))
        why = ("stop" if gross <= -pos["stop_at_loss"] else "take_profit" if gross >= pos["target"]
               else "day_before_expiry" if day >= pos["last_day"] else None)
        last = result(prices, day, why)
        if why:
            return last
    return last
