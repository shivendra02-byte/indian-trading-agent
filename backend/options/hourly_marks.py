"""Estimated spread values on each 1H close of the index (4 Dec 2026).

Only end-of-day option chains are stored, so backtests used to check stops on daily closes: a stop
passed during the day was only seen at the close, and losses ran past 1R (credit-spread stops
averaged −1.6R, worst −2.3R, in the 24 Nov–4 Dec CSV). The live engine checks stops on 1H closes.

To check a stop on each 1H close in a backtest, the spread is re-priced with Black-76 at that bar:
the forward moves with the index (``forward_prev × bar close / previous close``), each leg keeps its
implied volatility from the previous day's stored chain, and time to expiry shrinks to the bar's end.
The first bar opening or closing past the stop exits there (the open covers overnight gaps). It is an
estimate: intraday IV changes (a volatility spike makes losses bigger) are not modelled.

Index 1H bars come from stored ``60minute`` candles, else ``5minute`` candles resampled to the hour.
SENSEX has no stored intraday bars and follows NIFTY's percentage moves (as in ``spread_v2``).
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from backend.options import black76

EXPIRY_CLOSE = time(15, 30)
HOURLY_SOURCE = {"SENSEX": "NIFTY"}


class HourlyIndex:
    """Completed 1H bars per index and day, loaded once per backtest."""

    def __init__(self, use_10min: bool = False):
        self.use_10min = use_10min   # also fill days without 1H bars from 10-minute bars (condor entry test)
        self._by_day: dict[str, dict[str, list[dict]]] = {}

    def _load(self, name: str) -> dict[str, list[dict]]:
        if name in self._by_day:
            return self._by_day[name]
        import sqlite3
        from backend.marketdata.candles import _resample_minutes, get_candles, resample_hours
        from backend.marketdata.instruments import spot_instrument
        days: dict[str, list[dict]] = {}
        try:
            inst = spot_instrument(name)
        except sqlite3.OperationalError:     # no instrument master yet (fresh install, tests)
            inst = None
        if inst:
            token = inst["instrument_token"]
            h1 = get_candles(token, "60minute")
            have = {b["ts"][:10] for b in h1}
            m5 = [b for b in get_candles(token, "5minute") if b["ts"][:10] not in have]
            rows = h1 + (resample_hours(_resample_minutes(m5, "NSE", 60), "NSE", 1) if m5 else [])
            if self.use_10min:
                have |= {b["ts"][:10] for b in m5}
                m10 = [b for b in get_candles(token, "10minute") if b["ts"][:10] not in have]
                rows = rows + (resample_hours(_resample_minutes(m10, "NSE", 60), "NSE", 1) if m10 else [])
            for b in rows:
                days.setdefault(b["ts"][:10], []).append(b)
            for v in days.values():
                v.sort(key=lambda b: b["ts"])
        self._by_day[name] = days
        return days

    def bars(self, symbol: str, day: str) -> tuple[list[dict], float | None]:
        """(1H bars of ``day``, the source's close on the session before) for ``symbol``."""
        days = self._load(HOURLY_SOURCE.get(symbol, symbol))
        today = days.get(day) or []
        before = [d for d in days if d < day]
        prev_close = days[max(before)][-1]["close"] if before else None
        return today, prev_close

    def all_bars(self, symbol: str) -> list[dict]:
        """Every loaded 1H bar of ``symbol``'s source, in time order."""
        days = self._load(HOURLY_SOURCE.get(symbol, symbol))
        return [b for d in sorted(days) for b in days[d]]

    def coverage(self, symbol: str) -> dict:
        days = sorted(self._load(HOURLY_SOURCE.get(symbol, symbol)))
        return {"source": HOURLY_SOURCE.get(symbol, symbol), "days": len(days),
                "first": days[0] if days else None, "last": days[-1] if days else None}


def _years_to_expiry(at: datetime, expiry: str) -> float:
    end = datetime.combine(date.fromisoformat(expiry), EXPIRY_CLOSE)
    return max((end - at).total_seconds(), 60.0) / (365.0 * 24 * 3600)


def leg_vols(legs: list[dict], prev_chain: list[dict]) -> dict | None:
    """{(strike, type): iv} from the previous day's chain, or None when a leg has no IV."""
    by_key = {(r["strike"], r["opt_type"]): r for r in prev_chain}
    out = {}
    for leg in legs:
        row = by_key.get((leg["strike"], leg["type"]))
        if not row or not row.get("iv"):
            return None
        out[(leg["strike"], leg["type"])] = float(row["iv"])
    return out


def chain_forward(prev_chain: list[dict]) -> float | None:
    for r in prev_chain:
        f = r.get("forward") or r.get("underlying")
        if f:
            return float(f)
    return None


def estimate_value(legs: list[dict], vols: dict, forward: float, T: float, r: float, debit: bool) -> float:
    total = 0.0
    for leg in legs:
        p = black76.price(forward, leg["strike"], T, r, vols[(leg["strike"], leg["type"])], leg["type"])
        total += p if leg["side"] == "short" else -p
    return max(0.0, -total if debit else total)


def first_hit(sp: dict, day: str, prev_chain: list[dict], hourly: HourlyIndex, r: float,
              hit, debit: bool = False) -> tuple[str, float] | None:
    """First (bar time, estimated value) on ``day`` at which ``hit(value)`` is true — checked on each
    bar's open (gap) and close. None when nothing hit or the day can't be estimated."""
    bars, prev_close = hourly.bars(sp["symbol"], day)
    vols = leg_vols(sp["legs"], prev_chain)
    f_prev = chain_forward(prev_chain)
    if not bars or not prev_close or not vols or not f_prev:
        return None
    width = float(sp.get("width") or 0)
    for b in bars:
        start = datetime.fromisoformat(b["ts"])
        for px, at in ((b["open"], start), (b["close"], start + timedelta(hours=1))):
            v = estimate_value(sp["legs"], vols, f_prev * px / prev_close, _years_to_expiry(at, sp["expiry"]), r, debit)
            if width:
                v = min(v, width)
            if hit(v):
                return at.isoformat(timespec="minutes"), round(v, 2)
    return None


def chain_at(prev_chain: list[dict], ratio: float, at: datetime, expiry: str, r: float) -> list[dict]:
    """The previous day's chain re-priced at ``at`` (11 Dec 2026, spread trigger backtest): the forward
    moves with the index (``ratio`` = index now ÷ its previous close), each strike keeps its implied
    volatility from that chain and time to expiry shrinks to ``at``. Price, delta and forward are
    replaced; strikes without an IV are left out. Used to price an intraday entry at the signal time
    instead of on that day's closing prices (which already know the rest of the day)."""
    f_prev = chain_forward(prev_chain)
    if not f_prev or not ratio:
        return []
    F, T = f_prev * ratio, _years_to_expiry(at, expiry)
    out = []
    for row in prev_chain:
        iv, kind = row.get("iv"), row.get("opt_type")
        if not iv or kind not in ("CE", "PE"):
            continue
        p = round(black76.price(F, row["strike"], T, r, iv, kind), 2)
        out.append({**row, "close": p, "settle": p, "forward": F,
                    "delta": black76.greeks(F, row["strike"], T, r, iv, kind)["delta"],
                    "priced_at": at.isoformat(timespec="minutes")})
    return out
