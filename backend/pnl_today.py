"""Today's P&L: your own futures trades + the system's paper trades (asked 24 Nov 2026).

Two books, each split into realised (ended today) and unrealised (still open):

* **Yours**: (a) My futures trades (``my_trades``): closed today at your exit price; a stop or
  target hit today but not yet closed by you, at the hit price ("awaiting your exit"); open trades
  at the last close of the bars they trail on. (b) Journal trades you marked **Taken** (asked 24
  Nov 2026): your fill → your exit, with the lots the rules sized (no charges); counted on the day
  the rules' version of the trade ended, or as open at the last close until you enter your exit.
* **System paper trades**: journal records you were alerted on — AI-approved, or sent as
  "rules only" (AI review failed or over budget; ``panel.was_alerted``) — closed today with ₹
  after charges, open at the last close the tracker saw; plus approved option spreads closed
  today or open at the last evening value. Shadow strategies are never alerted. Live trend books
  (EWMA 20/250, 17 Dec 2026) count in ₹ at 1% risk, open ones at the last completed hourly bar.

The overall total counts a trade you took once (your numbers), not again as a paper trade.

Open futures/MCX/cash trades use the live last price from the Kite WebSocket feed when it is
fresh (``live: true`` on the row; asked 24 Nov 2026), else the last bar close. The live price only
changes the open P&L shown — trades still end on completed bars.

**Today's change** (29 Dec 2026): the P&L above counts from the entry, also for a trade opened days ago. ``day_pnl``
on every row and total is what moved today only: from the previous session's close (from the entry for a trade opened
today) to the latest price or the exit. No price from today yet, or no stored close for the previous session = None,
counted in ``day_missing``; never guessed.

Nothing is stored: the numbers are read from the tables the trackers keep current, so the card
changes as soon as a tracker marks a trade ended (after each bar sync for futures/MCX, the daily
close for cash swing, the evening option files for spreads).
"""

from __future__ import annotations

import threading
import time
from datetime import date, datetime

from backend.db import get_db

from backend.journal.tracker import CASH_SEGMENTS

SEGMENT_LABELS = {"stock_futures": "Stock futures", "index_futures": "Index futures", "mcx": "MCX",
                  "cash_swing": "Cash swing", "cup_handle": "Cup & handle", "wolfe": "Wolfe wave",
                  "cash_reversal": "Cash reversal", "vcp": "VCP", "high52": "52-week high",
                  "winner_dip": "Dip in a winner", "lowvol_mom": "Low-vol momentum", "sector_leaders": "Sector leaders", "triangle": "Triangles",
                  "nifty_options": "NIFTY options", "option_spreads": "Option spreads"}


