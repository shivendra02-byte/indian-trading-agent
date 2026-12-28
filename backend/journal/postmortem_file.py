"""Weekly post-mortems as a downloadable Excel file (asked 10 Dec 2026).

``write_postmortem(item)`` (the live post-mortem, ``postmortem.get_postmortem``) and
``write_research_postmortem(item)`` (``research_postmortems`` row) build a plain .xlsx with
``backtest.batch.write_workbook`` (no extra dependency) in the export folder and return its path.
Read-only: the stored review is not changed.

Live sheets: Review (the AI text, line by line, with the week's header), Books (this week and the
rolling 8 weeks, incl. option spreads, momentum and the live total since 15 Dec 2026), Spreads and momentum, By setup, By regime, By stage, By exit, MCX by commodity (rolling, 14 Dec 2026), Live vs backtest, Your execution,
Your trades vs system, Adherence, Trades. Research: Review, Strategies, Details.
"""

from __future__ import annotations

import os
from typing import Any, Iterable

from backend.backtest.batch import export_dir, write_workbook

STAT_HEADER = ["Trades", "Days", "Win %", "Avg R", "Total R", "Profit factor", "Avg MFE R", "Avg MAE R",
               "₹", "₹ per R lost", "₹ per R won", "Enough evidence"]


def _stat_cells(s: dict | None) -> list:
    s = s or {}
    n = s.get("n") or 0
    avg = s.get("avg_r")
    return [n, s.get("days"), s.get("win_rate"), avg, round(avg * n, 2) if avg is not None and n else None,
            s.get("profit_factor"), s.get("avg_mfe_r"), s.get("avg_mae_r"), s.get("pnl_rupees"),
            s.get("rupees_per_r_loss"), s.get("rupees_per_r_win"), s.get("evidence") if "evidence" in s else s.get("sufficient")]


def stats_sheet(label: str, groups: dict | None) -> list[list]:
    rows = [[label, *STAT_HEADER]]
    for k, v in (groups or {}).items():
        if isinstance(v, dict):
            rows.append([k, *_stat_cells(v)])
    return rows


def _flatten(value: Any, prefix: str = "") -> Iterable[tuple[str, Any]]:
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _flatten(v, f"{prefix}.{k}" if prefix else str(k))
    elif isinstance(value, list) and value and all(isinstance(x, dict) for x in value):
        for i, x in enumerate(value, 1):
            yield from _flatten(x, f"{prefix}[{i}]")
    elif isinstance(value, list):
        yield prefix, ", ".join(str(x) for x in value)
    else:
        yield prefix, value


def kv_sheet(value: Any) -> list[list]:
    return [["Item", "Value"], *[[k, v] for k, v in _flatten(value)]]


def review_sheet(header: list[tuple[str, Any]], text: str | None) -> list[list]:
    rows: list[list] = [["Weekly review", ""], *[[k, v] for k, v in header], ["", ""]]
    rows += [[line, ""] for line in (text or "No AI review stored for this week.").splitlines()]
    return rows


def _week_label(item: dict) -> str:
    return f"{item.get('week_start')} to {item.get('week_end')}"


