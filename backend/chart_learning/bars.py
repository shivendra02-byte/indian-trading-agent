"""Stored bars for a chart mark: symbol names, bar series per timeframe, and snapping a mark to a bar."""
from __future__ import annotations

import re
from datetime import datetime

from backend.chart_learning.settings import load as settings

MCX_ALIASES = {
    "GOLD": "GOLDM", "GOLDM": "GOLDM", "GOLDMINI": "GOLDM", "GOLDPETAL": "GOLDM",
    "SILVER": "SILVERM", "SILVERM": "SILVERM", "SILVERMINI": "SILVERM", "SILVERMIC": "SILVERM",
    "CRUDEOIL": "CRUDEOILM", "CRUDE": "CRUDEOILM", "CRUDEOILM": "CRUDEOILM", "CRUDEOILMINI": "CRUDEOILM",
    "NATURALGAS": "NATGASMINI", "NATGAS": "NATGASMINI", "NATGASMINI": "NATGASMINI", "NATURALGASMINI": "NATGASMINI",
    "ZINC": "ZINCMINI", "ZINCMINI": "ZINCMINI",
}
INDEX_ALIASES = {"NIFTY": "NIFTY", "NIFTY50": "NIFTY", "BANKNIFTY": "BANKNIFTY", "NIFTYBANK": "BANKNIFTY",
                 "SENSEX": "SENSEX", "FINNIFTY": "FINNIFTY", "NIFTYFINSERVICE": "FINNIFTY"}
_PREFIX = re.compile(r"^(NSE|BSE|MCX|NFO|BFO|INDEX|NSE_EQ|IDX)[:_]")
_CONTRACT = re.compile(r"(\d{2}(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)(FUT)?|FUT|\d!|-EQ|\.NS|\.BO)$")


def normalize(raw: str | None) -> tuple[str | None, str | None]:
    """(symbol, market) for a name read off a chart: ``GOLDM1!`` → (GOLDM, mcx), ``NSE:TITAN`` →
    (TITAN, nse), ``NIFTY 50`` → (NIFTY, nse). Market is ``mcx`` or ``nse``; unknown text → (None, None)."""
    if not raw:
        return None, None
    s = re.sub(r"\s+", "", str(raw).upper())
    s = _PREFIX.sub("", s)
    for _ in range(3):
        s = _CONTRACT.sub("", s)
    s = re.sub(r"[^A-Z0-9&-]", "", s)
    if not s:
        return None, None
    if s in MCX_ALIASES:
        return MCX_ALIASES[s], "mcx"
    if s in INDEX_ALIASES:
        return INDEX_ALIASES[s], "nse"
    return s, "nse"


def market_of(symbol: str) -> str:
    from backend.marketdata.store import MCX_UNDERLYINGS
    return "mcx" if symbol in MCX_UNDERLYINGS else "nse"


def study_market(market: str, timeframe: str) -> str:
    """``mcx`` / ``nse_futures`` (NSE on 1H or 4H) / ``cash`` (NSE daily or weekly): picks the universe and costs."""
    if market == "mcx":
        return "mcx"
    return "cash" if timeframe in ("day", "week") else "nse_futures"


def resample_monthly(rows: list[dict]) -> list[dict]:
    """Daily bars grouped by calendar month (ts = the 1st), the higher timeframe of weekly charts."""
    months: dict[str, dict] = {}
    for r in rows:
        key = r["ts"][:7]
        m = months.get(key)
        if m is None:
            months[key] = {"ts": f"{key}-01T00:00:00", "open": r["open"], "high": r["high"], "low": r["low"],
                           "close": r["close"], "volume": r.get("volume") or 0}
        else:
            m["high"] = max(m["high"], r["high"])
            m["low"] = min(m["low"], r["low"])
            m["close"] = r["close"]
            m["volume"] += r.get("volume") or 0
    return [months[k] for k in sorted(months)]


def _exchange(symbol: str) -> str:
    from tradingagents.utils.market_calendar import MCX, NSE
    return MCX if market_of(symbol) == "mcx" else NSE


