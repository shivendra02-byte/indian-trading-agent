"""Sector and size indices for the sector-leaders cash book (asked 9 Dec 2026).

Every stock in the cash universe gets a **sector index** from the ``Industry`` column of the
stored NIFTY 500 list (NSE's industry classification), mapped to an NSE index by
``instruments.sector_leaders.sectors`` in config/decision_engine.yaml (industry → index names to
try, first one found in the Kite instrument master wins). NIFTY Midcap 100 / Smallcap 100 are
**size gates**: a stock on one of their member lists also needs that index trending.

* ``index_row(name)`` — the Kite ``INDICES`` row of an index (case-insensitive tradingsymbol).
  The morning instrument refresh keeps every NSE index row, so new names only need the YAML.
* ``resolve()`` — industry → resolved index, and the names that were not found (shown on the page
  so a wrong Kite name can be fixed in the YAML).
* ``refresh_size_lists()`` / ``import_size_list()`` — the Midcap 100 / Smallcap 100 member lists
  (NSE CSVs, re-downloaded every ``refresh_days``; an uploaded copy works the same way), stored in
  ``index_constituents`` next to the NIFTY 500.
* ``stock_map()`` — symbol → {industry, sector_index, size_indices}.
* ``index_tokens()`` — tokens whose daily bars the sync plan and the history download fetch.
"""

from __future__ import annotations

from datetime import date
from typing import Callable

from backend.db import get_db

SIZE_DEFAULTS = [
    {"index": "NIFTY MIDCAP 100", "min_symbols": 90, "urls": [
        "https://nsearchives.nseindia.com/content/indices/ind_niftymidcap100list.csv",
        "https://niftyindices.com/IndexConstituent/ind_niftymidcap100list.csv"]},
    {"index": "NIFTY SMLCAP 100", "min_symbols": 90, "urls": [
        "https://nsearchives.nseindia.com/content/indices/ind_niftysmallcap100list.csv",
        "https://niftyindices.com/IndexConstituent/ind_niftysmallcap100list.csv"]},
]


def _cfg() -> dict:
    from backend.decision.config import instrument_or_live
    try:
        x = instrument_or_live("sector_leaders").model_extra or {}
    except Exception:   # no block in this rule set and none live
        x = {}
    return {"sectors": x.get("sectors") or {}, "size_gates": x.get("size_gates") or SIZE_DEFAULTS,
            "refresh_days": int(x.get("list_refresh_days", 28))}


def index_row(name: str) -> dict | None:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM instruments WHERE segment = 'INDICES' AND exchange = 'NSE' "
                           "AND UPPER(tradingsymbol) = ? LIMIT 1", (name.strip().upper(),)).fetchone()
    return dict(row) if row else None


def available_index_names() -> list[str]:
    with get_db() as conn:
        return [r["tradingsymbol"] for r in conn.execute(
            "SELECT tradingsymbol FROM instruments WHERE segment = 'INDICES' AND exchange = 'NSE' "
            "ORDER BY tradingsymbol")]


def resolve() -> dict:
    """{"industries": {industry: {"index", "token"} | None}, "size": {index: token | None},
    "missing": [names not in the instrument master]}"""
    cfg = _cfg()
    industries, missing, cache = {}, [], {}

    def find(name: str):
        if name not in cache:
            cache[name] = index_row(name)
        return cache[name]

    for industry, names in cfg["sectors"].items():
        names = [names] if isinstance(names, str) else list(names)
        hit = None
        for name in names:
            row = find(name)
            if row:
                hit = {"index": row["tradingsymbol"], "token": row["instrument_token"]}
                break
            missing.append(name)
        industries[industry] = hit
    size = {}
    for gate in cfg["size_gates"]:
        row = find(gate["index"])
        size[gate["index"]] = row["instrument_token"] if row else None
        if not row:
            missing.append(gate["index"])
    return {"industries": industries, "size": size, "missing": sorted(set(missing))}


def index_tokens() -> list[tuple[str, int]]:
    r = resolve()
    out = {hit["index"]: hit["token"] for hit in r["industries"].values() if hit}
    out.update({name: tok for name, tok in r["size"].items() if tok})
    return sorted(out.items())