def _table_exists(conn, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone() is not None


_QUOTES: dict[int, tuple[float, float]] = {}     # token → (last price, epoch) from the Kite LTP fallback
_QUOTE_LOCK = threading.Lock()


def _live(token) -> tuple[float, str] | None:
    """(live price, time) from the Kite WebSocket feed when fresh (backend/marketdata/live.py), else
    from the LTP fallback (``prefetch_quotes``) while it is fresh."""
    from backend.marketdata.live import feed, settings as live_settings
    got = feed.price(token)
    if not got and token is not None:
        with _QUOTE_LOCK:
            got = _QUOTES.get(int(token))
        try:
            ttl = live_settings().quote_cache_seconds
        except Exception:
            ttl = 30
        if got and time.time() - got[1] > ttl:
            got = None
    return (got[0], datetime.fromtimestamp(got[1]).isoformat(timespec="seconds")) if got else None


def prefetch_quotes(client=None) -> dict:
    """8 Dec 2026 (a My futures trade sat on yesterday's 15:15 close all morning): when the WebSocket
    feed has no fresh price for an open trade whose exchange is open, ask Kite once for the last
    traded prices of those contracts (``kite.ltp``) and reuse them for ``quote_cache_seconds``.
    Display only — like the feed, it never fills, moves or closes a trade."""
    from backend.brokers.kite import get_authenticated_client, get_kite_status
    from backend.marketdata.live import _open_exchanges, feed, settings as live_settings, wanted_contracts
    try:
        cfg = live_settings()
        if not cfg.quote_fallback:
            return {"status": "off"}
        ttl = cfg.quote_cache_seconds
    except Exception:
        ttl = 30
    contracts = wanted_contracts()
    if not contracts:
        return {"status": "no open trades"}
    open_ex = _open_exchanges(contracts)
    from backend.marketdata.live import CALENDAR_EXCHANGE
    now = time.time()
    with _QUOTE_LOCK:
        need = [t for t, ex in contracts.items()
                if CALENDAR_EXCHANGE.get((ex or "").upper()) in open_ex and not feed.price(t)
                and not (t in _QUOTES and now - _QUOTES[t][1] <= ttl)]
    if not need:
        return {"status": "ok", "fetched": 0}
    if not get_kite_status().get("connected_today"):
        return {"status": "skipped", "reason": "Kite not logged in today"}
    try:
        kite = client or get_authenticated_client()
        data = kite.ltp(*[str(t) for t in need]) or {}
    except Exception as exc:
        return {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:200]}
    got = 0
    with _QUOTE_LOCK:
        for key, row in data.items():
            token, price = (row or {}).get("instrument_token") or key, (row or {}).get("last_price")
            try:
                token = int(token)
            except (TypeError, ValueError):
                continue
            if price:
                _QUOTES[token] = (float(price), now)
                got += 1
    return {"status": "ok", "fetched": got}


def stale_notice(today: date) -> str | None:
    """Why open trades may show an old price (shown on the Today card)."""
    from backend.brokers.kite import get_kite_status
    from backend.system_state import is_paused
    try:
        from tradingagents.utils.market_calendar import is_exchange_open
        market_open = is_exchange_open("NSE") or is_exchange_open("MCX")
    except Exception:
        market_open = False
    if is_paused():
        return "System paused: bars, trailing stops and prices are not updating until you resume."
    try:
        logged_in = bool(get_kite_status().get("connected_today"))
    except Exception:
        logged_in = False
    if not logged_in and market_open:
        return ("Kite is not logged in today: no new bars, trailing stops or live prices. Log in to Kite and the "
                "trades catch up on the next bar.")
    return None


def _r(x) -> float | None:
    return None if x is None else round(float(x), 2)


def _stop_fields(direction: str, entry: float | None, initial: float | None, level: float | None,
                 state: str | None) -> dict:
    """The current (trailing) stop of an open trade (asked 11 Dec 2026: "also include TSL"):
    ``stop``, ``stop_state`` (initial / breakeven / trailing) and ``stop_locked_r`` — the R the stop
    locks in from the entry (negative while it is still below a long's entry)."""
    if level is None:
        return {}
    out = {"stop": round(float(level), 2), "stop_state": state or "initial"}
    if entry is not None and initial is not None and abs(entry - initial) > 1e-9:
        s = 1 if direction == "long" else -1
        out["stop_locked_r"] = round(s * (float(level) - entry) / abs(entry - initial), 2)
    return out


def _journal_stop(rec: dict, entry: float | None) -> dict:
    now = (rec.get("extra") or {}).get("stop_now") or {}
    level = now.get("level") if now.get("level") is not None else rec.get("stop")
    return _stop_fields(rec["direction"], entry, rec.get("stop"), level, now.get("state") or "initial")


def _day(token, since, per_point: float | None, charges: bool = False) -> dict:
    """What ``_add_day_change`` needs: ``per_point`` = ₹ per one-point rise (negative for a short), ``since`` = the
    entry time. ``charges``: a closed row's ₹ is after charges that were not in it while it was open."""
    return {"_day": {"token": token, "since": str(since or "")[:10], "per_point": per_point, "charges": charges}}


def _last_session(today: date) -> str:
    from tradingagents.utils.market_calendar import previous_trading_day
    return previous_trading_day(today).isoformat()


