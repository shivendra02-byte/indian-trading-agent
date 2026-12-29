"""The live strategies from the books (asked 29 Dec 2026): Telegram alerts, and their trades for Today's P&L,
System performance, Trade History and the weekly review. A strategy is live with ``live: {from: <day>}`` in
config/books.yaml; the others are research. Rules only, on paper: no AI review, no orders, not in the shared
trade limits. A trade that the strategy named in ``copy_of`` holds too counts once, in that strategy.
"""

from __future__ import annotations

from backend.books import config as bcfg, journal
from backend.db import get_db

LABELS = {"iron_butterfly": "Iron butterfly", "iron_butterfly_3_12": "Iron butterfly, 3 to 12 days",
          "panic_quiet": "Panic low, very quiet retest", "breakout_tight": "Tight breakout, then a dip"}


def live_from(key: str) -> str | None:
    s = bcfg.load()["strategies"].get(key) or {}
    return str(s["live"]["from"]) if s.get("enabled") and s.get("live") else None


def live_keys() -> list[str]:
    """Live strategies, an original before its copies (the order decides who keeps a shared trade)."""
    return sorted((k for k in bcfg.keys() if live_from(k)), key=lambda k: bool(bcfg.strategy(k).get("copy_of")))


def label(key: str) -> str:
    return LABELS.get(key) or bcfg.load()["strategies"][key]["label"]


def _bet(t: dict) -> tuple:
    return t["symbol"], t["signal_date"], t["plan"].get("expiry")


def all_trades() -> list[tuple[str, dict]]:
    """(strategy, trade) of every live strategy: waiting, open, or closed since it went live."""
    out, seen = [], {}
    for key in live_keys():
        start, original = live_from(key), bcfg.strategy(key).get("copy_of")
        for t in journal.trades(key):
            if t["status"] not in ("waiting", "open") and not (t["status"] == "closed" and str(t["exit_date"]) >= start):
                continue
            out.append((key, {**t, "duplicate_of": label(original) if (original, _bet(t)) in seen else None}))
            seen[(key, _bet(t))] = True
    return out


# --- Telegram ---------------------------------------------------------------------------------------

def ensure_table() -> None:
    with get_db() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS book_alerts (trade_id INTEGER NOT NULL, kind TEXT NOT NULL, text TEXT, "
                     "sent_at TEXT DEFAULT (datetime('now', 'localtime')), PRIMARY KEY (trade_id, kind))")


def _legs(plan: dict) -> str:
    return "\n".join(f"{'Sell' if x['side'] == 'short' else 'Buy'} {x['strike']:g} {x['type']} {x['expiry']} @ {x['price']:,.2f}"
                     for x in plan["legs"])


def message(key: str, t: dict, kind: str) -> str:
    plan, option = t["plan"], bool(t["plan"].get("legs"))
    lines = [f"📗 {label(key)} (live paper book, rules only)"]
    if kind == "signal":
        buy = f"once price trades above {plan['buy_above']:,.2f}" if plan.get("buy_above") else "at the next session's open"
        stop = min(plan["low"] - plan["stop_buffer_atr"] * plan["atr"], plan["signal_close"] - plan["min_stop_atr"] * plan["atr"])
        qty = int(min(plan["one_r"] / (plan["signal_close"] - stop), plan["max_value"] / plan["signal_close"]))
        lines += [f"{t['symbol']}: 🟢 BUY {buy}", f"Close {plan['signal_close']:,.2f} on {t['signal_date']} · {plan.get('why') or ''}".rstrip(" ·"),
                  f"Estimated stop {stop:,.2f} · about {qty} shares (final levels follow from the open)"]
    elif kind == "entry" and option:
        lines += [f"{t['symbol']}: opened at the closing prices of {t['entry_date']}, {t['qty']} lot(s)", _legs(plan),
                  f"Close it at a gain of {plan['target']:,.2f} or a loss of {plan['stop_at_loss']:,.2f} points, or on {plan['last_day']}",
                  "Your own prices will differ: these are the exchange's closing prices."]
    elif kind == "entry":
        lines += [f"{t['symbol']}: 🟢 bought at {t['entry_price']:,.2f} on {t['entry_date']}, {t['qty']} shares",
                  f"Stop {t['stop']:,.2f} · target {t['target']:,.2f} · out after {plan['max_hold_days']} trading days at the latest"]
    else:
        lines += [f"{t['symbol']}: closed, {str(t.get('exit_reason') or '').replace('_', ' ')}",
                  f"Exit {t['exit_price']:,.2f} on {t['exit_date']} (entry {t['entry_price']:,.2f})",
                  f"Result {t['pnl_r']:+.2f}R after costs · ₹{t['pnl_rupees'] or 0:,.0f}"]
    return "\n".join(lines)


def _due(t: dict, sent: set, start: str) -> str | None:
    """The one message this trade needs now. A trade already open when its strategy went live is announced once."""
    if t["status"] == "waiting":
        kind = "signal"
    elif t["status"] == "open":
        kind = "entry"
    else:
        kind = "exit"
        if "entry" not in sent and str(t["entry_date"]) < start:
            return None                # it ended before you were told about it
    return None if kind in sent else kind


def notify(send=None) -> dict:
    """After each run or hourly check: what is new, each message once. A failed send is retried next time."""
    if send is None:
        from backend.research.alerts import _send as send
    ensure_table()
    with get_db() as conn:
        done: dict[int, set] = {}
        for r in conn.execute("SELECT trade_id, kind FROM book_alerts"):
            done.setdefault(r["trade_id"], set()).add(r["kind"])
    out = {"sent": 0, "failed": 0}
    for key, t in all_trades():
        kind = None if t["duplicate_of"] else _due(t, done.get(t["id"], set()), live_from(key))
        if not kind:
            continue
        text = message(key, t, kind)
        if send(text) != "sent":
            out["failed"] += 1
            continue
        out["sent"] += 1
        with get_db() as conn:
            conn.execute("INSERT OR REPLACE INTO book_alerts (trade_id, kind, text) VALUES (?, ?, ?)", (t["id"], kind, text))
    return out


def notify_safely() -> dict:
    """An alert problem never stops a run."""
    try:
        return notify()
    except Exception as exc:
        return {"status": "error", "reason": f"{type(exc).__name__}: {exc}"[:200]}
