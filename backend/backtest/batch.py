"""Backtest every trading setup in one go (asked 4 Dec 2026).

One button on /rule-backtests: the same start / end (and optional train/test split) for every
setup, run one after another in a background thread, then **one Excel file** with all of it:

* Summary — one row per setup: trades, win rate, avg R, total R, profit factor, max drawdown,
  Sharpe / Calmar, train vs test.
* Train vs test, By year, By regime, By exit — one row per setup × group.
* Trades — every closed trade of every setup in one table (``setup`` column).
* Notes — per setup: what was tested, its limitations, errors.

Setups (``JOBS``): the rule-engine segments of the live and shadow books (dip in a winner, low-vol
momentum, cash swing, sector leaders, stock futures, index futures, first-half-hour momentum, RSI
fade — retired books are removed) — shortlisted trades = what the live book would
take, all through ``engine.run_backtest`` with the live rule set ``current``, so each also
appears in the Rule Backtest run list), the MCX replay (live rules), live option spreads,
shadow spreads v2/v3 and the momentum book. Research books are not included. Nothing here
changes a live rule; the rule-engine lock means no other rule backtest can run alongside.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import zipfile
from datetime import date, datetime
from typing import Callable
from xml.sax.saxutils import escape

from backend.db import get_db
from backend.metrics import risk_metrics

log = logging.getLogger(__name__)

RULE_JOBS = [   # 7 Dec 2026: every current setup; labels say live or research (two groups since 29 Dec 2026)
    ("stock_futures_proxy", "Stock futures 1H (research: 10-bar breakout; the switched-off setups are tested too)"),
    ("index_futures_proxy", "Index futures 1H (NIFTY / BANKNIFTY; breakout live, the rest research)"),
]
OTHER_JOBS = [
    ("mcx", "MCX futures 1H (replay; breakout live, the rest research)"),
    ("rsi_fade_mcx", "MCX liquidity sweep (replay, live)"),
    ("option_spreads", "Option spreads (older end-of-day entry, not the live signal)"),
    ("spreads_v2", "Option spreads in research (v2 / v3)"),
    ("momentum", "Momentum book (stock futures, research)"),
]
JOBS = RULE_JOBS + OTHER_JOBS
LABELS = dict(JOBS)
# Retired books (removed from the batch on 14 Dec 2026, "remove from rule backtest all the retired
# strategy"): VCP, cash reversal, NR7, NIFTY option buying (4–7 Dec), 52-week high (8 Dec), ORB (14 Dec).
# Their backtest code is kept (engine.RETIRED_SEGMENTS); they are no longer offered or run here.
# NIFTY option buying is back as shadow (21 Dec 2026) on the Rule Backtest page only: its eight 5-minute
# books priced on recorded premiums are too slow and too new for the "every setup" run.
# 22 Dec 2026: cash swing, low-vol momentum, first-half-hour momentum and the stock-futures RSI fade retired
# (their batch jobs removed; the MCX replay still runs the RSI fade on MCX).
RETIRED = {"vcp", "cash_reversal", "nr7_proxy", "nifty_options_proxy", "high52", "orb_proxy",
           "cash_swing", "lowvol_mom", "fhm_proxy", "rsi_fade_proxy",   # 22 Dec 2026: four more retired
           "winner_dip", "sector_leaders",                              # 29 Dec 2026
           "sweep_proxy", "trend_day_proxy"}                                            # liquidity sweep: back on the page 28 Dec 2026, but too slow for this run
# Left out of the "every setup" run because it takes too long (16 Dec 2026, every F&O stock on 1H bars);
# the books are unchanged and still backtest on their own (Rule Backtest page, or ``only``).
TOO_SLOW = {"stock_futures_proxy"}
# Costs per side in basis points of the traded value, from config/research.yaml ``cost_bps``
# (the spread books already include their own cost model; NIFTY option buying is index R only).
COST_KIND = {"high52": "cash", "winner_dip": "cash", "sector_leaders": "cash", "lowvol_mom": "cash", "fhm_proxy": "index_futures", "cash_swing": "cash", "vcp": "cash", "cash_reversal": "cash", "stock_futures_proxy": "stock_futures",
             "orb_proxy": "stock_futures", "nr7_proxy": "stock_futures", "momentum": "stock_futures",
             "rsi_fade_proxy": "stock_futures", "rsi_fade_mcx": "mcx", "sweep_proxy": "stock_futures",
             "index_futures_proxy": "index_futures", "mcx": "mcx"}

_lock = threading.Lock()


# --- storage ---------------------------------------------------------------------------------

def ensure_table() -> None:
    with get_db() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS backtest_batches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT DEFAULT (datetime('now', 'localtime')),
            start_date TEXT, end_date TEXT, split_date TEXT,
            status TEXT, progress TEXT, jobs TEXT, summary TEXT, file TEXT, finished_at TEXT)""")