def previous_close(token, today: date) -> float | None:
    """The close of the last session before ``today``; None when that session's bars aren't stored."""
    if token is None:
        return None
    best = None
    with get_db() as conn:
        if not _table_exists(conn, "candles"):
            return None
        for interval in ("day", "60minute", "10minute"):      # the daily bar wins when both end on the same day
            got = conn.execute("SELECT substr(ts, 1, 10), close FROM candles WHERE instrument_token = ? AND interval = ? AND ts < ? "
                               "ORDER BY ts DESC LIMIT 1", (int(token), interval, today.isoformat())).fetchone()
            if got and (best is None or got[0] > best[0]):
                best = (got[0], got[1])
    return float(best[1]) if best and best[0] >= _last_session(today) else None


def _bar_today(token, today: date) -> bool:
    if token is None:
        return False
    with get_db() as conn:
        return _table_exists(conn, "candles") and any(
            conn.execute("SELECT 1 FROM candles WHERE instrument_token = ? AND interval = ? AND ts >= ? LIMIT 1",
                         (int(token), interval, today.isoformat())).fetchone() for interval in ("60minute", "10minute", "day"))


def _token_of(name: str | None, exchange: str | None = None) -> int | None:
    """Instrument token of a contract or share, also of an MCX contract that has expired."""
    if not name:
        return None
    with get_db() as conn:
        for table in ("instruments", "mcx_contracts"):
            if not _table_exists(conn, table) or (exchange and table != "instruments"):
                continue
            got = conn.execute(f"SELECT instrument_token FROM {table} WHERE tradingsymbol = ?" + (" AND exchange = ?" if exchange else ""),
                               (name, exchange) if exchange else (name,)).fetchone()
            if got:
                return int(got[0])
    return None


def _previous_leg_prices(symbol: str, legs: list[dict], expiry: str | None, today: date) -> dict | None:
    """(expiry, strike, type) → closing price of every leg in the previous session's option file, or None."""
    from backend.options import store
    from backend.options.spreads import _prices
    day, out = _last_session(today), {}
    for exp in {leg.get("expiry") or expiry for leg in legs}:
        prices = _prices(store.chain(symbol, day, exp))
        out.update({(exp, *k): v for k, v in prices.items()})
    keys = [(leg.get("expiry") or expiry, leg["strike"], leg["type"]) for leg in legs]
    return {k: out[k] for k in keys} if all(out.get(k) is not None for k in keys) else None


def _add_day_change(rows: list[dict], today: date) -> None:
    """Set ``day_pnl`` on every row. An open row without a price from today has none."""
    for row in rows:
        d = row.pop("_day", None) or {}
        row["day_pnl"] = None
        if row["state"] == "pending" or row["pnl"] is None or row["stale"]:
            continue
        if d.get("since") == today.isoformat():
            row["day_pnl"] = row["pnl"]
        elif "previous_pnl" in d:                                   # an option position, valued at yesterday's closing prices
            row["day_pnl"] = _r(row["pnl"] - d["previous_pnl"]) if d["previous_pnl"] is not None else None
        elif d.get("per_point") and row["price"] is not None:
            if row["state"] == "open" and not row.get("live") and not _bar_today(d["token"], today):
                continue                    # the tracker ran today, but on yesterday's bars
            before = previous_close(d["token"], today)
            if before is not None:
                fees = row["pnl"] - d["per_point"] * (row["price"] - row["entry"]) if d["charges"] else 0
                row["day_pnl"] = _r(d["per_point"] * (row["price"] - before) + fees)


