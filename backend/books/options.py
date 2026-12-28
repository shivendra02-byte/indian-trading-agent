"""The two option strategies on stored end-of-day chains of NIFTY and SENSEX.

  iron_butterfly   sell the at-the-money call and put of the weekly expiry, buy one of each further out
  calendar_spread  sell the at-the-money weekly call, buy the same strike in a monthly expiry

Both only on a sideways day. The regime is the one known before the entry day; strikes and prices are that day's
close, so an entry could really be made near the close. Take profit and stop are checked at every 1H close and on
the closing prices (hourly since 28 Dec 2026, asked by the owner): the paper journal on real Kite quotes, the backtest
on estimated prices, since no intraday option history exists. An overnight gap can still lose more than the stop.
"""

from __future__ import annotations

import bisect
import calendar as _cal
from datetime import date, datetime, timedelta

KEYS = ("iron_butterfly", "calendar_spread")
SIGN = {"long": 1, "short": -1}


class Data:
    """Stored chains, volatility and regimes of one run, cached."""

    def __init__(self, end: str | None = None):
        from backend.decision.config import get_config
        from backend.options import spread_research, spreads, store
        from backend.options.spread_v2 import _RepairedStore
        from backend.options.hourly_marks import HourlyIndex
        self.rate = get_config().global_.option_data.risk_free_rate
        self.store = _RepairedStore(store, self.rate)
        self.hourly = HourlyIndex(use_10min=True)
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
        from backend.signals.regime import _cfg as regime_cfg

        def at(src: str) -> tuple[list, int]:
            if src not in self._regimes:
                bars = self._bars.get(src) or []
                self._regimes[src] = ([b["ts"][:10] for b in bars], label_series(bars) if bars else [])
            days, labels = self._regimes[src]
            return labels, bisect.bisect_left(days, day) - 1

        self.spreads._regime_bars(symbol, day, self.scfg, self._bars)         # fills the cache with the daily bars
        src, fallback = self.spreads.regime_source(symbol, self.scfg, self._bars), self.scfg["regime_source"].get(symbol, symbol)
        labels, i = at(src)
        if src != fallback and i + 1 < regime_cfg().min_daily_bars:           # its own history doesn't reach back this far
            self.spreads._regime_bars(fallback, day, self.scfg, self._bars)
            labels, i = at(fallback)
        return regime_at(labels, i) if i >= 0 else "UNSTABLE"

    def iv_pct(self, symbol: str, day: str) -> float | None:
        """Where the at-the-money volatility stands against the year before ``day`` (0-100)."""
        if symbol not in self._iv:
            from backend.options import store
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


def _rows(pos: dict, day: str, data: Data) -> list[dict | None]:
    """Each leg's row in ``day``'s chain."""
    return [next((r for r in data.chain(pos["symbol"], day, leg["expiry"])
                  if r["strike"] == leg["strike"] and r["opt_type"] == leg["type"]), None) for leg in pos["legs"]]


def gross_points(pos: dict, prices: list[float]) -> float:
    return sum(SIGN[g["side"]] * (p - g["price"]) for g, p in zip(pos["legs"], prices))


def hit(pos: dict, prices: list[float]) -> str | None:
    gross = gross_points(pos, prices)
    return "stop" if gross <= -pos["stop_at_loss"] else "take_profit" if gross >= pos["target"] else None


def result(pos: dict, prices: list[float], day: str, reason: str | None, data: Data, at: str | None = None, **extra) -> dict:
    """The trade valued at ``prices``. ``at``: the time of an hourly check (None = the day's close)."""
    gross, unit = gross_points(pos, prices), pos["lots"] * pos["lot_size"]
    cost = data.cost_points(pos, prices)
    net = gross - cost
    return {"status": "closed" if reason else "open", "entry_date": pos["entry_date"], "entry_price": pos["base"],
            "stop": None, "target": None, "qty": pos["lots"], "exit_date": day if reason else None,
            "exit_price": round(pos["base"] + (-gross if pos["credit"] else gross), 2) if reason else None,
            "exit_reason": reason, "pnl_r": round(net / pos["risk"], 4), "pnl_rupees": round(net * unit, 0),
            "extra": {"cost_r": round(cost / pos["risk"], 3), "lot_size": pos["lot_size"], "expiry": pos["expiry"],
                      "vix": pos["vix"], "last_day": day, "gross_points": round(gross, 2), "prices": [round(p, 2) for p in prices],
                      **({"at": at} if at else {}), **extra}}


def hourly_prices(pos: dict, day: str, prev_day: str, prev: list[dict | None], data: Data) -> list[tuple[str, list[float]]]:
    """Estimated leg prices at each 1H close of ``day`` before the market close (no intraday option history
    exists): each leg keeps its volatility from the stored day before, its forward moves with the index.
    Empty when the hourly bars or a volatility are missing. SENSEX moves with NIFTY."""
    from backend.options import black76
    from backend.options.hourly_marks import _years_to_expiry
    if not all(r and r.get("iv") and (r.get("forward") or r.get("underlying")) for r in prev):
        return []
    bars, before = data.hourly.bars(pos["symbol"], day)[0], data.hourly.bars(pos["symbol"], prev_day)[0]
    if not bars or not before:
        return []
    out = []
    for b in bars:
        at = datetime.fromisoformat(b["ts"]) + timedelta(hours=1)
        if at.strftime("%H:%M") >= "15:30":
            break
        move = b["close"] / before[-1]["close"]
        out.append((at.strftime("%H:%M"), [
            black76.price((r.get("forward") or r["underlying"]) * move, leg["strike"], _years_to_expiry(at, leg["expiry"]),
                          data.rate, r["iv"], leg["type"]) for leg, r in zip(pos["legs"], prev)]))
    return out


def follow(pos: dict, days: list[str], data: Data, hourly: bool = False) -> dict:
    """The position on every stored day after the entry, on closing prices. ``hourly`` (backtests): also at each 1H
    close on estimated prices; the paper journal uses real quotes there (``journal.check_options``).
    R = result after costs / the planned loss at the stop."""
    last, prev_day, prev = result(pos, [g["price"] for g in pos["legs"]], pos["entry_date"], None, data), pos["entry_date"], None
    seen = checked = 0
    for day in days:
        if day <= pos["entry_date"]:
            continue
        if day >= pos["expiry"]:       # no usable price on the planned exit day
            return {**last, "status": "void", "exit_reason": "no option prices on the exit day", "exit_date": day}
        if hourly:
            marks = hourly_prices(pos, day, prev_day, prev or _rows(pos, prev_day, data), data)
            seen, checked = seen + 1, checked + bool(marks)
            for at, prices in marks:
                if why := hit(pos, prices):
                    return result(pos, prices, day, why, data, at, days_seen=seen, days_hourly=checked)
        rows = _rows(pos, day, data)
        if not all(r and r.get("close") for r in rows):
            continue
        prev_day, prev = day, rows
        prices = [r["close"] for r in rows]
        why = hit(pos, prices) or ("day_before_expiry" if day >= pos["last_day"] else None)
        last = result(pos, prices, day, why, data, **({"days_seen": seen, "days_hourly": checked} if hourly else {}))
        if why:
            return last
    return last
