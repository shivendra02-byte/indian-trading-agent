"""What a held position gains or loses only because its futures contract was replaced (28 Dec 2026).

The daily series joins each MCX contract to the next at expiry without adjusting the older prices, so the
price jump between the two contracts was counted as profit for buys and loss for sells. NIFTY and BANKNIFTY
are simulated on the index itself, while a futures buyer also pays the premium that melts away by expiry.
``Rolls.points()`` gives the points to take off a buy (add to a sell):

* measured: both contracts' stored 1H bars at the last hour both traded, for contracts seen since the
  instrument history starts (about Dec 2026);
* estimated before that: ``contract_change.monthly_pct`` of research.yaml x the entry price x months held.
  Markets without an estimate (crude, natural gas: their curve changes direction) are left as they were.

Only the result is corrected. Signals, stops and targets still read the joined series.
"""

from __future__ import annotations

from datetime import date, timedelta

from backend.research import config as rcfg

MAX_OVERLAP_AGE = 10     # the last common hour must be within this many days of the expiry


class Rolls:
    def __init__(self, symbol: str):
        from backend.research.data import MCX_RESEARCH
        self.symbol = symbol
        cfg = rcfg.load().get("contract_change") or {}
        self.on = bool(cfg)
        self.rate = (cfg.get("monthly_pct") or {}).get(symbol)
        self.contracts = _contracts(symbol) if self.on and symbol in MCX_RESEARCH else []
        self.known_from = min((c["first_seen"][:10] for c in self.contracts), default=None)
        self._gaps: dict[int, float | None] = {}

    def _estimate(self, price: float, start: date, end: date) -> float:
        return price * float(self.rate or 0) / 100 * max((end - start).days, 0) / 30.44

    def _gap(self, i: int) -> float | None:
        if i not in self._gaps:
            self._gaps[i] = _measure(self.contracts[i], self.contracts[i + 1])
        return self._gaps[i]

    def points(self, price: float, start: str, end: str) -> tuple[float, str | None]:
        """(points a buy gained from contract changes alone, how it is known) between two days."""
        if not self.on:
            return 0.0, None
        a, b = date.fromisoformat(start[:10]), date.fromisoformat(end[:10])
        total, how = 0.0, set()
        guess_until = min(b, date.fromisoformat(self.known_from)) if self.known_from else b
        if guess_until > a:
            total += self._estimate(price, a, guess_until)
            how.add("estimated" if self.rate else "not corrected")
        for i in range(len(self.contracts) - 1):
            expiry = self.contracts[i]["expiry"][:10]
            if not max(start[:10], self.known_from) <= expiry < end[:10]:
                continue
            gap = self._gap(i)
            if gap is not None:
                total += gap
                how.add("measured")
            else:
                since = date.fromisoformat(expiry)
                total += self._estimate(price, since, date.fromisoformat(self.contracts[i + 1]["expiry"][:10]))
                how.add("estimated" if self.rate else "not corrected")
        return total, " + ".join(sorted(how)) or None


def _contracts(symbol: str) -> list[dict]:
    from backend.db import get_db
    from backend.marketdata.store import ensure_marketdata_tables
    ensure_marketdata_tables()
    with get_db() as conn:
        return [dict(r) for r in conn.execute("SELECT instrument_token, tradingsymbol, expiry, first_seen FROM "
                                              "mcx_contracts WHERE name = ? ORDER BY expiry", (symbol,))]


def _measure(old: dict, new: dict) -> float | None:
    """New minus old contract's price at the last hour both traded, up to the old one's expiry."""
    from backend.db import get_db
    expiry = old["expiry"][:10]
    first = (date.fromisoformat(expiry) - timedelta(days=MAX_OVERLAP_AGE)).isoformat()
    with get_db() as conn:
        r = conn.execute("""SELECT b.close - a.close FROM candles a JOIN candles b ON b.ts = a.ts
                            WHERE a.instrument_token = ? AND b.instrument_token = ? AND a.interval = '60minute'
                              AND b.interval = '60minute' AND a.ts >= ? AND a.ts < ? ORDER BY a.ts DESC LIMIT 1""",
                         (old["instrument_token"], new["instrument_token"], first, expiry + "T99")).fetchone()
    return float(r[0]) if r and r[0] is not None else None