def my_trade_rows(today: date) -> list[dict]:
    from backend import my_trades
    my_trades.ensure_table()
    iso = today.isoformat()
    out = []
    for t in my_trades.list_trades(limit=1000):
        base = {"book": "mine", "id": t["id"], "name": t["contract"], "segment": "My futures",
                "direction": t["direction"], "lots": t["lots"], "entry": t["entry_price"],
                **_day(t["instrument_token"], t["entry_time"], (1 if t["direction"] == "long" else -1) * t["lots"] * t["point_value"])}
        if t["status"] == "closed" and (t["exit_time"] or "")[:10] == iso:
            out.append({**base, "state": "closed", "at": t["exit_time"], "price": t["exit_price"],
                        "r": _r(t["realised_r"]), "pnl": _r(t["realised_pnl"])})
        elif t["status"] in ("stop_hit", "target_hit") and (t["hit_time"] or "")[:10] == iso:
            out.append({**base, "state": "awaiting_exit", "at": t["hit_time"], "price": t["hit_price"],
                        "r": _r(t["open_r"]), "pnl": _r(t["open_pnl"]),
                        "note": f"{t['status'].replace('_', ' ')} — enter your exit price on My trades"})
        elif t["status"] == "open":
            base.update(_stop_fields(t["direction"], t["entry_price"], t["initial_stop"],
                                     t.get("current_stop") if t.get("current_stop") is not None else t["initial_stop"],
                                     t.get("stop_stage")))
            live = _live(t["instrument_token"])
            if live:
                s = 1 if t["direction"] == "long" else -1
                risk = abs(t["entry_price"] - t["initial_stop"])
                move = s * (live[0] - t["entry_price"])
                out.append({**base, "state": "open", "at": live[1], "price": live[0], "live": True,
                            "r": _r(move / risk) if risk else None, "pnl": _r(move * t["lots"] * t["point_value"])})
                continue
            out.append({**base, "state": "open", "at": t["last_bar_ts"], "price": t["last_close"],
                        "r": _r(t["open_r"]), "pnl": _r(t["open_pnl"]),
                        "note": None if t["last_close"] is not None else (t.get("data_note") or "no bars yet")})
    return out


def taken_rows(today: date) -> list[dict]:
    """Journal trades you marked Taken, with your fill and exit."""
    from backend.journal.store import list_records
    iso = today.isoformat()
    out = []
    # 10 Dec 2026: a trade marked Taken without your fill price (SWIGGY ORB, 9 Dec) used to drop out of
    # "Your trades" while the total also left it out of the system book, so it counted nowhere.
    # Without your fill the rules' fill is used, and the row says so.
    recs = list_records("user_action = 'taken' AND (user_fill_price IS NOT NULL OR fill_price IS NOT NULL) AND "
                        "(track_status = 'open' OR (track_status = 'closed' AND substr(exit_ts, 1, 10) = ?))",
                        (iso,), limit=1000)
    for rec in recs:
        s = 1 if rec["direction"] == "long" else -1
        risk = abs(rec["entry"] - rec["stop"])
        own_fill = rec.get("user_fill_price") is not None
        fill, exit_price = (rec["user_fill_price"] if own_fill else rec["fill_price"]), rec.get("user_exit_price")
        qty, per_point = _qty(rec)
        qty = rec.get("user_qty") or qty
        base = {"qty": qty, "own_qty": bool(rec.get("user_qty")),
                "qty_unit": "shares" if rec["segment"] in CASH_SEGMENTS else "lots",
                "held": (rec.get("fill_ts"), rec.get("exit_ts")), "own_fill": own_fill, "book": "mine", "id": rec["id"], "journal_id": rec["id"], "name": rec["symbol"],
                "direction": rec["direction"],
                "segment": f"{SEGMENT_LABELS.get(rec['segment'], rec['segment'])} (journal)", "setup": rec["setup"],
                "entry": fill, **_day(rec.get("instrument_token"), rec.get("fill_ts") or rec["signal_ts"], s * qty * per_point),
                **({} if own_fill else {"fill_note": "your fill not entered: the rules' fill is used"})}
        if exit_price:
            out.append({**base, "state": "closed", "at": rec.get("exit_ts"), "price": exit_price,
                        "r": _r(s * (exit_price - fill) / risk) if risk else None,
                        "pnl": _r(s * (exit_price - fill) * qty * per_point), "note": rec.get("user_note")})
            continue
        last = ((rec.get("extra") or {}).get("stop_now") or {}).get("last_close")
        if rec["track_status"] == "closed":
            out.append({**base, "state": "awaiting_exit", "at": rec.get("exit_ts"), "price": rec.get("exit_price"),
                        "r": _r(s * (rec["exit_price"] - fill) / risk) if risk and rec.get("exit_price") else None,
                        "pnl": _r(s * (rec["exit_price"] - fill) * qty * per_point) if rec.get("exit_price") else None,
                        "note": f"rules exit ({rec.get('exit_reason') or 'closed'}) — enter your exit on the Trade Journal"})
        else:
            base.update(_journal_stop(rec, fill))
            live = _live(rec.get("instrument_token"))
            at = ((rec.get("extra") or {}).get("stop_now") or {}).get("at")
            if live:
                last, at = live
            out.append({**base, "state": "open", "at": at, "live": bool(live),
                        "price": last, "r": _r(s * (last - fill) / risk) if risk and last is not None else None,
                        "pnl": _r(s * (last - fill) * qty * per_point) if last is not None else None,
                        "note": None if last is not None else "no bars yet"})
        if base.get("fill_note"):
            out[-1]["note"] = "; ".join(x for x in (base["fill_note"], out[-1].get("note")) if x)
    return _mark_same_buy(out)