def recover_interrupted() -> None:
    """At startup: a batch still 'running' was cut off by a restart."""
    ensure_table()
    with get_db() as conn:
        conn.execute("UPDATE backtest_batches SET status = 'interrupted', progress = 'backend restarted' "
                     "WHERE status = 'running'")


def _save(batch_id: int, **fields) -> None:
    sets, vals = [], []
    for k, v in fields.items():
        sets.append(f"{k} = ?")
        vals.append(json.dumps(v) if isinstance(v, (dict, list)) else v)
    with get_db() as conn:
        conn.execute(f"UPDATE backtest_batches SET {', '.join(sets)} WHERE id = ?", (*vals, batch_id))


def _row(r) -> dict:
    d = dict(r)
    for k in ("jobs", "summary"):
        d[k] = json.loads(d[k]) if d.get(k) else None
    d["file_ready"] = bool(d.get("file") and os.path.exists(d["file"]))
    d.pop("file", None)
    return d


def get_batch(batch_id: int) -> dict | None:
    ensure_table()
    with get_db() as conn:
        r = conn.execute("SELECT * FROM backtest_batches WHERE id = ?", (batch_id,)).fetchone()
    return _row(r) if r else None


def list_batches(limit: int = 10) -> list[dict]:
    ensure_table()
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM backtest_batches ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [_row(r) for r in rows]


def file_path(batch_id: int) -> str | None:
    ensure_table()
    with get_db() as conn:
        r = conn.execute("SELECT file FROM backtest_batches WHERE id = ?", (batch_id,)).fetchone()
    path = r["file"] if r else None
    return path if path and os.path.exists(path) else None