def raw_series(symbol: str) -> tuple[list[dict], list[dict]]:
    """(hourly, daily) stored bars. MCX: back-adjusted 1H history over rolls + the continuous daily
    series; NSE stocks / indices: spot bars."""
    from backend.marketdata.candles import get_candles
    from backend.marketdata.instruments import active_future, spot_instrument
    if market_of(symbol) == "mcx":
        from backend.marketdata.stitch import stitched_hourly
        from backend.research.data import daily_bars
        fut = active_future(symbol, segment="MCX-FUT")
        hourly = stitched_hourly(symbol, fut, limit=8000, max_contracts=8) if fut else []
        return hourly, daily_bars(symbol)
    spot = spot_instrument(symbol)
    if not spot:
        return [], []
    tok = spot["instrument_token"]
    return get_candles(tok, "60minute", limit=8000), get_candles(tok, "day", limit=4000)


def series(symbol: str, timeframe: str, raw: tuple[list[dict], list[dict]] | None = None) -> dict:
    """``bars`` on the timeframe, ``htf`` (1H → 4H, 4H → day, day → week, week → month) and ``daily``
    (context for intraday timeframes, None for day and week)."""
    from backend.marketdata.candles import resample_hours, resample_weekly
    hourly, daily = raw or raw_series(symbol)
    if timeframe == "1h":
        return {"bars": hourly, "htf": resample_hours(hourly, _exchange(symbol), 4), "daily": daily,
                "htf_is_daily": False}
    if timeframe == "4h":
        return {"bars": resample_hours(hourly, _exchange(symbol), 4), "htf": daily, "daily": daily,
                "htf_is_daily": True}
    if timeframe == "week":
        return {"bars": resample_weekly(daily), "htf": resample_monthly(daily), "daily": None, "htf_is_daily": False}
    return {"bars": daily, "htf": resample_weekly(daily), "daily": None, "htf_is_daily": False}


def snap(bars: list[dict], timeframe: str, entry_date: str, entry_time: str | None,
         entry_price: float | None) -> dict:
    """The stored bar a mark points at. Intraday with a time: the bars within ``snap.search_bars`` of it,
    the one whose range holds the price first; without a time: the day's bar whose range holds the price
    (nearest close otherwise). ``ok`` False when nothing fits; ``flag`` when the price is far off."""
    cfg = settings()["snap"]
    if timeframe == "week":     # weekly bars are dated Monday: the week holding the entry date
        day = [i for i, b in enumerate(bars) if b["ts"][:10] <= entry_date][-1:]
        if day and (datetime.fromisoformat(entry_date) - datetime.fromisoformat(bars[day[0]]["ts"][:10])).days > 6:
            day = []
    else:
        day = [i for i, b in enumerate(bars) if b["ts"][:10] == entry_date]
    if not day:
        return {"ok": False, "note": f"no stored {timeframe} bar on {entry_date}"}
    cands = day
    if timeframe not in ("day", "week") and entry_time:
        try:
            target = datetime.fromisoformat(f"{entry_date}T{entry_time[:5]}")
        except ValueError:
            target = None
        if target:
            nearest = min(day, key=lambda i: abs((datetime.fromisoformat(bars[i]["ts"][:19]) - target).total_seconds()))
            span = int(cfg.get("search_bars", 3))
            cands = [i for i in day if abs(i - nearest) <= span]
            cands.sort(key=lambda i: abs(i - nearest))

    def gap(i: int) -> float:
        b = bars[i]
        if entry_price is None or b["low"] <= entry_price <= b["high"]:
            return 0.0
        return min(abs(entry_price - b["low"]), abs(entry_price - b["high"]))

    if entry_price is not None:
        inside = [i for i in cands if gap(i) == 0.0]
        pick = inside[0] if inside else min(cands, key=lambda i: (gap(i), abs(bars[i]["close"] - entry_price)))
    else:
        pick = cands[0] if timeframe not in ("day", "week") and entry_time else cands[-1]
    bar = bars[pick]
    note = f"matched the {timeframe} bar {bar['ts'][:16]}"
    flag = False
    if entry_price is not None and gap(pick) > 0:
        pct = 100 * gap(pick) / entry_price
        note += f"; your price {entry_price:g} is {pct:.1f}% outside that bar ({bar['low']:g}–{bar['high']:g})"
        if pct > float(cfg.get("max_price_gap_pct", 3.0)):
            flag = True
            note += " — check the symbol and contract (chart prices can differ from Kite's series)"
    return {"ok": True, "index": pick, "bar_ts": bar["ts"], "close": bar["close"], "note": note, "flag": flag}