def _mark_same_buy(rows: list[dict]) -> list[dict]:
    """One purchase counts once (24 Dec 2026: HONASA was picked by dip in a winner and sector leaders,
    both marked Taken, and its P&L was added twice). Cash rows of the same stock and side from different
    books, held at the same time, are one buy unless you entered your shares on both. The row with your
    own numbers is kept; the others get ``duplicate_of`` and stay out of the totals."""
    kept: list[dict] = []
    for row in sorted(rows, key=lambda x: (not x["own_qty"], x["state"] != "closed", not x["own_fill"], x["id"])):
        same = next((k for k in kept if row["qty_unit"] == k["qty_unit"] == "shares" and k["name"] == row["name"]
                     and k["direction"] == row["direction"] and k["segment"] != row["segment"]
                     and not (k["own_qty"] and row["own_qty"]) and _overlap(k["held"], row["held"])), None)
        if same:
            row["duplicate_of"] = same["segment"].removesuffix(" (journal)")
        else:
            kept.append(row)
    for row in rows:
        del row["held"], row["own_fill"]
    return rows


def _overlap(a: tuple, b: tuple) -> bool:
    """Were the two (fill, exit) periods ever open together? An unknown time counts as yes."""
    def ends_before(x, y):
        return bool(x[1] and y[0]) and str(x[1]) < str(y[0])
    return not ends_before(a, b) and not ends_before(b, a)


def _qty(rec: dict) -> tuple[float, float]:
    """(quantity, ₹ per point) the rules sized the trade with."""
    from backend.journal.tracker import _size
    fill = rec.get("fill_price") or rec["entry"]
    risk = abs(fill - rec["stop"])
    if rec.get("qty"):
        per_point = 1.0 if rec["segment"] in CASH_SEGMENTS else \
            float((rec.get("extra") or {}).get("value_per_point") or 1)
        return rec["qty"], per_point
    return _size(rec, fill, risk) if risk else (0, 1.0)


def _journal_open_pnl(rec: dict, live: float | None = None) -> tuple[float | None, float | None, float | None]:
    """(R, ₹, price) for an open approved record: the live price when given, else the tracker's
    last close (stop_now)."""
    from backend.journal.tracker import _size
    now = (rec.get("extra") or {}).get("stop_now") or {}
    last, fill = (live if live is not None else now.get("last_close")), rec.get("fill_price")
    if last is None or fill is None:
        return None, None, last
    s = 1 if rec["direction"] == "long" else -1
    risk = s * (fill - rec["stop"])
    if risk <= 0:
        return None, None, last
    qty, per_point = _size(rec, fill, risk)
    return s * (last - fill) / risk, s * (last - fill) * qty * per_point, last


