"""Read-only access to the app's database. No other module here touches it."""

from __future__ import annotations

import json
import sqlite3
from bisect import bisect_right
from pathlib import Path
from urllib.parse import quote

from backend.marketdata.instruments import INDEX_SPOT_SYMBOLS
from backend.marketdata.stitch import join

JSON_FIELDS = ("extra", "soft_checks", "legs")


class Reader:
    def __init__(self, path: str | Path):
        path = Path(path).resolve()
        if not path.exists():
            raise FileNotFoundError(f"no database at {path}")
        # mode=ro: SQLite itself refuses every write on this connection
        self.conn = sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA query_only = ON")
        self._bars: dict[tuple[int, str], tuple[list[str], list[dict]]] = {}
        self._spot: dict[str, int | None] = {}
        self._contracts: dict[int, dict | None] = {}

    def close(self) -> None:
        self.conn.close()

    def has(self, table: str) -> bool:
        return self.conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone() is not None

    def rows(self, sql: str, args: tuple = ()) -> list[dict]:
        out = []
        for r in self.conn.execute(sql, args):
            d = dict(r)
            for f in JSON_FIELDS:
                if isinstance(d.get(f), str):
                    try:
                        d[f] = json.loads(d[f])
                    except ValueError:
                        d[f] = None
            out.append(d)
        return out

    def bars(self, token: int, interval: str, until: str, limit: int, inclusive: bool = True) -> list[dict]:
        """The last ``limit`` stored bars whose start is up to ``until`` (or before it)."""
        key = (int(token), interval)
        if key not in self._bars:
            rows = [dict(r) for r in self.conn.execute(
                "SELECT ts, open, high, low, close, volume, oi FROM candles WHERE instrument_token = ? AND interval = ? "
                "ORDER BY ts", key)]
            self._bars[key] = ([r["ts"] for r in rows], rows)
        starts, rows = self._bars[key]
        if inclusive:
            i = bisect_right(starts, until)
        else:
            from bisect import bisect_left
            i = bisect_left(starts, until)
        return rows[max(0, i - limit):i]

    def spot_token(self, name: str) -> int | None:
        if name not in self._spot:
            r = self.conn.execute("SELECT instrument_token FROM instruments WHERE segment = ? AND tradingsymbol = ?",
                                  ("INDICES" if name in INDEX_SPOT_SYMBOLS else "NSE", INDEX_SPOT_SYMBOLS.get(name, name))).fetchone()
            self._spot[name] = int(r[0]) if r else None
        return self._spot[name]

    def _contract(self, token: int) -> dict | None:
        if token not in self._contracts:
            r = None
            for table in ("mcx_contracts", "instruments"):
                if self.has(table) and (r := self.conn.execute(
                        f"SELECT name, tradingsymbol, expiry FROM {table} WHERE instrument_token = ?", (token,)).fetchone()):
                    break
            self._contracts[token] = dict(r) if r else None
        return self._contracts[token]

    def mcx_hourly(self, token: int, before: str, limit: int = 1300, older: int = 3) -> list[dict]:
        """The contract's 1H bars that started before ``before``, earlier contracts joined in front exactly as
        ``marketdata.stitch.stitched_hourly`` does, but blind to every later bar."""
        bars = self.bars(token, "60minute", before, limit, inclusive=False)
        c = self._contract(token)
        if len(bars) >= limit or not c or not c.get("expiry"):
            return bars
        found: dict[int, str] = {}
        for table in ("mcx_contracts", "instruments"):
            if self.has(table):
                for r in self.conn.execute(f"SELECT instrument_token, tradingsymbol, expiry FROM {table} WHERE name = ? AND "
                                           f"expiry < ?{' AND segment = ' + chr(39) + 'MCX-FUT' + chr(39) if table == 'instruments' else ''}",
                                           (c["name"], c["expiry"])):
                    found.setdefault(int(r["instrument_token"]), r["expiry"])
        for old, _ in sorted(found.items(), key=lambda x: x[1], reverse=True)[:older]:
            joined, shift = join(bars, self.bars(old, "60minute", before, limit, inclusive=False))
            if shift is None:
                break
            bars = joined
            if len(bars) >= limit:
                break
        return bars[-limit:]