def export_dir() -> str:
    from backend.backup import home_dir
    path = os.environ.get("TRADINGAGENTS_EXPORT_DIR") or os.path.join(home_dir(), "exports")
    os.makedirs(path, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


# --- common trade rows and stats ---------------------------------------------------------------

TRADE_COLUMNS = ["setup_key", "setup_name", "symbol", "setup", "direction", "signal_ts", "exit_ts", "exit_reason",
                 "regime", "score", "entry", "stop", "target", "pnl_r", "pnl_r_gross", "cost_r", "size_mult", "pnl_inr",
                 "mfe_r", "mae_r", "reached_0_5r", "reached_1r", "reached_1_5r", "reached_2r",
                 "shortlisted", "notes", "score_parts"]

# 14 Dec 2026: how far each trade went in its favour before it ended (MFE, R before costs).
# Losers that never reach +0.5R point at the entry; losers that reached +1R point at the exit.
REACHED = (("reached_0_5r", 0.5), ("reached_1r", 1.0), ("reached_1_5r", 1.5), ("reached_2r", 2.0))


def score_parts(factors) -> str | None:
    """The score's parts as text, e.g. "level 25, depth 12.5" (1 Jan 2027)."""
    if not isinstance(factors, dict):
        return None
    return ", ".join(f"{str(k).replace('_', ' ')} {v}" for k, v in factors.items() if v is not None) or None


def cost_r(entry: float | None, stop: float | None, bps_per_side: float) -> float | None:
    """Round-trip cost in R: 2 × bps × price ÷ the trade's risk per unit."""
    if not entry or stop is None or entry == stop or not bps_per_side:
        return None
    return round(2 * bps_per_side / 1e4 * abs(entry) / abs(entry - stop), 4)


def apply_costs(key: str, rows: list[dict]) -> str | None:
    """Subtract each trade's round-trip cost from ``pnl_r`` (``pnl_r_gross`` keeps the old
    figure). Returns a note for the Notes sheet, or None when this setup has no cost step."""
    kind = COST_KIND.get(key)
    if not kind:
        return None
    from backend.research.config import cost_bps
    bps = cost_bps(kind)
    n = 0
    for r in rows:
        if r.get("pnl_r") is None or r.get("pnl_r_gross") is not None:
            continue
        c = cost_r(r.get("entry"), r.get("stop"), bps)
        if c is None:
            continue
        r["pnl_r_gross"] = r["pnl_r"]
        r["cost_r"] = c = round(c * (r.get("size_mult") or 1.0), 4)
        r["pnl_r"] = round(r["pnl_r"] - c, 4)
        n += 1
    return f"Costs: {bps:g} bps per side ({kind}, config/research.yaml cost_bps) taken off {n} trades."


def _trade(key: str, **kw) -> dict:
    row = {c: None for c in TRADE_COLUMNS}
    row.update(setup_key=key, setup_name=LABELS.get(key, key))
    row.update({k: v for k, v in kw.items() if k in row})
    if row.get("mfe_r") is not None:
        for col, level in REACHED:
            row[col] = "yes" if row["mfe_r"] >= level else "no"
    return row


def path_stats(rows: list[dict]) -> dict:
    """How far trades went before they ended (14 Dec 2026): share of all trades that reached
    +0.5 / +1 / +1.5 / +2R, share of losers that never reached +0.5R ("entry") or reached +1R
    first ("exit"), and average MFE / MAE. Only trades with an MFE are counted."""
    have = [r for r in rows if r.get("mfe_r") is not None and r.get("pnl_r") is not None]
    if not have:
        return {"trades_with_mfe": 0}
    losers = [r for r in have if r["pnl_r"] <= 0]
    pct = lambda part, whole: round(100 * part / len(whole), 1) if whole else None
    out = {"trades_with_mfe": len(have), "losers": len(losers)}
    for col, level in REACHED:
        out[col + "_pct"] = pct(sum(r["mfe_r"] >= level for r in have), have)
    out["losers_never_0_5r_pct"] = pct(sum(r["mfe_r"] < 0.5 for r in losers), losers)
    out["losers_reached_1r_pct"] = pct(sum(r["mfe_r"] >= 1.0 for r in losers), losers)
    out["avg_mfe_r"] = round(sum(r["mfe_r"] for r in have) / len(have), 3)
    maes = [r["mae_r"] for r in have if r.get("mae_r") is not None]
    out["avg_mae_r"] = round(sum(maes) / len(maes), 3) if maes else None
    never, reached = out["losers_never_0_5r_pct"], out["losers_reached_1r_pct"]
    out["reading"] = (None if len(losers) < 20 else
                      "entry: most losers never moved in favour" if (never or 0) >= 60 else
                      "exit: many losers were +1R first" if (reached or 0) >= 30 else "mixed")
    return out


def stats(rows: list[dict]) -> dict:
    rs = [r["pnl_r"] for r in rows if r.get("pnl_r") is not None]
    if not rs:
        return {"trades": 0}
    wins = [r for r in rs if r > 0]
    losses = -sum(r for r in rs if r < 0)
    equity = peak = dd = 0.0
    for r in sorted((r for r in rows if r.get("pnl_r") is not None), key=lambda r: str(r.get("exit_ts") or "")):
        equity += r["pnl_r"]
        peak = max(peak, equity)
        dd = max(dd, peak - equity)
    rm = risk_metrics([(r.get("exit_ts"), r["pnl_r"]) for r in rows if r.get("pnl_r") is not None])
    inr = [r["pnl_inr"] for r in rows if r.get("pnl_inr") is not None]
    gross = [r["pnl_r_gross"] for r in rows if r.get("pnl_r_gross") is not None]
    return {"trades": len(rs), "win_rate": round(100 * len(wins) / len(rs), 1),
            "avg_r_before_costs": round(sum(gross) / len(gross), 3) if gross else None,
            "avg_r": round(sum(rs) / len(rs), 3), "total_r": round(sum(rs), 2),
            "profit_factor": round(sum(wins) / losses, 2) if losses > 0 else None,
            "max_drawdown_r": round(dd, 2), "sharpe_annual": rm.get("sharpe_annual"), "calmar": rm.get("calmar"),
            "total_inr": round(sum(inr)) if inr else None}


def _groups(rows: list[dict], key: Callable[[dict], str]) -> dict:
    out: dict[str, list[dict]] = {}
    for r in rows:
        out.setdefault(key(r) or "?", []).append(r)
    return {k: stats(v) for k, v in sorted(out.items())}


def _period(rows: list[dict], split: str | None) -> dict | None:
    if not split:
        return None
    return {"train": stats([r for r in rows if str(r.get("signal_ts") or "")[:10] < split]),
            "test": stats([r for r in rows if str(r.get("signal_ts") or "")[:10] >= split])}


# --- one runner per job ----------------------------------------------------------------------
# Each returns (trades, extra) where trades are the common rows of the trades the book would
# take (closed only) and extra holds notes / limitations / counts for the Notes sheet.

def _run_rule(key: str, start: date, end: date, split: date | None, progress) -> tuple[list[dict], dict]:
    from backend.backtest import engine
    run_id = engine.create_run(key, "current", start, end, False, split)
    engine.run_backtest(run_id, key, engine.available_rule_sets()["current"], start, end, None, False, split)
    run = engine.get_run(run_id, with_trades=True) or {}
    summary = run.get("summary") or {}
    rows = []
    for t in run.get("trades") or []:
        if t.get("status") != "closed" or t.get("stacked_all"):
            continue
        rows.append(_trade(key, symbol=t.get("symbol"), setup=t.get("setup"), direction=t.get("direction"),
                           signal_ts=t.get("signal_ts"), exit_ts=t.get("exit_ts"), exit_reason=t.get("exit_reason"),
                           regime=t.get("regime"), score=t.get("score"), entry=t.get("entry"), stop=t.get("stop"),
                           target=t.get("target"), pnl_r=t.get("pnl_r"), shortlisted=bool(t.get("shortlisted")),
                           mfe_r=t.get("mfe_r"), mae_r=t.get("mae_r"), notes=t.get("decision"),
                           score_parts=score_parts(t.get("factors"))))
    groups = summary.get("groups") or {}
    return rows, {"run_id": run_id, "limitations": summary.get("limitations") or [],
                  "all_trackable": groups.get("all_trackable"), "passed_all_rules": groups.get("passed_all_rules"),
                  "headline": "shortlisted trades (top N per scan, one open trade per symbol)"}


def _run_mcx(start: date, end: date, split, progress, shadow: bool = False) -> tuple[list[dict], dict]:
    """The MCX 1H setups, or (``shadow``) the liquidity sweep replayed alongside them. Each has its own
    ``setup_key`` (29 Dec 2026: both used "mcx", so the per-setup sheets counted the sweep twice)."""
    from backend.mcx_replay import replay
    res = replay(start, rule_sets=("new",))
    rows = []
    for s in res["signals"]:
        if s.get("rule_set") != "new" or not s.get("taken") or s.get("pnl_r") is None:
            continue
        if bool(s.get("shadow")) != shadow:
            continue
        if str(s.get("signal_ts"))[:10] > end.isoformat():
            continue
        mult = float(s.get("second_size_mult") or 1.0)   # 16 Dec 2026: a half-size second trade is worth half its R
        rows.append(_trade("rsi_fade_mcx" if shadow else "mcx", symbol=s["symbol"], setup=s.get("setup"), direction=s.get("direction"),
                           signal_ts=s.get("signal_ts"), exit_ts=s.get("exit_ts"), exit_reason=s.get("exit_reason"),
                           regime=s.get("regime"), score=s.get("score"), entry=s.get("entry"), stop=s.get("stop"),
                           target=s.get("target"), pnl_r=round(s["pnl_r"] * mult, 4), shortlisted=True,
                           size_mult=mult if mult != 1.0 else None,
                           mfe_r=s.get("mfe_r"), mae_r=s.get("mae_r"),
                           notes=f"{s.get('lots')} lot(s), {s.get('session')}"))
    return rows, {"limitations": ["Replays the stored (stitched) MCX 1H bars of each mini contract; history is short "
                                  "(about 90 days of 1H bars), so the start date is limited by the data.",
                                  "Bid-ask spread and the AI review are not tested.",
                                  "A half-size second trade counts at half its R (size_mult column)."],
                  "notes": [n for n in res.get("notes") or [] if n],
                  "headline": ("the live MCX sweep (one open trade per symbol)" if shadow else
                               "signals the MCX rules would take (sizing, one trade per symbol); tracked only")}


def _run_rsi_fade_mcx(start: date, end: date, split, progress) -> tuple[list[dict], dict]:
    """The MCX shadow setups (RSI fade 6 Dec 2026, liquidity sweep 14 Dec 2026): replayed with the MCX
    rules, own book per setup."""
    return _run_mcx(start, end, split, progress, shadow=True)


def _run_spreads(start: date, end: date, split, progress) -> tuple[list[dict], dict]:
    from backend.options import spreads
    res = spreads.backtest(start, end, split_date=split)
    if res.get("status") != "ok":
        raise RuntimeError(res.get("reason") or "option spread backtest failed")
    rows = [_trade("option_spreads", symbol=t.get("symbol"), setup=t.get("strategy"), direction=None,
                   signal_ts=t.get("signal_date"), exit_ts=t.get("exit_date"), exit_reason=t.get("exit_reason"),
                   regime=t.get("regime"), entry=t.get("credit"), pnl_r=t.get("pnl_r"), pnl_inr=t.get("pnl_inr"),
                   shortlisted=True, notes=f"width {t.get('width')}, credit/debit {t.get('credit')}")
            for t in res.get("trades") or [] if t.get("pnl_r") is not None]
    return rows, {"limitations": res.get("limitations") or [],
                  "skipped": res.get("skipped"), "headline": "live strikes, exits and size, but entered at the day's close (older rules); costs included"}


def _run_spreads_v2(start: date, end: date, split, progress) -> tuple[list[dict], dict]:
    from backend.options import spread_v2
    res = spread_v2.backtest(start, end, split_date=split, progress=progress, full_trades=True)
    if res.get("status") != "ok":
        raise RuntimeError(res.get("reason") or "v2 backtest failed")
    rows = []
    for v in res.get("variants") or []:
        for t in v.get("trades") or []:
            if t.get("pnl_r") is None:
                continue
            rows.append(_trade("spreads_v2", symbol=t.get("symbol"), setup=f"{v['book']}: {t.get('strategy')}",
                               signal_ts=t.get("signal_ts"), exit_ts=t.get("exit_date"),
                               exit_reason=t.get("exit_reason"), regime=t.get("regime"), entry=t.get("credit"),
                               pnl_r=t.get("pnl_r"), pnl_inr=t.get("pnl_inr"), shortlisted=True,
                               notes=f"book {v['book']}, width {t.get('width')}"))
    return rows, {"limitations": res.get("limitations") or [], "books": [v["book"] for v in res.get("variants") or []],
                  "headline": "every shadow book together (see the 'setup' column for the book)"}


def _run_momentum(start: date, end: date, split, progress) -> tuple[list[dict], dict]:
    from backend.marketdata.candles import get_candles
    from backend.marketdata.instruments import fno_universe, spot_instrument
    from backend.momentum import backtest as mb
    nifty = spot_instrument("NIFTY")
    nifty_bars = get_candles(nifty["instrument_token"], "day", limit=5000) if nifty else []
    universe = [u for u in fno_universe(date.today()) if u.get("spot_token")]
    cfg = mb.settings()
    sides = tuple(s for s in ("long", "short") if cfg.get(f"{s}_enabled")) or ("long",)
    res = mb.run(start, end, universe, nifty_bars, lambda u: get_candles(u["spot_token"], "day", limit=5000),
                 lambda u: get_candles(u["spot_token"], "60minute", limit=20000), cfg=cfg, sides=sides,
                 split_date=split, progress=progress)
    if res.get("status") not in ("ok", "done"):
        raise RuntimeError(res.get("reason") or "momentum backtest failed")
    rows = [_trade("momentum", symbol=t.get("symbol"), setup="momentum", direction=t.get("side"),
                   signal_ts=t.get("entry_date"), exit_ts=t.get("exit_ts") or t.get("exit_date"),
                   exit_reason=t.get("exit_reason"), entry=t.get("entry"), stop=t.get("stop"), pnl_r=t.get("pnl_r"),
                   shortlisted=True, notes=f"rank {t.get('rank')}, {t.get('days')} days")
            for t in res.get("trades") or [] if t.get("pnl_r") is not None and t.get("exit_reason") != "open"]
    return rows, {"limitations": (res.get("summary") or {}).get("limitations") or [],
                  "headline": f"portfolio book, sides: {', '.join(sides)}"}


# --- the batch ---------------------------------------------------------------------------------

def start_batch(start: date, end: date, split: date | None = None, only: list[str] | None = None) -> int:
    if end < start:
        raise ValueError("end date is before start date")
    if split and not (start < split <= end):
        raise ValueError("split date must be after the start date and on/before the end date")
    from backend.backtest import engine
    if _lock.locked():
        raise RuntimeError("an all-setups backtest is already running")
    if engine._run_lock.locked():
        raise RuntimeError("a rule backtest is running; wait for it to finish")
    keys = [k for k, _ in JOBS if (k in only if only else k not in RETIRED | TOO_SLOW)]
    if not keys:
        raise ValueError("no setups selected")
    ensure_table()
    jobs = [{"key": k, "label": LABELS[k], "status": "waiting"} for k in keys]
    with get_db() as conn:
        batch_id = conn.execute(
            "INSERT INTO backtest_batches (start_date, end_date, split_date, status, progress, jobs) "
            "VALUES (?, ?, ?, 'running', 'starting', ?)",
            (start.isoformat(), end.isoformat(), split.isoformat() if split else None, json.dumps(jobs))).lastrowid
    threading.Thread(target=_run_batch_safely, args=(batch_id, start, end, split, keys), daemon=True,
                     name=f"backtest-batch-{batch_id}").start()
    return batch_id


def _run_batch_safely(*args) -> None:
    try:
        run_batch(*args)
    except Exception:   # recorded on the row
        log.exception("all-setups backtest failed")


def run_batch(batch_id: int, start: date, end: date, split: date | None, keys: list[str]) -> dict:
    """Run every job in ``keys`` one after another, then write the Excel file. One failing setup
    is recorded and never stops the others."""
    with _lock:
        jobs = [{"key": k, "label": LABELS[k], "status": "waiting"} for k in keys]
        all_rows: list[dict] = []
        extras: dict[str, dict] = {}
        for i, job in enumerate(jobs, 1):
            job.update(status="running", started_at=datetime.now().isoformat(timespec="seconds"))
            _save(batch_id, jobs=jobs, progress=f"{i}/{len(jobs)} {job['label']}")

            def progress(msg: str, _job=job, _i=i) -> None:
                _job["progress"] = str(msg)[:120]
                try:
                    _save(batch_id, jobs=jobs, progress=f"{_i}/{len(jobs)} {_job['label']}: {_job['progress']}")
                except Exception:
                    pass
            try:
                key = job["key"]
                if key in dict(RULE_JOBS):
                    rows, extra = _run_rule(key, start, end, split, progress)
                else:
                    rows, extra = {"mcx": _run_mcx, "option_spreads": _run_spreads, "spreads_v2": _run_spreads_v2,
                                   "momentum": _run_momentum,
                                   "rsi_fade_mcx": _run_rsi_fade_mcx}[key](start, end, split, progress)
                cost_note = apply_costs(key, rows)
                if cost_note:
                    extra.setdefault("notes", []).append(cost_note)
                taken = [r for r in rows if r.get("shortlisted")]
                job.update(status="done", headline=stats(taken), all_signals=stats(rows),
                           period=_period(taken, split.isoformat() if split else None),
                           costs_included=key in COST_KIND or key in ("option_spreads", "spreads_v2", "trend_day_proxy"))
                # one line per book / setup (7 Dec 2026: also the futures and MCX setups, so the new live
                # variants pullback_wide / breakout_10 show next to the old ones)
                if key in ("spreads_v2", "rsi_fade_proxy", "rsi_fade_mcx", "sweep_proxy", "stock_futures_proxy", "index_futures_proxy",
                           "mcx", "fhm_proxy", "trend_day_proxy"):
                    books: dict[str, list[dict]] = {}
                    for r in taken:
                        books.setdefault(str(r.get("setup") or "?").split(":")[0], []).append(r)
                    job["books"] = {b: stats(v) for b, v in sorted(books.items())}
                job.pop("progress", None)
                extras[key] = extra
                if extra.get("run_id"):
                    job["run_id"] = extra["run_id"]
                all_rows.extend(rows)
            except Exception as exc:
                job.update(status="error", error=f"{type(exc).__name__}: {exc}"[:300])
                extras[job["key"]] = {"error": job["error"]}
            job["finished_at"] = datetime.now().isoformat(timespec="seconds")
            _save(batch_id, jobs=jobs)
        _save(batch_id, progress="writing the Excel file")
        path = os.path.join(export_dir(), f"all-setups-backtest-{batch_id}-{start:%Y%m%d}-{end:%Y%m%d}.xlsx")
        write_workbook(path, build_sheets(jobs, all_rows, extras, start, end, split))
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        summary = {"jobs_done": sum(1 for j in jobs if j["status"] == "done"),
                   "jobs_failed": sum(1 for j in jobs if j["status"] == "error"), "trades": len(all_rows)}
        _save(batch_id, status="done", progress="done", jobs=jobs, summary=summary, file=path,
              finished_at=datetime.now().isoformat(timespec="seconds"))
        return summary


# --- the workbook ---------------------------------------------------------------------------------

STAT_COLUMNS = ["trades", "win_rate", "avg_r", "total_r", "profit_factor", "max_drawdown_r", "sharpe_annual",
                "calmar", "total_inr"]


def build_sheets(jobs: list[dict], rows: list[dict], extras: dict, start: date, end: date,
                 split: date | None) -> list[tuple[str, list[list]]]:
    split_s = split.isoformat() if split else None
    by_key: dict[str, list[dict]] = {}
    for r in rows:
        by_key.setdefault(r["setup_key"], []).append(r)

    summary = [["Setup", "Status", "Costs", *STAT_COLUMNS, "Avg R before costs", "Train trades", "Train avg R",
                "Test trades", "Test avg R", "All signals: trades", "All signals: avg R", "What the numbers are"]]
    for j in jobs:
        h = j.get("headline") or {}
        p = j.get("period") or {}
        a = j.get("all_signals") or {}
        costs = ("included" if j.get("costs_included") else
                 "not modelled (index R)" if j["key"] == "nifty_options_proxy" else None)
        summary.append([j["label"], j["status"] if j["status"] != "error" else f"error: {j.get('error')}", costs,
                        *[h.get(c) for c in STAT_COLUMNS], h.get("avg_r_before_costs"),
                        (p.get("train") or {}).get("trades"), (p.get("train") or {}).get("avg_r"),
                        (p.get("test") or {}).get("trades"), (p.get("test") or {}).get("avg_r"),
                        a.get("trades"), a.get("avg_r"), (extras.get(j["key"]) or {}).get("headline")])
        for book, st in (j.get("books") or {}).items():
            summary.append([f"   {j['label']}: {book}", "book", costs, *[st.get(c) for c in STAT_COLUMNS],
                            st.get("avg_r_before_costs")])

    def grouped(title: str, key: Callable[[dict], str]) -> list[list]:
        out = [["Setup", title, *STAT_COLUMNS]]
        for j in jobs:
            taken = [r for r in by_key.get(j["key"], []) if r.get("shortlisted")]
            for g, st in _groups(taken, key).items():
                out.append([j["label"], g, *[st.get(c) for c in STAT_COLUMNS]])
        return out

    period = [["Setup", "Period", *STAT_COLUMNS]]
    if split_s:
        for j in jobs:
            taken = [r for r in by_key.get(j["key"], []) if r.get("shortlisted")]
            for name, st in (_period(taken, split_s) or {}).items():
                period.append([j["label"], f"{name} ({'before' if name == 'train' else 'from'} {split_s})",
                               *[st.get(c) for c in STAT_COLUMNS]])
    else:
        period.append(["No split date was set for this run.", None])

    path_cols = ["trades_with_mfe", "losers", "reached_0_5r_pct", "reached_1r_pct", "reached_1_5r_pct",
                 "reached_2r_pct", "losers_never_0_5r_pct", "losers_reached_1r_pct", "avg_mfe_r", "avg_mae_r", "reading"]
    paths = [["Setup", "Setup / direction", *path_cols]]
    for j in jobs:
        taken = [r for r in by_key.get(j["key"], []) if r.get("shortlisted")]
        if not any(r.get("mfe_r") is not None for r in taken):
            continue
        paths.append([j["label"], "all", *[path_stats(taken).get(c) for c in path_cols]])
        by_setup: dict[str, list[dict]] = {}
        for r in taken:
            by_setup.setdefault(f"{r.get('setup') or '?'} {r.get('direction') or ''}".strip(), []).append(r)
        for name, rs in sorted(by_setup.items()):
            paths.append([j["label"], name, *[path_stats(rs).get(c) for c in path_cols]])
    if len(paths) == 1:
        paths.append(["No setup in this run recorded how far its trades went (MFE).", None])

    trades = [TRADE_COLUMNS] + [[r.get(c) for c in TRADE_COLUMNS]
                                for r in sorted(rows, key=lambda r: (r["setup_key"], str(r.get("signal_ts"))))]

    notes = [["Setup", "Note"],
             ["All setups", f"Period {start.isoformat()} to {end.isoformat()}"
              + (f", train/test split {split_s}" if split_s else "") + f"; made {datetime.now():%Y-%m-%d %H:%M}."],
             ["All setups", "Headline numbers (Summary, groups) count the trades each live book would take: the "
              "shortlist for rule-engine setups, the sized/allowed trades for MCX, every spread for the spread books. "
              "'All signals' and the Trades sheet (column 'shortlisted') also show the rest."],
             ["All setups", "Rule-engine setups use the live rule set 'current'; each also appears as a run on the "
              "Rule Backtest page. Research books are not included."]]
    left_out = [LABELS[k] for k, _ in JOBS if k in TOO_SLOW and k not in {j["key"] for j in jobs}]
    if left_out:
        notes.append(["All setups", f"Left out because they take too long: {'; '.join(left_out)}. "
                      "Each can be run on its own on the Rule Backtest page."])
    for j in jobs:
        ex = extras.get(j["key"]) or {}
        if ex.get("error"):
            notes.append([j["label"], f"FAILED: {ex['error']}"])
        if ex.get("run_id"):
            notes.append([j["label"], f"Rule Backtest run #{ex['run_id']}"])
        for line in (ex.get("notes") or []):
            notes.append([j["label"], line])
        for line in ex.get("limitations") or []:
            notes.append([j["label"], f"Limitation: {line}"])
    return [("Summary", summary), ("Train vs test", period),
            ("By year", grouped("Year", lambda r: str(r.get("signal_ts") or "?")[:4])),
            ("By regime", grouped("Regime", lambda r: r.get("regime") or "n/a")),
            ("By setup", grouped("Setup / direction", lambda r: f"{r.get('setup') or '?'} {r.get('direction') or ''}".strip())),
            ("By exit", grouped("Exit", lambda r: r.get("exit_reason") or "?")),
            ("How far trades got", paths), ("Trades", trades), ("Notes", notes)]


def _col(n: int) -> str:
    s = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _cell(ref: str, v, header: bool) -> str:
    style = ' s="1"' if header else ""
    if v is None or v == "":
        return ""
    if isinstance(v, bool):
        return f'<c r="{ref}" t="inlineStr"{style}><is><t>{"yes" if v else "no"}</t></is></c>'
    if isinstance(v, (int, float)):
        return f'<c r="{ref}"{style}><v>{v}</v></c>'
    text = escape(str(v)).replace("\x00", "")
    return f'<c r="{ref}" t="inlineStr"{style}><is><t xml:space="preserve">{text}</t></is></c>'


def _sheet_xml(rows: list[list], autofilter: bool = False) -> str:
    width = max((len(r) for r in rows), default=1)
    widths = []
    for c in range(width):
        longest = max((len(str(r[c])) for r in rows if c < len(r) and r[c] is not None), default=8)
        widths.append(min(60, max(8, longest + 2)))
    cols = "".join(f'<col min="{i + 1}" max="{i + 1}" width="{w}" customWidth="1"/>' for i, w in enumerate(widths))
    body = []
    for i, row in enumerate(rows, 1):
        cells = "".join(_cell(f"{_col(c)}{i}", v, i == 1) for c, v in enumerate(row))
        body.append(f'<row r="{i}">{cells}</row>')
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" '
            f'state="frozen"/></sheetView></sheetViews><cols>{cols}</cols><sheetData>{"".join(body)}</sheetData>'
            + (f'<autoFilter ref="A1:{_col(width - 1)}{len(rows)}"/>' if autofilter and len(rows) > 1 else "")
            + '</worksheet>')