def system_rows(today: date) -> list[dict]:
    from backend.journal.store import list_records
    iso = today.isoformat()
    out = []
    from backend.journal.panel import was_alerted
    recs = list_records("decision IN ('approved', 'shortlisted') AND (track_status IN ('pending', 'open') OR "
                        "(track_status = 'closed' AND substr(exit_ts, 1, 10) = ?))", (iso,), limit=1000)
    for rec in recs:
        if not was_alerted(rec):
            continue
        base = {"book": "system", "id": rec["id"], "name": rec["symbol"], "direction": rec["direction"],
                "segment": SEGMENT_LABELS.get(rec["segment"], rec["segment"]), "setup": rec["setup"],
                "entry": rec.get("fill_price") or rec["entry"],
                "alert": "AI approved" if rec["decision"] == "approved" else "rules only",
                "taken": rec.get("user_action") == "taken"}
        if rec["track_status"] != "pending":
            qty, per_point = _qty(rec if rec["track_status"] == "closed" else {**rec, "qty": None})     # as the ₹ of each is worked out
            base.update(_day(rec.get("instrument_token"), rec.get("fill_ts") or rec["signal_ts"],
                             (1 if rec["direction"] == "long" else -1) * qty * per_point, charges=rec["track_status"] == "closed"))
        if rec["track_status"] == "closed":
            out.append({**base, "state": "closed", "at": rec["exit_ts"], "price": rec["exit_price"],
                        "r": _r(rec["pnl_r"]), "pnl": _r(rec["pnl_rupees"]), "note": rec.get("exit_reason")})
        elif rec["track_status"] == "open":
            live = _live(rec.get("instrument_token"))
            r, pnl, last = _journal_open_pnl(rec, live[0] if live else None)
            out.append({**base, **_journal_stop(rec, rec.get("fill_price") or rec["entry"]), "state": "open", "live": bool(live),
                        "at": live[1] if live else ((rec.get("extra") or {}).get("stop_now") or {}).get("at"),
                        "price": last, "r": _r(r), "pnl": _r(pnl)})
        else:
            out.append({**base, "state": "pending", "at": rec.get("fill_until"), "price": rec["entry"],
                        "r": None, "pnl": None, "note": "waiting for the limit entry"})
    with get_db() as conn:
        has_spreads = _table_exists(conn, "option_spreads")
    if has_spreads:
        from backend.options.spreads import is_debit as spreads_is_debit, pnl as spread_pnl, \
            settings as spread_settings, spreads, value as spread_value, was_alerted as spread_alerted
        cfg = spread_settings()
        for sp in spreads():
            if not spread_alerted(sp):     # approved, or a rules-only alert went out (30 Nov 2026)
                continue
            base = {"book": "system", "id": sp["id"], "name": f"{sp['symbol']} {sp['strategy'].replace('_', ' ')}",
                    "alert": "AI approved" if sp["decision"] == "approved" else "rules only",
                    "segment": SEGMENT_LABELS["option_spreads"], "direction": "debit" if spreads_is_debit(sp["strategy"]) else "credit",
                    "entry": sp["credit"]}
            if sp["status"] == "open" or sp["exit_date"] == iso:
                old = None
                if sp["signal_date"] != iso:
                    prices = _previous_leg_prices(sp["symbol"], sp["legs"], sp["expiry"], today)
                    old = spread_value(sp["legs"], {k[1:]: v for k, v in prices.items()}, spreads_is_debit(sp["strategy"])) if prices else None
                base["_day"] = {"since": sp["signal_date"], "previous_pnl": spread_pnl(sp, old, cfg)["pnl_inr"] if old is not None else None}
            if sp["status"] == "closed" and sp["exit_date"] == iso:
                out.append({**base, "state": "closed", "at": sp["exit_date"], "price": sp["exit_value"],
                            "r": _r(sp["pnl_r"]), "pnl": _r(sp["pnl_inr"]), "note": sp.get("exit_reason")})
            elif sp["status"] == "open":
                p = spread_pnl(sp, sp["last_value"], cfg) if sp.get("last_value") is not None else {}
                out.append({**base, "state": "open", "at": sp.get("last_check_at") or sp["signal_date"], "price": sp.get("last_value"),
                            "r": _r(p.get("pnl_r")), "pnl": _r(p.get("pnl_inr"))})
    return out + trend_rows(today) + book_rows(today)