# --- Midcap 100 / Smallcap 100 member lists -----------------------------------------------------

def _store(index: str, rows: list[dict], today: date) -> None:
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM index_constituents WHERE index_name = ?", (index,))
        conn.executemany(
            "INSERT OR REPLACE INTO index_constituents (index_name, symbol, company, industry, series, isin, "
            "refreshed_on) VALUES (?,?,?,?,?,?,?)",
            [(index, r["symbol"], r["company"], r["industry"], r["series"], r["isin"], today.isoformat())
             for r in rows])


def list_status(index: str) -> dict:
    from backend.marketdata.cash_universe import ensure_tables
    ensure_tables()
    with get_db() as conn:
        row = conn.execute("SELECT COUNT(*) AS n, MAX(refreshed_on) AS d FROM index_constituents "
                           "WHERE index_name = ?", (index,)).fetchone()
    return {"index": index, "symbols": row["n"], "refreshed_on": row["d"]}


def refresh_size_lists(fetch: Callable[[str], str] | None = None, force: bool = False,
                       today: date | None = None) -> dict:
    """Download each size gate's member list when the stored one is older than ``refresh_days``."""
    from backend.marketdata.cash_universe import _download, ensure_tables, parse_index_csv
    ensure_tables()
    cfg = _cfg()
    today = today or date.today()
    out = {}
    for gate in cfg["size_gates"]:
        index, need = gate["index"], int(gate.get("min_symbols", 90))
        st = list_status(index)
        if not force and st["refreshed_on"] and st["symbols"] >= need and \
                (today - date.fromisoformat(st["refreshed_on"])).days < cfg["refresh_days"]:
            out[index] = {"status": "fresh", **st}
            continue
        errors = []
        for url in gate.get("urls") or []:
            try:
                rows = parse_index_csv((fetch or _download)(url))
            except Exception as exc:   # network: try the next URL, keep the old list
                errors.append(f"{url.split('/')[2]}: {type(exc).__name__}")
                continue
            if len(rows) < need:
                errors.append(f"{url.split('/')[2]}: only {len(rows)} symbols")
                continue
            _store(index, rows, today)
            out[index] = {"status": "ok", "source": url, **list_status(index)}
            break
        else:
            out[index] = {"status": "error", "errors": errors, **st}
    return out


def import_size_list(index: str, text: str, today: date | None = None) -> dict:
    """Store an uploaded member list (NSE blocks some cloud servers)."""
    from backend.marketdata.cash_universe import ensure_tables, parse_index_csv
    ensure_tables()
    gate = next((g for g in _cfg()["size_gates"] if g["index"].upper() == index.strip().upper()), None)
    if not gate:
        raise ValueError(f"{index} is not a size gate in the config")
    rows = parse_index_csv(text)
    if len(rows) < int(gate.get("min_symbols", 90)):
        raise ValueError(f"only {len(rows)} symbols in the file; expected the {gate['index']} list")
    _store(gate["index"], rows, today or date.today())
    return {"status": "ok", "source": "upload", **list_status(gate["index"])}


def stock_map() -> dict[str, dict]:
    """symbol → {industry, sector_index, sector_token, size_indices: [names]} for the NIFTY 500."""
    from backend.marketdata.cash_universe import INDEX, ensure_tables
    ensure_tables()
    r = resolve()
    gates = [g["index"] for g in _cfg()["size_gates"]]
    with get_db() as conn:
        industry = {row["symbol"]: row["industry"] for row in conn.execute(
            "SELECT symbol, industry FROM index_constituents WHERE index_name = ?", (INDEX,))}
        members: dict[str, list[str]] = {}
        for g in gates:
            for row in conn.execute("SELECT symbol FROM index_constituents WHERE index_name = ?", (g,)):
                members.setdefault(row["symbol"], []).append(g)
    out = {}
    for sym, ind in industry.items():
        hit = r["industries"].get(ind or "")
        out[sym] = {"industry": ind, "sector_index": hit["index"] if hit else None,
                    "sector_token": hit["token"] if hit else None, "size_indices": members.get(sym, [])}
    return out
