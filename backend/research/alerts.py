"""Telegram alerts for a research trend book (asked 11 Dec 2026: time-series momentum 10×10 on GOLDM
and SILVERM, "make it live with telegram alert").

The book stays a research book: trades live in ``research_trades`` and are re-simulated every run;
nothing here changes a trade. After each run ``notify()`` compares the journal with what was already
sent (table ``research_alerts``) and sends, at most once each:

* ``decision`` — on a rebalance day's completed daily bar (Friday, or the last session of the week),
  when the signal wants a different position than the one held: enter long/short, flip, or exit at
  the next session's open. Estimated stop (``stop_atr`` × ATR from the close), target and the rupee
  risk of one lot are given; the real levels follow from the next open.
* ``entry`` — the trade was filled at the open (entry, stop, target, lots / risk of one lot).
* ``open`` — a trade already open when alerts start (``alerts.from``), sent once so it can be followed.
* ``stop`` — the trailing stop moved at least ``stop_move_r`` R in the trade's favour since the last
  alert ("move your stop-loss").
* ``exit`` — stop, trailing stop, target or signal change, with R and ₹.

A failed send (Telegram not configured, offline) is not recorded, so it is retried on the next run.
"""

from __future__ import annotations

from datetime import date, datetime

from backend.db import get_db

KINDS = ("decision", "entry", "open", "stop", "exit")