def trend_rows(today: date) -> list[dict]:
    """Live trend books (``research.live_book``): closed today, or open at the last price they saw."""
    from backend.research.config import one_r_rupees
    from backend.research.live_book import LABELS, all_trades, open_contracts
    out, contracts = [], open_contracts()
    for key, t in all_trades():
        x = t.get("extra") or {}
        base = {"book": "system", "id": t["id"], "name": t["symbol"], "segment": LABELS[key],
                "direction": t["direction"], "entry": t["entry_price"], "alert": "rules only",
                "r": _r(t["pnl_r"]), "pnl": _r(t["pnl_1r"]), "duplicate_of": t.get("duplicate_of")}
        if t["status"] == "open" or str(t["exit_date"])[:10] == today.isoformat():
            one = abs(t["entry_price"] - t["stop"]) if t["stop"] is not None else 0
            base.update(_day(_token_of(x.get("contract")), t["entry_date"],
                             (1 if t["direction"] == "long" else -1) * float(x.get("size_mult") or 1) * one_r_rupees() / one if one else None))
        if t["status"] == "open":
            level, initial = x.get("stop_now"), t["stop"]
            state = "trailing" if level is not None and abs(level - initial) > 0.005 else "initial"
            row = {**base, **_stop_fields(t["direction"], t["entry_price"], initial,
                                          level if level is not None else initial, state),
                   "state": "open", "at": x.get("last_date"), "price": x.get("last_close")}
            token = contracts.get(str(x.get("contract") or ""), (None,))[0]
            live = _live(token) if token is not None and today == date.today() else None
            risk = abs(t["entry_price"] - initial) if initial is not None else 0
            if live and risk and x.get("last_close") is not None and t["pnl_r"] is not None:
                # the book's own R (costs and contract changes included) moved on by the price change since its last bar
                move = (live[0] - x["last_close"]) * (1 if t["direction"] == "long" else -1)
                r = t["pnl_r"] + move / risk * float(x.get("size_mult") or 1)
                row.update(r=_r(r), pnl=_r(r * one_r_rupees()), price=live[0], at=live[1], live=True)
            out.append(row)
        elif str(t["exit_date"])[:10] == today.isoformat():
            out.append({**base, "state": "closed", "at": t.get("exit_ts") or t["exit_date"], "price": t["exit_price"],
                        "note": (t.get("exit_reason") or "").replace("_", " ")})
    return out


def book_rows(today: date) -> list[dict]:
    """Live strategies from the books (``books.live``): waiting for the open, open at the last checked price, or
    closed today. An option trade's price is what the whole position is worth, in points."""
    from backend.books.live import all_trades, label
    from backend.books.options import gross_points
    out = []
    for key, t in all_trades():
        x, plan = t["extra"], t["plan"]
        base = {"book": "system", "id": t["id"], "name": t["symbol"], "segment": label(key), "direction": t["direction"],
                "entry": t["entry_price"], "alert": "rules only", "r": _r(t["pnl_r"]), "pnl": _r(t["pnl_rupees"]),
                "duplicate_of": t["duplicate_of"]}
        if t["status"] == "open" or t["exit_date"] == today.isoformat():
            if plan.get("legs"):
                prices = _previous_leg_prices(t["symbol"], plan["legs"], plan.get("expiry"), today) if t["entry_date"] != today.isoformat() else None
                old = None
                if prices and x.get("gross_points") is not None and t["pnl_rupees"] is not None:
                    was = gross_points(plan, [prices[(g.get("expiry") or plan.get("expiry"), g["strike"], g["type"])] for g in plan["legs"]])
                    old = t["pnl_rupees"] - (x["gross_points"] - was) * plan["lots"] * plan["lot_size"]
                base["_day"] = {"since": t["entry_date"], "previous_pnl": old}
            else:
                base.update(_day(_token_of(t["symbol"], "NSE"), t["entry_date"], (1 if t["direction"] == "long" else -1) * (t["qty"] or 0)))
        if t["status"] == "waiting":
            out.append({**base, "state": "pending", "at": t["signal_date"], "price": plan.get("signal_close"),
                        "note": "buy at the next session's open"})
        elif t["status"] == "open":
            price = x.get("last_price")
            if plan.get("legs") and x.get("gross_points") is not None:
                price = round(plan["base"] + (-x["gross_points"] if plan["credit"] else x["gross_points"]), 2)
            level = x.get("stop_now") if x.get("stop_now") is not None else t["stop"]
            out.append({**base, **_stop_fields(t["direction"], t["entry_price"], t["stop"], level,
                                               "initial" if level == t["stop"] else "trailing"),
                        "state": "open", "at": f"{x.get('last_day') or t['entry_date']}{'T' + x['at'] if x.get('at') else ''}", "price": price})
        elif t["exit_date"] == today.isoformat():
            out.append({**base, "state": "closed", "at": t["exit_date"], "price": t["exit_price"],
                        "note": (t["exit_reason"] or "").replace("_", " ")})
    return out