def postmortem_sheets(item: dict) -> list[tuple[str, list[list]]]:
    s = item.get("summary") or {}
    rolling = s.get("rolling") or {}
    header = [("Week", _week_label(item)), ("Built", item.get("created_at")),
              ("Rule version", s.get("rule_version")), ("Closed trades", s.get("closed")),
              ("AI review", item.get("ai_status")), ("AI model", item.get("ai_model")),
              ("Evidence rule", f"{s.get('min_sample')} trades on {s.get('min_days')} days before ratios count"),
              ("Retired-book closes (left out of every number)",
               (s.get("retired_closes") or {}).get("n"))]
    books = [["Book", "Period", *STAT_HEADER]]
    for period, src in (("this week", s.get("books")), (f"last {rolling.get('weeks', 8)} weeks", rolling.get("books")),
                        ("previous 4 weeks", s.get("previous_4_weeks"))):
        for name, st in (src or {}).items():
            if isinstance(st, dict) and "n" in st:
                books.append([name, period, *_stat_cells(st)])
    other = s.get("other_books") or {}
    names = other.get("labels") or {}
    for period, key in (("this week", "week"), (f"last {rolling.get('weeks', 8)} weeks", "rolling")):
        for name, st in (other.get(key) or {}).items():
            books.append([names.get(name, name), period, *_stat_cells(st)])
    if other.get("error"):
        books.append([f"Option spreads, momentum and EWMA could not be read: {other['error']}"])
    if other.get("note"):
        books.append([other["note"]])
    other_keys = ["signal_date", "exit_ts", "book", "symbol", "setup", "direction", "regime", "exit_reason", "pnl_r",
                  "pnl_rupees"]
    other_sheet = stats_sheet("Last 8 weeks", other.get("rolling_by_kind")) + [[""], other_keys] + [
        [names.get(t.get(k), t.get(k)) if k == "book" else t.get(k) for k in other_keys]
        for t in other.get("trades") or []]
    lvb = [["Segment", "Verdict", "Backtest run", "Same rules as live", "Backtest trades", "Backtest win %",
            "Backtest avg R", "Live trades", "Live days", "Live win %", "Live avg R", "Win % range", "Avg R range",
            "Costs", "Backtest avg R before costs"]]
    for seg, v in (s.get("live_vs_backtest") or {}).items():
        b, live = v.get("backtest") or {}, v.get("live") or {}
        lvb.append([seg, v.get("verdict"), v.get("backtest_run"), v.get("same_rules_as_live"), b.get("n"),
                    b.get("win_rate"), b.get("avg_r"), live.get("n"), live.get("days"), live.get("win_rate"),
                    live.get("avg_r"), "–".join(map(str, v.get("win_rate_range") or [])) or None,
                    "–".join(map(str, v.get("avg_r_range") or [])) or None,
                    {"after_costs": "after costs (both sides)"}.get(v.get("basis"), "before costs"),
                    (v.get("backtest_before_costs") or {}).get("avg_r")])
    trade_keys = ["signal_ts", "segment", "symbol", "setup", "direction", "book", "stage", "decision", "regime",
                  "score", "entry", "stop", "target", "fill_ts", "exit_ts", "exit_reason", "pnl_r", "mfe_r", "mae_r",
                  "pnl_rupees", "tags", "user_action", "user_fill_price", "user_exit_price", "user_r", "deviation_r",
                  "user_tag", "user_note", "reject_reason"]
    trades = [trade_keys] + [[", ".join(t.get(k) or []) if k == "tags" else t.get(k) for k in trade_keys]
                             for t in item.get("trades") or []]
    return [
        ("Review", review_sheet(header, item.get("ai_review"))),
        ("Books", books),
        ("Spreads and momentum", other_sheet),
        ("By setup", stats_sheet("Setup", s.get("by_setup_all"))),
        ("By regime", stats_sheet("Regime", s.get("by_regime"))),
        ("By stage", stats_sheet("Stage", s.get("by_stage"))),
        ("By exit", stats_sheet("Exit", s.get("by_exit"))),
        ("MCX by commodity", stats_sheet("Commodity · setup", (rolling.get("mcx_by_commodity_setup") or {}).get("all"))),
        ("Rolling by setup", stats_sheet("Setup", rolling.get("by_setup_all"))),
        ("Live vs backtest", lvb),
        ("Your execution", kv_sheet(s.get("your_execution") or {})),
        ("Your trades vs system", kv_sheet(s.get("your_trades_vs_system") or {})),
        ("Adherence", kv_sheet(s.get("adherence") or {})),
        ("Trades", trades),
    ]


def research_sheets(item: dict) -> list[tuple[str, list[list]]]:
    s = item.get("summary") or {}
    header = [("Week", _week_label(item)), ("Built", item.get("created_at")),
              ("AI review", item.get("ai_status")), ("AI model", item.get("ai_model"))]
    strat = [["Strategy", "Period", *STAT_HEADER]]
    for key, v in (s.get("strategies") or {}).items():
        for period, st in (v or {}).items():
            if isinstance(st, dict) and "n" in st:
                strat.append([key, period, *_stat_cells(st)])
    return [("Review", review_sheet(header, item.get("ai_review"))), ("Strategies", strat),
            ("Details", kv_sheet({k: v for k, v in s.items()}))]


def _write(name: str, sheets: list[tuple[str, list[list]]]) -> str:
    path = os.path.join(export_dir(), name)
    write_workbook(path, sheets)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def write_postmortem(item: dict) -> str:
    return _write(f"postmortem-{item['week_start']}.xlsx", postmortem_sheets(item))


def write_research_postmortem(item: dict) -> str:
    return _write(f"research-postmortem-{item['week_start']}.xlsx", research_sheets(item))