def write_workbook(path: str, sheets: list[tuple[str, list[list]]], autofilter: bool = False) -> None:
    """A plain .xlsx (no extra dependency): inline strings, bold header row, frozen header
    (``autofilter``: with filter buttons on it)."""
    names = [escape(n[:31]) for n, _ in sheets]
    ct = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
          '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
          '<Default Extension="xml" ContentType="application/xml"/>'
          '<Override PartName="/xl/workbook.xml" '
          'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
          '<Override PartName="/xl/styles.xml" '
          'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
          + "".join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
                    'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                    for i in range(1, len(sheets) + 1)) + '</Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
            'officeDocument" Target="xl/workbook.xml"/></Relationships>')
    wb = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
          '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
          'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
          + "".join(f'<sheet name="{n}" sheetId="{i}" r:id="rId{i}"/>' for i, n in enumerate(names, 1))
          + '</sheets></workbook>')
    wb_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
               '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
               + "".join(f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                         f'relationships/worksheet" Target="worksheets/sheet{i}.xml"/>'
                         for i in range(1, len(sheets) + 1))
               + f'<Relationship Id="rId{len(sheets) + 1}" Type="http://schemas.openxmlformats.org/officeDocument/'
                 '2006/relationships/styles" Target="styles.xml"/></Relationships>')
    styles = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
              '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
              '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
              '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
              '<fills count="2"><fill><patternFill patternType="none"/></fill>'
              '<fill><patternFill patternType="gray125"/></fill></fills>'
              '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
              '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
              '<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
              '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/></cellXfs>'
              '</styleSheet>')
    tmp = path + ".tmp"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", ct)
        z.writestr("_rels/.rels", rels)
        z.writestr("xl/workbook.xml", wb)
        z.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        z.writestr("xl/styles.xml", styles)
        for i, (_, rows) in enumerate(sheets, 1):
            z.writestr(f"xl/worksheets/sheet{i}.xml", _sheet_xml(rows, autofilter))
    os.replace(tmp, path)