def _totals(rows: list[dict]) -> dict:
    """One bet counts once: rows with ``duplicate_of`` are listed but left out."""
    rows = [x for x in rows if not x.get("duplicate_of")]
    done = [x for x in rows if x["state"] in ("closed", "awaiting_exit")]
    live = [x for x in rows if x["state"] == "open"]

    def total(xs, key):
        vals = [x[key] for x in xs if x[key] is not None]
        return round(sum(vals), 2) if vals else 0.0
    realised, unrealised = total(done, "pnl"), total(live, "pnl")
    moved = [x["day_pnl"] for x in done + live if x["day_pnl"] is not None]
    return {"day_pnl": round(sum(moved), 2) if moved or not done + live else None, "day_missing": len(done + live) - len(moved),
            "realised_pnl": realised, "realised_r": total(done, "r"), "unrealised_pnl": unrealised,
            "unrealised_r": total(live, "r"), "total_pnl": round(realised + unrealised, 2),
            "ended_today": len(done), "wins": len([x for x in done if (x["pnl"] or 0) > 0]),
            "open": len(live), "pending": len([x for x in rows if x["state"] == "pending"])}


def _row_order(row: dict, order: dict) -> tuple:
    """A fixed place for every row (29 Dec 2026). ``at`` of an open trade is the time of its last price, so sorting on
    it moved the rows at every tick; only trades that have ended are listed by time."""
    ended = str(row.get("at") or "") if row["state"] == "closed" else ""
    return order[row["state"]], ended, str(row["name"]), str(row["segment"]), str(row["id"])


def today_summary(today: date | None = None) -> dict:
    today = today or date.today()
    quotes = prefetch_quotes() if today == date.today() else {"status": "past day"}
    mine, system = my_trade_rows(today) + taken_rows(today), system_rows(today)
    order = {"closed": 0, "awaiting_exit": 1, "open": 2, "pending": 3}
    for rows in (mine, system):
        rows.sort(key=lambda x: _row_order(x, order))
    for row in mine + system:      # an open trade still priced at an earlier day's bar
        row["stale"] = row["state"] == "open" and not row.get("live") and bool(row.get("at")) and str(row["at"])[:10] < today.isoformat()
    _add_day_change(mine + system, today)
    counted = {x["journal_id"] for x in mine if x.get("journal_id") is not None}
    # a trade you took counts once, as yours — only when it is in "Your trades" (10 Dec 2026)
    yours = [x for x in mine if not x.get("duplicate_of")]
    both = _totals(yours + [x for x in system if not (x.get("taken") and x["id"] in counted)])      # ``taken`` = journal rows only
    from backend.marketdata.live import feed, settings as live_settings
    try:
        refresh = live_settings().pnl_refresh_seconds
    except Exception:
        refresh = 5
    return {"date": today.isoformat(), "as_of": datetime.now().isoformat(timespec="seconds"),
            "live_feed": {**feed.status(), "refresh_seconds": refresh}, "quotes": quotes,
            "notice": stale_notice(today) if today == date.today() else None,
            "mine": {"rows": mine, **_totals(yours)}, "system": {"rows": system, **_totals(system)}, "total": both}