def ensure_table() -> None:
    with get_db() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS research_alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            strategy TEXT NOT NULL,
            ref TEXT NOT NULL,
            kind TEXT NOT NULL,
            level REAL,
            text TEXT,
            sent_at TEXT NOT NULL,
            UNIQUE (strategy, ref, kind))""")


def _sent(strategy: str) -> dict[tuple[str, str], dict]:
    with get_db() as conn:
        return {(r["ref"], r["kind"]): dict(r) for r in conn.execute(
            "SELECT ref, kind, level, sent_at FROM research_alerts WHERE strategy = ?", (strategy,))}


def _record(strategy: str, ref: str, kind: str, text: str, level: float | None = None) -> None:
    now = datetime.now().isoformat(sep=" ", timespec="seconds")
    with get_db() as conn:
        conn.execute("""INSERT INTO research_alerts (strategy, ref, kind, level, text, sent_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        ON CONFLICT (strategy, ref, kind) DO UPDATE SET level = excluded.level,
                        text = excluded.text, sent_at = excluded.sent_at""",
                     (strategy, ref, kind, level, text[:2000], now))


def _send(text: str) -> str:
    try:
        from backend.notifications.telegram import send_message
        send_message(text)
        return "sent"
    except Exception as exc:          # not configured / offline: retried next run
        return f"not sent: {type(exc).__name__}"


def recent(strategy: str, limit: int = 30) -> list[dict]:
    ensure_table()
    with get_db() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT ref, kind, level, text, sent_at FROM research_alerts WHERE strategy = ? "
            "ORDER BY id DESC LIMIT ?", (strategy, limit))]


# --- message text -----------------------------------------------------------------------------

def _risk_line(symbol: str, risk_pts: float, lots: int | None, pv: float | None, one_r: float,
               capital: float, risk_rupees: float | None = None) -> str:
    if risk_rupees and lots:           # micro contracts: ``pv`` is the mini's, the trade carries its own rupee risk
        return f"Size: {lots} micro lot(s) — risk ₹{risk_rupees:,.0f} ({risk_rupees / capital * 100:.1f}% of capital)"
    if not pv or risk_pts <= 0:
        return "Size: lot value not known"
    lot_risk = risk_pts * pv
    pct = lot_risk / capital * 100 if capital else 0
    if lots and lots >= 1:
        return f"Size: {lots} lot(s) — risk ₹{lots * lot_risk:,.0f} ({lots * pct:.1f}% of capital)"
    return (f"Size: 1 lot risks ₹{lot_risk:,.0f} = {pct:.1f}% of capital — above the 1% limit "
            f"(₹{one_r:,.0f}); the book counts results for 1 lot")


def _arrow(direction: str) -> str:
    return "🟢 LONG" if direction == "long" else "🔴 SHORT"


def _trade_lines(t: dict, ctx: dict, one_r: float, capital: float) -> list[str]:
    risk = abs(float(t["entry_price"]) - float(t["stop"]))
    extra = t.get("extra") or {}
    lines = [f"Entry {t['entry_price']:,.2f} ({t['entry_date']}) · stop {t['stop']:,.2f}"
             + (f" · target {t['target']:,.2f}" if t.get("target") else ""),
             _risk_line(t["symbol"], risk, t.get("lots"), ctx.get("pv"), one_r, capital, extra.get("risk_rupees"))]
    if extra.get("contract") or ctx.get("contract"):
        lines.append(f"Contract: {extra.get('contract') or ctx.get('contract')}")
    if extra.get("signal") is not None:
        lines.append(f"Signal {extra['signal']:+.2f} (decided {extra.get('signal_date')})")
    return lines


def _head(label: str) -> str:
    """"research book", or "live paper book" for a book in ``live_book`` that is switched on."""
    from backend.research import config as rcfg
    from backend.research.live_book import LABELS, live_from
    live = any(live_from(k) and rcfg.strategy(k).get("label", k) == label for k in LABELS)
    return f"📊 {label} ({'live paper book' if live else 'research book'}, rules only)"


# --- what to send -----------------------------------------------------------------------------

def decisions(p: dict, bars_for, held: dict[str, str]) -> list[dict]:
    """Rebalance decisions on each instrument's last completed daily bar (pure apart from ``bars_for``).
    ``held``: symbol → open direction. Returns one dict per instrument whose position should change."""
    from backend.research.trend import is_rebalance, recent_stretch, signal_series
    from backend.signals.indicators import atr as wilder_atr
    out = []
    thr, k = float(p["entry_threshold"]), float(p["stop_atr"])
    for symbol in p["instruments"]:
        bars = recent_stretch([b for b in bars_for(symbol) if not b.get("partial")], p)
        if len(bars) < int(p.get("warmup_bars", 150)) + 5:
            continue
        dates = [b["ts"][:10] for b in bars]
        if not is_rebalance(dates, len(bars) - 1, int(p.get("rebalance_weekday", 4))):
            continue
        sig = signal_series([b["close"] for b in bars], p)
        a = wilder_atr(bars, int(p["atr_period"]))[-1]
        if sig[-1] is None or a is None:
            continue
        want = "long" if sig[-1] >= thr else "short" if sig[-1] <= -thr else "flat"
        shorts_on = p.get("short_enabled", True) and float(p.get("short_size_mult", 1.0)) > 0
        if want == "long" and not p.get("long_enabled", True) or want == "short" and not shorts_on:
            want = "flat"
        have = held.get(symbol, "flat")
        if want == have:
            continue
        close = bars[-1]["close"]
        sign = 1 if want == "long" else -1
        out.append({"symbol": symbol, "date": dates[-1], "want": want, "have": have, "signal": round(sig[-1], 2),
                    "close": close, "atr": a, "risk_pts": k * a,
                    "stop": round(close - sign * k * a, 2) if want != "flat" else None,
                    "target": round(close + sign * float(p.get("target_r") or 0) * k * a, 2)
                    if want != "flat" and p.get("target_r") else None})
    return out


def ewma_decisions(p: dict, bars_for, held: dict[str, str]) -> list[dict]:
    """EWMA trend book (live 14 Dec 2026): a flat instrument whose last completed daily bar has the
    fast EWMA beyond the slow one by the entry buffer enters at the next open — the same rule as
    ``trend.simulate_ewma``. Exits come from the stop / target, so only entries are announced."""
    from backend.research.trend import ewma, ewma_signal, recent_stretch
    from backend.signals.indicators import atr as wilder_atr
    out = []
    k, buf = float(p["stop_atr"]), float(p["entry_buffer_atr"])
    for symbol in p["instruments"]:
        if held.get(symbol, "flat") != "flat":
            continue
        bars = recent_stretch([b for b in bars_for(symbol) if not b.get("partial")], p)
        if len(bars) < max(int(p.get("warmup_bars", 300)), int(p["slow"])) + 1:
            continue
        closes = [b["close"] for b in bars]
        fast, slow = ewma(closes, int(p["fast"]))[-1], ewma(closes, int(p["slow"]))[-1]
        a = wilder_atr(bars, int(p["atr_period"]))[-1]
        if a is None:
            continue
        sig = ewma_signal(fast, slow, a, buf)
        want = {1: "long", -1: "short", 0: "flat"}[sig]
        if want == "flat" or (want == "long" and not p.get("long_enabled", True)) \
                or (want == "short" and not p.get("short_enabled", True)):
            continue
        close, sign = closes[-1], 1 if want == "long" else -1
        gap = (fast - slow) / a
        out.append({"symbol": symbol, "date": bars[-1]["ts"][:10], "want": want, "have": "flat",
                    "signal": round(gap, 2), "signal_text": f"EWMA 20 is {gap:+.2f} ATR from EWMA 250",
                    "close": close, "atr": a, "risk_pts": k * a, "stop": round(close - sign * k * a, 2),
                    "target": round(close + sign * float(p.get("target_r") or 0) * k * a, 2)
                    if p.get("target_r") else None})
    return out


def squeeze_decisions(p: dict, bars_for, held: dict[str, str]) -> list[dict]:
    """Donchian squeeze breakout (14 Dec 2026): a flat instrument whose last completed daily bar broke
    its channel after a squeeze (``trend.squeeze_signal``) enters at the next open. Exits come from the
    stop / target / trail / time stop, so only entries are announced."""
    from backend.research.trend import atr_pct_ranks, recent_stretch, squeeze_signal
    from backend.signals.indicators import atr as wilder_atr
    out = []
    k = float(p["stop_atr"])
    for symbol in p["instruments"]:
        if held.get(symbol, "flat") != "flat":
            continue
        bars = recent_stretch([b for b in bars_for(symbol) if not b.get("partial")], p)
        if len(bars) < int(p["pct_window"]) + int(p["channel_days"]) + 2:
            continue
        atrs = wilder_atr(bars, int(p["atr_period"]))
        ranks = atr_pct_ranks(bars, atrs, int(p["pct_window"]))
        sig, detail = squeeze_signal(bars, len(bars) - 1, p, atrs, ranks)
        want = {1: "long", -1: "short", 0: "flat"}[sig]
        a = atrs[-1]
        if want == "flat" or a is None or (want == "long" and not p.get("long_enabled", True)) \
                or (want == "short" and not p.get("short_enabled", True)):
            continue
        close, sign = bars[-1]["close"], 1 if want == "long" else -1
        level = detail["channel_high"] if sign > 0 else detail["channel_low"]
        text = (f"Close beyond the {p['channel_days']}-day {'high' if sign > 0 else 'low'} {level:,.2f}, "
                f"bar range {detail['range_atr']:.1f} ATR")
        if detail.get("squeeze_rank") is not None:
            text += f", ATR in its bottom {detail['squeeze_rank']:.0f}% before the break"
        out.append({"symbol": symbol, "date": bars[-1]["ts"][:10], "want": want, "have": "flat",
                    "signal": float(sign), "signal_text": text, "close": close, "atr": a, "risk_pts": k * a,
                    "stop": round(close - sign * k * a, 2),
                    "target": round(close + sign * float(p.get("target_r") or 0) * k * a, 2)
                    if p.get("target_r") else None})
    return out


def donchian_1h_decisions(p: dict, bars_for, held: dict[str, str]) -> list[dict]:
    """Classic Donchian book (live 30 Dec 2026): the last completed 1H close broke the entry channel (enter), or
    the exit channel of a trade that is open (exit), at the next hour's open. The rule of
    ``classic_1h.donchian_rule``; the fixed stop is watched by the book itself."""
    from backend.research.classic_1h import donchian_rule, segments, sessions
    from backend.signals.indicators import atr as wilder_atr
    out = []
    k = float(p["stop_atr"])
    for symbol in p["instruments"]:
        parts = segments(bars_for(symbol), int(p.get("max_gap_days") or 0))
        bars = parts[-1] if parts else []
        if not bars:
            continue
        days, idx = sessions(bars)
        atrs = wilder_atr(days, int(p["atr_period"]))
        a = atrs[idx[-1] - 1] if idx[-1] > 0 else None
        have = held.get(symbol, "flat")
        leave, want, _ = donchian_rule(bars, p, days, idx)(len(bars) - 1, {"long": 1, "short": -1}.get(have, 0))
        side = {1: "long", -1: "short"}.get(want, "flat")
        if not a or not p.get(f"{side}_enabled", True):
            side = "flat"
        if side == have or (have != "flat" and not leave):
            continue
        close, sign = bars[-1]["close"], 1 if side == "long" else -1
        n = p["entry_days"] if side != "flat" else p["exit_days"]
        out.append({"symbol": symbol, "date": bars[-1]["ts"][:16], "want": side, "have": have, "signal": float(want),
                    "signal_text": f"1H close beyond the {n}-day channel", "when": "the next hour's open",
                    "close": close, "atr": a, "risk_pts": k * (a or 0),
                    "stop": round(close - sign * k * a, 2) if side != "flat" else None, "target": None})
    return out


def decisions_for(key: str, p: dict):
    """The decision rule of a strategy's model (time-series momentum, EWMA trend, Donchian), or None."""
    from backend.research.trend import model_of
    return {"tsmom": decisions, "trend_ewma": ewma_decisions,
            "donchian_squeeze": squeeze_decisions, "donchian_1h": donchian_1h_decisions}.get(model_of(key, p))


def decision_text(label: str, d: dict, pv: float | None, contract: str | None, one_r: float, capital: float) -> str:
    when = d.get("when", "the next session's open")
    if d["want"] == "flat":
        action = f"EXIT the {d['have']} at {when}"
    elif d["have"] == "flat":
        action = f"{_arrow(d['want'])} at {when}"
    else:
        action = f"FLIP {d['have']} → {_arrow(d['want'])} at {when}"
    lines = [_head(label), f"{d['symbol']}: {action}",
             f"{d.get('signal_text') or 'Signal %+.2f' % d['signal']} on the {d['date']} close {d['close']:,.2f}"]
    if d["want"] != "flat":
        lines.append(f"Estimated stop {d['stop']:,.2f}" + (f" · target {d['target']:,.2f}" if d.get("target") else "")
                     + f" ({d['risk_pts'] / d['atr']:.0f} ATR; final levels from the fill)")
        lines.append(_risk_line(d["symbol"], d["risk_pts"], None, pv, one_r, capital).replace(
            "the book counts results for 1 lot", "decide your size"))
    if contract:
        lines.append(f"Contract: {contract}")
    return "\n".join(lines)


def also_held(key: str, symbol: str, open_trades: list[dict] | None = None, side: str | None = None) -> str | None:
    """One line naming the other research books already holding ``symbol`` (14 Dec 2026): when
    NATGASMINI is long in three books, acting on every alert would triple one bet. ``side`` = this alert's
    direction: a book on the other side is named as opposite (23 Dec 2026), not as the same bet."""
    from backend.research import config as rcfg
    from backend.research import journal
    rows = open_trades if open_trades is not None else journal.list_trades(status="open", limit=5000)
    strategies = rcfg.load().get("strategies") or {}
    from backend.research.live_book import live_from
    # copies are not another bet; a live copy counts for the trades its original doesn't have (29 Dec 2026)
    copies = {k for k, s in strategies.items() if (s or {}).get("compare_to")}
    copies -= {k for k in copies if live_from(k) and not any(
        o.get("symbol") == symbol and o.get("strategy") == strategies[k]["compare_to"] for o in rows)}
    found = sorted({(f"{(strategies.get(t['strategy']) or {}).get('label', t['strategy'])} {t['direction']}",
                     side in ("long", "short") and t["direction"] != side)
                    for t in rows if t.get("symbol") == symbol and t.get("strategy") != key
                    and t.get("strategy") not in copies
                    and t.get("status", "open") == "open"})
    if not found:
        return None
    same, other = [x for x, against in found if not against], [x for x, against in found if against]
    return "\n".join(
        (["Already held in: " + "; ".join(same) + " — the same bet, count it once when you size"] if same else [])
        + (["Opposite side in: " + "; ".join(other) + " — the books disagree on this market"] if other else []))


def notify(key: str, p: dict, today: date | None = None, *, trades: list[dict] | None = None,
           bars_for=None, ctx_for=None, send=None, open_elsewhere: list[dict] | None = None,
           carried: dict[str, str] | None = None) -> dict:
    """Send what is new for strategy ``key``. Never raises for one bad message. ``carried``: symbol →
    direction of trades the rules still hold from before the journal starts (``trend.carried()``). They
    are not in the journal, so without this the market looked flat and "enter at the next open" was sent
    every day although no new trade could open (23 Dec 2026)."""
    from backend.research import config as rcfg
    from backend.research import journal
    from backend.research.trend import _ctx, daily_bars
    ensure_table()
    a = p.get("alerts") or {}
    start = str(a.get("from") or rcfg.live_start())
    move_r = float(a.get("stop_move_r", 0.25))
    label = p.get("label", key)
    send = send or _send
    ctx_for = ctx_for or _ctx
    bars_for = bars_for or daily_bars
    one_r = rcfg.one_r_rupees()
    capital = float(rcfg.load().get("capital", 1_000_000))
    rows = trades if trades is not None else journal.list_trades(key)
    rows = [t for t in rows if t.get("symbol") in p["instruments"]]
    sent = _sent(key)
    # 29 Dec 2026: a trade or decision that an earlier book of the same rules has too was announced by that book
    from backend.research.live_book import bet, earlier_books, shared_bets
    shared = shared_bets(key)
    rows, all_rows = [t for t in rows if bet(t) not in shared], rows
    told = {ref for k in earlier_books(key) for ref, kind in _sent(k) if kind == "decision"}
    out = {"sent": 0, "failed": 0, "messages": []}
    ctxs: dict[str, dict] = {}

    def overlap(symbol: str, side: str | None = None) -> list[str]:
        try:
            line = also_held(key, symbol, open_elsewhere, side)
        except Exception:
            return []
        return [line] if line else []

    def ctx(symbol: str) -> dict:
        if symbol not in ctxs:
            try:
                ctxs[symbol] = ctx_for(symbol)
            except Exception:
                ctxs[symbol] = {"pv": None, "contract": None}
        return ctxs[symbol]

    def go(ref: str, kind: str, text: str, level: float | None = None) -> None:
        status = send(text)
        if status == "sent":
            _record(key, ref, kind, text, level)
            out["sent"] += 1
        else:
            out["failed"] += 1
        out["messages"].append({"ref": ref, "kind": kind, "status": status})

    for t in sorted(rows, key=lambda r: (r.get("entry_date") or "", r["symbol"])):
        ref = journal.trade_key(t)
        c = ctx(t["symbol"])
        risk = abs(float(t["entry_price"]) - float(t["stop"])) or 0.0
        new_entry = str(t.get("entry_date") or "") >= start
        if new_entry and (ref, "entry") not in sent:
            go(ref, "entry", "\n".join([_head(label), f"{t['symbol']}: {_arrow(t['direction'])} filled",
                                        *_trade_lines(t, c, one_r, capital), *overlap(t["symbol"], t["direction"])]))
        if not new_entry and t.get("status") == "open" and (ref, "open") not in sent:
            stop_now = (t.get("extra") or {}).get("stop_now")
            go(ref, "open", "\n".join([_head(label), f"{t['symbol']}: {_arrow(t['direction'])} already open",
                                       *_trade_lines(t, c, one_r, capital)]
                                      + ([f"Stop now {stop_now:,.2f}"] if stop_now else [])
                                      + overlap(t["symbol"], t["direction"])), stop_now)
        if t.get("status") == "open" and risk > 0:
            stop_now = (t.get("extra") or {}).get("stop_now")
            if stop_now is not None:
                sign = 1 if t["direction"] == "long" else -1
                was = sent.get((ref, "stop")) or sent.get((ref, "open")) or {}
                last = was.get("level")
                rolls = (t.get("extra") or {}).get("rolls") or []
                # a level sent before a contract roll is in the old contract's prices
                moved = sum(r["shift"] for r in rolls if r["ts"].replace("T", " ") > str(was.get("sent_at") or ""))
                base = float(last) + moved if last is not None else float(t["stop"])
                if (float(stop_now) - base) * sign >= move_r * risk - 1e-9:
                    locked = (float(stop_now) - float(t["entry_price"])) * sign / risk
                    go(ref, "stop", "\n".join([
                        _head(label), f"{t['symbol']} {t['direction']}: move your stop-loss",
                        f"Stop {base:,.2f} → {float(stop_now):,.2f} ({locked:+.2f}R locked)"
                        + (" · 2H trail" if (t.get("extra") or {}).get("stop_by") == "2h_trail" else ""),
                        f"Last close {(t.get('extra') or {}).get('last_close', '—')}",
                        *([f"Prices are for {rolls[-1]['to']} (rolled from {rolls[-1]['from']})"] if rolls else [])]),
                       float(stop_now))
        if t.get("status") == "closed" and str(t.get("exit_date") or "") >= start and (ref, "exit") not in sent:
            rupees = f" · ₹{t['pnl_rupees']:,.0f}" if t.get("pnl_rupees") is not None else ""
            lots = t.get("lots")
            per = " (1 lot)" if not lots else ""
            go(ref, "exit", "\n".join([
                _head(label), f"{t['symbol']} {t['direction']}: closed — {str(t.get('exit_reason') or '').replace('_', ' ')}",
                f"Exit {t['exit_price']:,.2f} on {t['exit_date']} (entry {t['entry_price']:,.2f})",
                f"Result {t['pnl_r']:+.2f}R after costs{rupees}{per}"]))

    held = {**(carried or {}), **{t["symbol"]: t["direction"] for t in all_rows if t.get("status") == "open"}}
    unseen = {s for s in (carried or {}) if not any(t["symbol"] == s and t.get("status") == "open" for t in all_rows)}
    rule = decisions_for(key, p)
    for d in (rule(p, bars_for, held) if rule else []):
        if d["date"] < start:
            continue
        if d["symbol"] in unseen:           # you were never told about the old trade: announce only a new one
            if d["want"] == "flat":
                continue
            d = {**d, "have": "flat"}
        ref = f"{d['symbol']}|{d['date']}|{d['want']}"
        if (ref, "decision") in sent or ref in told:
            continue
        c = ctx(d["symbol"])
        go(ref, "decision", "\n".join([decision_text(label, d, c.get("pv"), c.get("contract"), one_r, capital),
                                        *overlap(d["symbol"], d["want"])]))
    return out
