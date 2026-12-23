"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Download, Loader2, Play, RefreshCw, Trash2 } from "lucide-react";
import { toast } from "sonner";
import {
  deleteFinishedRuleBacktests,
  deleteRuleBacktest,
  downloadBacktestHistory,
  getHistoryProgress,
  getRuleBacktest,
  getRuleSets,
  listRuleBacktests,
  startRuleBacktest,
} from "@/lib/api";
import {
  DEFAULT_PERIOD, PeriodFilter, describeRange, loadPeriod, periodRange, savePeriod, type Period, type Range,
} from "@/components/PeriodFilter";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { errorMessage } from "@/lib/utils";
import { BatchBacktestCard } from "@/components/backtest/BatchBacktestCard";
import { OptionBuyingV2, type OptionBuyingV2Summary } from "@/components/backtest/OptionBuyingV2";

const PERIOD_KEY = "rule-backtests.period";

type Stats = {
  n: number;
  sufficient: boolean;
  win_rate?: number;
  avg_r?: number;
  profit_factor?: number | null;
  total_r?: number;
  max_drawdown_r?: number;
  trailing_avg_r?: number | null;
  fixed_avg_r?: number | null;
  sized_total_r?: number;          // volatility sizing (9 Dec 2026): R x size multiplier
  sized_max_drawdown_r?: number;
  sharpe_trade?: number | null;
  sharpe_annual?: number | null;
  sortino_annual?: number | null;
  calmar?: number | null;
};
type Funnel = {
  counts: Record<string, number>;
  regime_days: Record<string, number>;
  rejections: Record<string, Record<string, number>>;
};
type RunRow = {
  id: number;
  created_at: string;
  segment: string;
  rule_set: string;
  rule_version: string | null;
  start_date: string;
  end_date: string;
  status: string;
  progress: string | null;
  headline: Stats | null;
  trades: number | null;
  options?: { daily_only?: boolean; split_date?: string | null };
};
type PeriodBlock = {
  groups: Record<string, Stats>;
  by_setup: Record<string, Stats>;
  by_score_band: Record<string, Stats>;
};
type TrendDays = {
  days: number;
  trades?: number;
  winning_days_pct?: number;
  avg_r_per_trade?: number;
  margin_r?: number | null;
  avg_r_per_day?: number;
  total_r?: number;
  worst_day_r?: number;
  best_day_r?: number;
};
type ReclaimBlock = {
  trades: number;
  still_open: number;
  months?: number;
  win_rate?: number;
  avg_r?: number;
  margin_r?: number | null;
  profit_factor?: number | null;
  total_r?: number;
  avg_cost_r?: number;
};
type Reclaim = {
  groups: Record<string, ReclaimBlock>;
  checks: { check: string; result: string; ok: boolean }[];
  passed: boolean | null;
};
type TurnBlock = { trades: number; win_rate?: number; avg_r?: number; margin_r?: number | null; profit_factor?: number | null; total_r?: number; avg_cost_r?: number };
type TurningPoints = {
  rows: { name: string; split: string | null; control: boolean; passed: boolean | null; failed: string[]; all: TurnBlock; before?: TurnBlock; after?: TurnBlock }[];
};
type Round2 = {
  split: string;
  recent: string;
  rows: { name: string; control: boolean; passed: boolean | null; failed: string[]; old: TurnBlock; first: TurnBlock; second: TurnBlock; recent: TurnBlock }[];
};
type PeriodStats = { all: Stats; before?: Stats; after?: Stats };
type EarlyPair = { n: number; with_avg_r: number | null; without_avg_r: number | null; closed_early: number };
type EarlyPeriods = { all: EarlyPair; before?: EarlyPair; after?: EarlyPair };
type Summary = {
  candidates: number;
  trades: number;
  no_fill: number;
  symbols: number;
  groups: Record<string, Stats>;
  after_costs?: { bps_per_side: number; groups: Record<string, Stats> };
  selection_gap?: { bps_per_side: number; rows: Record<string, PeriodStats> };
  early_exit?: Record<string, EarlyPeriods>;
  relative_strength?: Record<string, PeriodStats>;
  by_setup: Record<string, Stats>;
  by_regime: Record<string, Stats>;
  by_exit: Record<string, Stats>;
  by_setup_regime?: Record<string, Stats>;
  by_data?: Record<string, Stats>;
  by_year?: Record<string, Stats>;
  by_stop_type?: Record<string, Stats>;
  by_vol_state?: Record<string, Stats>;
  gap_stops_by_setup?: Record<string, Stats>;
  trend_days?: Record<string, TrendDays>;
  orb15_days?: Record<string, TrendDays>;
  volume_reclaim?: Reclaim;
  turning_points?: TurningPoints;
  bottoms_round2?: Round2;
  option_buying_v2?: OptionBuyingV2Summary;
  untested?: string[];
  soft_checks: Record<string, { passed: Stats; failed: Stats }>;
  limitations: string[];
  funnel?: Funnel;
  exit_mode?: string;
  by_score_band?: Record<string, Stats>;
  by_period?: { train: PeriodBlock; test: PeriodBlock; split_date: string };
  stacked_signals?: number;
  one_open_trade_per_instrument?: boolean;
};
type RunDetail = RunRow & { summary: Summary | null };
type HistoryProgress = {
  status: "idle" | "starting" | "running" | "done" | "error";
  done?: number;
  total?: number;
  current?: string | null;
  candles_saved?: number;
  errors?: string[];
  message?: string | null;
  eta_s?: number | null;
  finished_at?: string | null;
};

const SEGMENT_LABEL: Record<string, string> = {
  winner_dip: "Dip in a winner (daily, cash) — live",
  sector_leaders: "Sector leaders (trending sector, top-3 stock, daily, cash) — shadow",
  stock_futures_proxy: "Stock futures 1H: pullback, breakout, range, 10-bar breakout — shadow (pullback wide retired)",
  index_futures_proxy: "Index futures 1H (NIFTY/BANKNIFTY): same setups — shadow",
  sweep_proxy: "Liquidity sweep + reclaim, range only (stock futures 1H; MCX in the MCX replay) — live",
  trend_day_proxy: "Trend-day futures (NIFTY/BANKNIFTY + 3 stocks, 10-min, out by 15:15) — backtest only",
  orb15_proxy: "Opening range 30 min, 15-min entry: first breakout vs retest — backtest only",
  volume_reclaim: "High-volume candle reclaim (daily, cash) vs normal volume — backtest only",
  turning_points: "Tops and bottoms: RSI divergence with / without ADX (daily + 1H) — backtest only",
  bottoms_round2: "Daily bottoms, round 2: six versions on 2016–2026 — backtest only",
  nifty_options_proxy: "NIFTY option buying (5-min): v2 pullback books on real premiums — shadow",
};

// Rule sets that only ever tested a retired strategy.
const RETIRED_RULE_SET = /^(vcp|reversal|orb)_/;

function formatEta(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return "";
  if (seconds < 60) return `about ${seconds}s left`;
  return `about ${Math.round(seconds / 60)} min left`;
}

function HistoryBar({ p }: { p: HistoryProgress }) {
  if (p.status === "idle") return null;
  const total = p.total ?? 0;
  const done = p.done ?? 0;
  const pctDone = total ? Math.round((100 * done) / total) : 0;
  return (
    <Card>
      <CardContent className="space-y-2 pt-6 text-sm">
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-medium">History download</span>
          {p.status === "running" || p.status === "starting" ? (
            <Loader2 className="h-4 w-4 animate-spin" />
          ) : null}
          <span className={p.status === "error" ? "text-red-600" : p.status === "done" ? "text-emerald-600" : "text-muted-foreground"}>
            {p.status === "starting" && "starting…"}
            {p.status === "running" && `${done} / ${total} instruments${p.current ? ` · ${p.current}` : ""}`}
            {p.status === "done" && `finished · ${total} instruments`}
            {p.status === "error" && `failed: ${p.message ?? "unknown error"}`}
          </span>
          <span className="ml-auto text-xs text-muted-foreground">
            {(p.candles_saved ?? 0).toLocaleString("en-IN")} candles saved
            {p.status === "running" && p.eta_s ? ` · ${formatEta(p.eta_s)}` : ""}
          </span>
        </div>
        <div className="h-2 w-full overflow-hidden rounded bg-muted">
          <div
            className={`h-full ${p.status === "error" ? "bg-red-600" : "bg-emerald-600"}`}
            style={{ width: `${p.status === "done" ? 100 : pctDone}%` }}
          />
        </div>
        {p.errors && p.errors.length > 0 && (
          <p className="text-xs text-amber-600">Failed: {p.errors.join(", ")}</p>
        )}
      </CardContent>
    </Card>
  );
}
const GROUP_LABEL: Record<string, string> = {
  shortlisted: "Shortlisted (top picks per scan)",
  passed_all_rules: "Passed all rules",
  all_trackable: "All trackable (incl. soft rejects)",
  shadow_setups: "Shadow setups (not in the groups above)",
};

function isoDaysAgo(days: number): string {
  const d = new Date();
  d.setDate(d.getDate() - days);
  return d.toISOString().slice(0, 10);
}

function StatCells({ s }: { s: Stats | undefined | null }) {
  if (!s || s.n === 0) {
    return <td className="px-2 py-1 text-muted-foreground" colSpan={9}>no closed trades</td>;
  }
  const tone = (s.avg_r ?? 0) > 0 ? "text-emerald-600" : (s.avg_r ?? 0) < 0 ? "text-red-600" : "";
  return (
    <>
      <td className="px-2 py-1 text-right">
        {s.n}
        {!s.sufficient && <span className="ml-1 text-amber-600">*</span>}
      </td>
      <td className="px-2 py-1 text-right">{s.win_rate}%</td>
      <td className={`px-2 py-1 text-right ${tone}`}>{s.avg_r}R</td>
      <td className="px-2 py-1 text-right">{s.profit_factor ?? "—"}</td>
      <td className="px-2 py-1 text-right">
        {s.total_r}R
        {s.sized_total_r != null && (
          <span className="block text-[10px] text-muted-foreground" title="R x the volatility size multiplier">sized {s.sized_total_r}R</span>
        )}
      </td>
      <td className="px-2 py-1 text-right">
        {s.max_drawdown_r}R
        {s.sized_max_drawdown_r != null && (
          <span className="block text-[10px] text-muted-foreground">sized {s.sized_max_drawdown_r}R</span>
        )}
      </td>
      <td className="px-2 py-1 text-right" title={`per trade ${s.sharpe_trade ?? "—"}`}>{s.sharpe_annual ?? "—"}</td>
      <td className="px-2 py-1 text-right">{s.sortino_annual ?? "—"}</td>
      <td className="px-2 py-1 text-right">{s.calmar ?? "—"}</td>
    </>
  );
}

/** One row per group, or "before / after the split" rows when the run has a split date. */
function periodRows(rows: Record<string, PeriodStats>): [string, Stats | undefined][] {
  return Object.entries(rows).flatMap(([label, p]): [string, Stats | undefined][] =>
    p.after ? [[`${label} · before the split`, p.before], [`${label} · after the split`, p.after]] : [[label, p.all]],
  );
}

function fmtR(v: number | null | undefined): string {
  return v === null || v === undefined ? "—" : `${v >= 0 ? "+" : ""}${v.toFixed(3)}R`;
}

function EarlyExitTable({ rows }: { rows: Record<string, EarlyPeriods> }) {
  const lines = Object.entries(rows).flatMap(([group, p]): [string, EarlyPair][] =>
    p.after && p.before ? [[`${group} · before the split`, p.before], [`${group} · after the split`, p.after]] : [[group, p.all]],
  );
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-xs">
        <thead className="text-muted-foreground">
          <tr>
            <th className="px-2 py-1 text-left font-medium">Trades</th>
            <th className="px-2 py-1 text-right font-medium">Count</th>
            <th className="px-2 py-1 text-right font-medium">Closed early</th>
            <th className="px-2 py-1 text-right font-medium">Avg with</th>
            <th className="px-2 py-1 text-right font-medium">Avg without</th>
          </tr>
        </thead>
        <tbody>
          {lines.map(([label, x]) => (
            <tr key={label} className="border-t">
              <td className="px-2 py-1">{label}</td>
              <td className="px-2 py-1 text-right">{x.n}</td>
              <td className="px-2 py-1 text-right">{x.closed_early}</td>
              <td className="px-2 py-1 text-right">{fmtR(x.with_avg_r)}</td>
              <td className="px-2 py-1 text-right">{fmtR(x.without_avg_r)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function StatsTable({ rows }: { rows: [string, Stats | undefined][] }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-xs">
        <thead className="text-muted-foreground">
          <tr>
            <th className="px-2 py-1 text-left font-medium">Group</th>
            <th className="px-2 py-1 text-right font-medium">Trades</th>
            <th className="px-2 py-1 text-right font-medium">Win</th>
            <th className="px-2 py-1 text-right font-medium">Avg</th>
            <th className="px-2 py-1 text-right font-medium">PF</th>
            <th className="px-2 py-1 text-right font-medium">Total</th>
            <th className="px-2 py-1 text-right font-medium">Max DD</th>
            <th className="px-2 py-1 text-right font-medium" title="Annualised from the daily R curve; hover a value for the per-trade figure">Sharpe</th>
            <th className="px-2 py-1 text-right font-medium" title="Annualised; only losing days count as risk">Sortino</th>
            <th className="px-2 py-1 text-right font-medium" title="R per year divided by the max drawdown in R">Calmar</th>
          </tr>
        </thead>
        <tbody>
          {rows.map(([label, s]) => (
            <tr key={label} className="border-t">
              <td className="px-2 py-1">{label}</td>
              <StatCells s={s} />
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const FUNNEL_LABEL: Record<string, string> = {
  trading_days: "Trading days in range",
  days_skipped_rbi_budget: "Days skipped: RBI/Budget inside the hold",
  days_skipped_no_nifty_history: "Days skipped: not enough NIFTY history",
  bars_evaluated: "Hourly bars checked",
  bars_skipped_last_minutes: "Bars skipped: entry would be in the last minutes",
  stock_days_evaluated: "Stock-days checked",
  stock_days_skipped_history_or_turnover: "Stock-days skipped: history or turnover",
  candidates_rejected: "Setup checks rejected",
  candidates_trackable: "Candidates tracked",
  candidates_valid: "Candidates passing every rule",
  candidates_without_forward_bars: "Candidates without later bars",
};

function FunnelView({ f }: { f: Funnel }) {
  const counts = Object.entries(f.counts);
  const regimes = Object.entries(f.regime_days);
  return (
    <div className="space-y-2">
      <p className="text-xs font-medium">Funnel: where candidates drop out</p>
      <div className="grid gap-1 text-xs sm:grid-cols-2">
        {counts.map(([k, v]) => (
          <div key={k} className="flex justify-between border-b py-0.5">
            <span className="text-muted-foreground">{FUNNEL_LABEL[k] ?? k}</span>
            <span className="font-medium">{v.toLocaleString("en-IN")}</span>
          </div>
        ))}
      </div>
      {regimes.length > 0 && (
        <p className="text-xs text-muted-foreground">
          Market regime on the days checked: {regimes.map(([r, n]) => `${r} ${n}`).join(" · ")}
        </p>
      )}
      {Object.entries(f.rejections).map(([setup, reasons]) => (
        <div key={setup} className="text-xs">
          <p className="font-medium">{setup}</p>
          <ul className="pl-4 text-muted-foreground">
            {Object.entries(reasons).map(([reason, n]) => (
              <li key={reason} className="flex justify-between gap-2">
                <span>{reason}</span>
                <span>{n.toLocaleString("en-IN")}</span>
              </li>
            ))}
          </ul>
        </div>
      ))}
    </div>
  );
}

function PeriodView({ p }: { p: { train: PeriodBlock; test: PeriodBlock; split_date: string } }) {
  const half = (name: string, b: PeriodBlock) => [
    ...Object.entries(GROUP_LABEL)
      .filter(([k]) => k !== "shadow_setups")
      .map(([k, label]) => [`${name}: ${label}`, b.groups[k]] as [string, Stats | undefined]),
  ];
  const setups = Array.from(new Set([...Object.keys(p.train.by_setup), ...Object.keys(p.test.by_setup)])).sort();
  const bands = Array.from(new Set([...Object.keys(p.train.by_score_band), ...Object.keys(p.test.by_score_band)])).sort();
  return (
    <div className="space-y-2 rounded border p-2">
      <p className="text-xs font-medium">Train (before {p.split_date}) vs test (from {p.split_date})</p>
      <StatsTable rows={[...half("Train", p.train), ...half("Test", p.test)]} />
      <p className="text-xs font-medium">By setup</p>
      <StatsTable rows={setups.flatMap((k) => [[`${k} · train`, p.train.by_setup[k]], [`${k} · test`, p.test.by_setup[k]]] as [string, Stats | undefined][])} />
      <p className="text-xs font-medium">By score band</p>
      <StatsTable rows={bands.flatMap((k) => [[`${k} · train`, p.train.by_score_band[k]], [`${k} · test`, p.test.by_score_band[k]]] as [string, Stats | undefined][])} />
    </div>
  );
}

function DaysTable({ rows, title, note }: { rows: Record<string, TrendDays>; title: string; note: string }) {
  const withMargin = Object.values(rows).some((d) => d.margin_r !== undefined);
  const r = (v: number | undefined) => (v === undefined ? "—" : `${v > 0 ? "+" : ""}${v}`);
  return (
    <div>
      <p className="mb-1 text-xs font-medium">{title}</p>
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead>
            <tr className="text-left text-muted-foreground">
              {["Group", "Days", "Trades", "Winning days", "Avg R a trade", ...(withMargin ? ["± luck"] : []), "Avg R a day", "Total R", "Worst day", "Best day"].map((h) => (
                <th key={h} className="whitespace-nowrap py-1 pr-3 font-medium">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {Object.entries(rows).map(([name, d]) => (
              <tr key={name} className="border-t">
                <td className="py-1 pr-3">{name}</td>
                <td className="py-1 pr-3">{d.days}</td>
                <td className="py-1 pr-3">{d.trades ?? "—"}</td>
                <td className="py-1 pr-3">{d.winning_days_pct === undefined ? "—" : `${d.winning_days_pct}%`}</td>
                <td className="py-1 pr-3">{r(d.avg_r_per_trade)}</td>
                {withMargin && <td className="py-1 pr-3">{d.margin_r == null ? "—" : `±${d.margin_r}`}</td>}
                <td className="py-1 pr-3">{r(d.avg_r_per_day)}</td>
                <td className="py-1 pr-3">{r(d.total_r)}</td>
                <td className="py-1 pr-3">{r(d.worst_day_r)}</td>
                <td className="py-1 pr-3">{r(d.best_day_r)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="mt-1 text-xs text-muted-foreground">
        {note}
      </p>
    </div>
  );
}

function TurningPointsTable({ v }: { v: TurningPoints }) {
  const r = (b?: TurnBlock) => (b?.avg_r == null ? "—" : `${b.avg_r > 0 ? "+" : ""}${b.avg_r} (${b.trades})`);
  return (
    <div className="space-y-2">
      <p className="text-xs font-medium">Tops and bottoms: average R a trade after costs (trades)</p>
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead>
            <tr className="text-left text-muted-foreground">
              {["Version", "Whole period", "± luck", "Win rate", "Profit factor", "Total R", "Costs a trade", "Before split", "After split", "Verdict"].map((h) => (
                <th key={h} className="whitespace-nowrap py-1 pr-3 font-medium">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {v.rows.map((x) => (
              <tr key={x.name} className={`border-t align-top ${x.control ? "text-muted-foreground" : ""}`}>
                <td className="py-1 pr-3">{x.name}</td>
                <td className="py-1 pr-3 font-medium">{r(x.all)}</td>
                <td className="py-1 pr-3">{x.all.margin_r == null ? "—" : `±${x.all.margin_r}`}</td>
                <td className="py-1 pr-3">{x.all.win_rate == null ? "—" : `${x.all.win_rate}%`}</td>
                <td className="py-1 pr-3">{x.all.profit_factor ?? "—"}</td>
                <td className="py-1 pr-3">{x.all.total_r ?? "—"}</td>
                <td className="py-1 pr-3">{x.all.avg_cost_r == null ? "—" : `${x.all.avg_cost_r}R`}</td>
                <td className="py-1 pr-3">{r(x.before)}</td>
                <td className="py-1 pr-3">{r(x.after)}</td>
                <td className={`py-1 pr-3 ${x.passed ? "text-emerald-600" : x.passed === false ? "text-red-600" : ""}`}>
                  {x.control ? "—" : x.passed === null ? "set a split date" : x.passed ? "passes" : `fails: ${x.failed.join("; ")}`}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="text-xs text-muted-foreground">Daily splits on the run&apos;s split date (use 2025-06-01); 1H on 2026-06-01.</p>
    </div>
  );
}

function Round2Table({ v }: { v: Round2 }) {
  const r = (b: TurnBlock) => (b.avg_r == null ? "—" : `${b.avg_r > 0 ? "+" : ""}${b.avg_r} (${b.trades})`);
  return (
    <div className="space-y-2">
      <p className="text-xs font-medium">Daily bottoms, round 2: average R a trade after costs (trades)</p>
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead>
            <tr className="text-left text-muted-foreground">
              {["Version", "2016–2023", "± luck", "Win rate", "Profit factor", "Total R", "2016–2019", "2020–2023", "2024 on", "Verdict"].map((h) => (
                <th key={h} className="whitespace-nowrap py-1 pr-3 font-medium">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {v.rows.map((x) => (
              <tr key={x.name} className={`border-t align-top ${x.control ? "text-muted-foreground" : ""}`}>
                <td className="py-1 pr-3">{x.name}</td>
                <td className="py-1 pr-3 font-medium">{r(x.old)}</td>
                <td className="py-1 pr-3">{x.old.margin_r == null ? "—" : `±${x.old.margin_r}`}</td>
                <td className="py-1 pr-3">{x.old.win_rate == null ? "—" : `${x.old.win_rate}%`}</td>
                <td className="py-1 pr-3">{x.old.profit_factor ?? "—"}</td>
                <td className="py-1 pr-3">{x.old.total_r ?? "—"}</td>
                <td className="py-1 pr-3">{r(x.first)}</td>
                <td className="py-1 pr-3">{r(x.second)}</td>
                <td className="py-1 pr-3">{r(x.recent)}</td>
                <td className={`py-1 pr-3 ${x.passed ? "text-emerald-600" : x.passed === false ? "text-red-600" : ""}`}>
                  {x.control ? "—" : x.passed ? "passes" : `fails: ${x.failed.join("; ")}`}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="text-xs text-muted-foreground">
        2016–2023 decides; 2024 on only has to be profitable. The luck margin is wider than usual because six versions are tested together.
      </p>
    </div>
  );
}

function ReclaimTable({ v }: { v: Reclaim }) {
  const r = (x: number | null | undefined) => (x == null ? "—" : `${x > 0 ? "+" : ""}${x}`);
  return (
    <div className="space-y-2">
      <p className="text-xs font-medium">High-volume candle reclaim against its control, after costs</p>
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead>
            <tr className="text-left text-muted-foreground">
              {["Group", "Trades", "Still open", "Win rate", "Avg R a trade", "± luck", "Profit factor", "Total R", "Costs a trade"].map((h) => (
                <th key={h} className="whitespace-nowrap py-1 pr-3 font-medium">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {Object.entries(v.groups).map(([name, b]) => (
              <tr key={name} className="border-t">
                <td className="py-1 pr-3">{name}</td>
                <td className="py-1 pr-3">{b.trades}</td>
                <td className="py-1 pr-3">{b.still_open}</td>
                <td className="py-1 pr-3">{b.win_rate === undefined ? "—" : `${b.win_rate}%`}</td>
                <td className="py-1 pr-3">{r(b.avg_r)}</td>
                <td className="py-1 pr-3">{b.margin_r == null ? "—" : `±${b.margin_r}`}</td>
                <td className="py-1 pr-3">{b.profit_factor ?? "—"}</td>
                <td className="py-1 pr-3">{r(b.total_r)}</td>
                <td className="py-1 pr-3">{b.avg_cost_r === undefined ? "—" : `${b.avg_cost_r}R`}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {v.passed === null ? (
        <p className="text-xs text-amber-600">Set a split date (2025-01-01) to judge this: the pass bar only counts signals after it.</p>
      ) : (
        <div className="text-xs">
          <p className={v.passed ? "font-medium text-emerald-600" : "font-medium text-red-600"}>
            {v.passed ? "Passes every check after the split" : "Does not pass after the split"}
          </p>
          <ul className="pl-4">
            {v.checks.map((c) => (
              <li key={c.check}>{c.ok ? "✓" : "✗"} {c.check}: {c.result}</li>
            ))}
          </ul>
        </div>
      )}
      <p className="text-xs text-muted-foreground">
        “± luck” is how far the average could move by chance alone, counting each month&apos;s signals as one bet. A lead over the control smaller than that proves little.
      </p>
    </div>
  );
}

function RunDetailCard({ run }: { run: RunDetail }) {
  const s = run.summary;
  if (!s) return null;
  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="text-sm">
          #{run.id} · {SEGMENT_LABEL[run.segment] ?? run.segment} · {run.rule_set}
          {run.options?.daily_only ? " · daily bars only" : ""}
          {run.options?.split_date ? ` · split ${run.options.split_date}` : ""}{" "}
          <span className="font-normal text-muted-foreground">
            ({run.rule_version}) · {run.start_date} → {run.end_date} · {s.symbols} stocks · {s.candidates} candidates,{" "}
            {s.no_fill} not filled
          </span>
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-4">
        <StatsTable
          rows={Object.entries(GROUP_LABEL)
            .filter(([k]) => k !== "shadow_setups" || s.groups[k])
            .map(([k, label]) => [label, s.groups[k]])}
        />
        {s.one_open_trade_per_instrument && (
          <p className="text-xs text-muted-foreground">
            One open trade per instrument: {s.stacked_signals ?? 0} signals on a stock already in a trade were left out.
          </p>
        )}
        {s.after_costs && (
          <div>
            <p className="mb-1 text-xs font-medium">Shortlisted trades after costs ({s.after_costs.bps_per_side} bps a side)</p>
            <StatsTable rows={Object.entries(s.after_costs.groups)} />
            <p className="mt-1 text-xs text-muted-foreground">
              The other tables are before costs. Compare rule sets on &quot;After the split&quot; here.
            </p>
          </div>
        )}
        {s.selection_gap && Object.keys(s.selection_gap.rows).length > 0 && (
          <div>
            <p className="mb-1 text-xs font-medium">
              Picked vs every signal, after costs ({s.selection_gap.bps_per_side} bps a side)
            </p>
            <StatsTable rows={periodRows(s.selection_gap.rows)} />
            <p className="mt-1 text-xs text-muted-foreground">
              Every closed trackable trade by how far it got. If trades that were not picked, or failed a check,
              do better than the picked ones after the split too, that check or the ranking is the problem.
            </p>
          </div>
        )}
        {s.relative_strength && (
          <div>
            <p className="mb-1 text-xs font-medium">Relative-strength filter: trades it kept and removed (before costs)</p>
            <StatsTable rows={periodRows(s.relative_strength)} />
          </div>
        )}
        {s.early_exit && (
          <div>
            <p className="mb-1 text-xs font-medium">Early exit: the same trades with and without it (before costs)</p>
            <EarlyExitTable rows={s.early_exit} />
          </div>
        )}
        {s.trend_days && (
          <DaysTable
            rows={s.trend_days}
            title="By trend day, after costs (the trades of one day are one bet)"
            note="Worth a live trial only if the test half is positive after costs on at least 30 trend days and beats the control."
          />
        )}
        {s.orb15_days && (
          <DaysTable
            rows={s.orb15_days}
            title="Opening range by version and side, after costs (each day counts once)"
            note="A version and side passes only if it makes money in both periods and, after the split, averages at least +0.05R a trade on 30 or more days. “± luck” is how far the average could move by chance alone."
          />
        )}
        {s.turning_points && <TurningPointsTable v={s.turning_points} />}
        {s.bottoms_round2 && <Round2Table v={s.bottoms_round2} />}
        {s.volume_reclaim && <ReclaimTable v={s.volume_reclaim} />}
        {s.option_buying_v2 && <OptionBuyingV2 v={s.option_buying_v2} />}
        {s.by_period && <PeriodView p={s.by_period} />}
        {s.by_score_band && Object.keys(s.by_score_band).length > 0 && (
          <div>
            <p className="mb-1 text-xs font-medium">By score band (does a higher score mean better trades?)</p>
            <StatsTable rows={Object.entries(s.by_score_band)} />
          </div>
        )}
        <div>
          <p className="mb-1 text-xs font-medium">By setup (all trackable)</p>
          <StatsTable rows={Object.entries(s.by_setup)} />
        </div>
        <div>
          <p className="mb-1 text-xs font-medium">By regime</p>
          <StatsTable rows={Object.entries(s.by_regime)} />
        </div>
        {s.by_setup_regime && (
          <div>
            <p className="mb-1 text-xs font-medium">By setup and regime</p>
            <StatsTable rows={Object.entries(s.by_setup_regime)} />
          </div>
        )}
        {s.by_year && Object.keys(s.by_year).length > 1 && (
          <div>
            <p className="mb-1 text-xs font-medium">By year (signal date)</p>
            <StatsTable rows={Object.entries(s.by_year)} />
          </div>
        )}
        {s.by_vol_state && (
          <div>
            <p className="mb-1 text-xs font-medium">By volatility state (instrument | market)</p>
            <StatsTable rows={Object.entries(s.by_vol_state)} />
          </div>
        )}
        {s.by_stop_type && Object.keys(s.by_stop_type).length > 1 && (
          <div>
            <p className="mb-1 text-xs font-medium">By stop type</p>
            <StatsTable rows={Object.entries(s.by_stop_type)} />
          </div>
        )}
        {s.by_data && Object.keys(s.by_data).length > 1 && (
          <div>
            <p className="mb-1 text-xs font-medium">By data available</p>
            <StatsTable rows={Object.entries(s.by_data)} />
          </div>
        )}
        {s.untested && s.untested.length > 0 && (
          <p className="text-xs text-amber-600">Not tested for some or all trades: {s.untested.join(", ")}</p>
        )}
        <div>
          <p className="mb-1 text-xs font-medium">Soft checks: passed vs failed</p>
          <StatsTable
            rows={Object.entries(s.soft_checks).flatMap(([name, v]) => [
              [`${name} passed`, v.passed] as [string, Stats],
              [`${name} failed`, v.failed] as [string, Stats],
            ])}
          />
        </div>
        <div>
          <p className="mb-1 text-xs font-medium">By exit</p>
          <StatsTable rows={Object.entries(s.by_exit)} />
        </div>
        {s.gap_stops_by_setup && Object.keys(s.gap_stops_by_setup).length > 0 && (
          <div>
            <p className="mb-1 text-xs font-medium">Gap stops by setup (the open gapped through the stop)</p>
            <StatsTable rows={Object.entries(s.gap_stops_by_setup)} />
          </div>
        )}
        {s.exit_mode && s.exit_mode !== "fixed" && (
          <p className="text-xs text-muted-foreground">
            Exit: {s.exit_mode.replace("_", " + ")}. Same trades with the fixed exit (avg R, all trackable):{" "}
            {s.groups.all_trackable?.fixed_avg_r ?? "—"} vs {s.groups.all_trackable?.avg_r ?? "—"} managed.
          </p>
        )}
        {s.funnel && <FunnelView f={s.funnel} />}
        <ul className="list-disc pl-5 text-xs text-muted-foreground">
          {s.limitations.map((l) => (
            <li key={l}>{l}</li>
          ))}
        </ul>
      </CardContent>
    </Card>
  );
}

type TestingSet = { name: string; segments: string[]; note: string };

export default function RuleBacktestsPage() {
  const [ruleSets, setRuleSets] = useState<string[]>([]);
  const [testing, setTesting] = useState<TestingSet[]>([]);
  const [showArchived, setShowArchived] = useState(false);
  const [segments, setSegments] = useState<string[]>([]);
  const [runs, setRuns] = useState<RunRow[]>([]);
  const [hiddenRuns, setHiddenRuns] = useState(0);
  const [selected, setSelected] = useState<RunDetail[]>([]);
  const [segment, setSegment] = useState("winner_dip");
  const [ruleSet, setRuleSet] = useState("current");
  const [start, setStart] = useState(isoDaysAgo(365));
  const [end, setEnd] = useState(isoDaysAgo(10));
  const [dailyOnly, setDailyOnly] = useState(false);
  const [splitDate, setSplitDate] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [history, setHistory] = useState<HistoryProgress>({ status: "idle" });
  const [period, setPeriod] = useState<Period>(DEFAULT_PERIOD);
  const [range, setRange] = useState<Range>({});

  const fetchHistory = useCallback(() => {
    getHistoryProgress()
      .then((p) => setHistory(p as HistoryProgress))
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    fetchHistory();
  }, [fetchHistory]);

  const downloading = history.status === "running" || history.status === "starting";
  useEffect(() => {
    if (!downloading) return;
    const t = setInterval(fetchHistory, 3000);
    return () => clearInterval(t);
  }, [downloading, fetchHistory]);

  // Runs are listed for the chosen period (the day each run was made; this week by default, 2 Dec 2026).
  const fetchRuns = useCallback((p: Period) => {
    const r = periodRange(p);
    Promise.all([getRuleSets(), listRuleBacktests(r)])
      .then((res) => {
        const [sets, list] = res as [
          { rule_sets: string[]; testing?: TestingSet[]; segments: string[] },
          { runs: RunRow[] },
        ];
        setRuleSets(sets.rule_sets);
        setTesting(sets.testing ?? []);
        setSegments(sets.segments);
        const shownRuns = list.runs.filter((r) => sets.segments.includes(r.segment));   // no retired strategies
        setRuns(shownRuns);
        setHiddenRuns(list.runs.length - shownRuns.length);
        setPeriod(p);
        setRange(r);
      })
      .catch((e) => toast.error(errorMessage(e, "Could not load backtests")))
      .finally(() => setLoading(false));
  }, []);

  const periodRef = useRef<Period>(DEFAULT_PERIOD);
  const fetchData = useCallback(() => fetchRuns(periodRef.current), [fetchRuns]);

  useEffect(() => {
    periodRef.current = loadPeriod(PERIOD_KEY);
    fetchRuns(periodRef.current);
  }, [fetchRuns]);

  const changePeriod = (p: Period) => {
    periodRef.current = p;
    setPeriod(p);
    savePeriod(PERIOD_KEY, p);
    setLoading(true);
    fetchRuns(p);
  };

  const running = runs.some((r) => r.status === "running");
  useEffect(() => {
    if (!running) return;
    const t = setInterval(fetchData, 5000);
    return () => clearInterval(t);
  }, [running, fetchData]);

  // Rule-set list (11 Dec 2026): `current` + the experiments still being tested for this segment;
  // the rest (decided, baselines) only with "Show archived".
  const forSegment = testing.filter((t) => t.segments.length === 0 || t.segments.includes(segment));
  const shown = new Set(["current", ...forSegment.map((t) => t.name)]);
  const archivedSets = ruleSets.filter((s) => !shown.has(s) && !RETIRED_RULE_SET.test(s));
  const chosen = shown.has(ruleSet) || (showArchived && archivedSets.includes(ruleSet)) ? ruleSet : "current";
  const chosenNote = testing.find((t) => t.name === chosen)?.note;

  const run = async (rs: string) => {
    setBusy(true);
    try {
      await startRuleBacktest({
        segment, rule_set: rs, start_date: start, end_date: end, daily_only: dailyOnly,
        split_date: splitDate || undefined,
      });
      toast.success(`Backtest started (${rs})`);
      fetchData();
    } catch (e) {
      toast.error(errorMessage(e, "Could not start the backtest"));
    } finally {
      setBusy(false);
    }
  };

  const chooseSegment = (s: string) => {
    setSegment(s);
    if (s === "bottoms_round2") {   // fixed dates, set before the first run
      setStart("2016-01-01");
      setEnd("2026-12-22");
      setSplitDate("2020-01-01");
    }
  };

  const download = async (kind: "standard" | "older_daily" = "standard") => {
    try {
      const r = (await downloadBacktestHistory(kind)) as { status: string };
      if (r.status === "busy") {
        toast.message("Another data job is running; try again shortly");
      } else {
        setHistory({ status: "starting" });
        fetchHistory();
      }
    } catch (e) {
      toast.error(errorMessage(e, "Could not start the download"));
    }
  };

  // Two clicks to delete: the first arms the button, the second deletes.
  const [armed, setArmed] = useState<number | "all" | null>(null);
  const remove = async (target: number | "all") => {
    if (armed !== target) {
      setArmed(target);
      return;
    }
    setArmed(null);
    try {
      if (target === "all") {
        const r = (await deleteFinishedRuleBacktests()) as { deleted: number };
        toast.success(`Deleted ${r.deleted} runs`);
        setSelected([]);
      } else {
        await deleteRuleBacktest(target);
        toast.success(`Deleted run #${target}`);
        setSelected(selected.filter((x) => x.id !== target));
      }
      fetchData();
    } catch (e) {
      toast.error(errorMessage(e, "Could not delete"));
    }
  };

  const toggle = async (id: number) => {
    if (selected.some((r) => r.id === id)) {
      setSelected(selected.filter((r) => r.id !== id));
      return;
    }
    try {
      const detail = (await getRuleBacktest(id)) as RunDetail;
      setSelected([...selected, detail].slice(-3));
    } catch (e) {
      toast.error(errorMessage(e, "Could not load the run"));
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center gap-3">
        <div>
          <h1 className="text-2xl font-bold">Rule Backtest</h1>
          <p className="text-sm text-muted-foreground">
            Replays a rule set over stored history and compares versions. Results only inform decisions; rules change only through a reviewed config PR.
          </p>
        </div>
        <Button className="ml-auto" variant="outline" size="sm" onClick={() => download()} disabled={downloading}>
          <Download className="mr-1 h-4 w-4" /> Download history
        </Button>
        <Button variant="outline" size="sm" onClick={() => { setLoading(true); fetchData(); }} disabled={loading}>
          <RefreshCw className="mr-1 h-4 w-4" /> Refresh
        </Button>
      </div>

      <HistoryBar p={history} />

      <BatchBacktestCard />

      <Card>
        <CardContent className="flex flex-wrap items-end gap-3 pt-6 text-sm">
          <label className="flex flex-col gap-1">
            <span className="text-xs text-muted-foreground">Segment</span>
            <select className="rounded border bg-background px-2 py-1" value={segment} onChange={(e) => chooseSegment(e.target.value)}>
              {segments.map((s) => (
                <option key={s} value={s}>{SEGMENT_LABEL[s] ?? s}</option>
              ))}
            </select>
          </label>
          <label className="flex flex-col gap-1">
            <span className="text-xs text-muted-foreground">Rule set</span>
            <select className="rounded border bg-background px-2 py-1" value={chosen} onChange={(e) => setRuleSet(e.target.value)}>
              <option value="current">current (live rules)</option>
              {forSegment.length > 0 && (
                <optgroup label="Being tested">
                  {forSegment.map((t) => (
                    <option key={t.name} value={t.name}>{t.name}</option>
                  ))}
                </optgroup>
              )}
              {showArchived && archivedSets.length > 0 && (
                <optgroup label="Archived">
                  {archivedSets.map((s) => (
                    <option key={s} value={s}>{s}</option>
                  ))}
                </optgroup>
              )}
            </select>
            {chosenNote && <span className="max-w-56 text-[11px] text-muted-foreground">{chosenNote}</span>}
          </label>
          <label className="flex items-center gap-2 pb-1 text-xs">
            <input type="checkbox" checked={showArchived} onChange={(e) => setShowArchived(e.target.checked)} />
            Show archived ({archivedSets.length})
          </label>
          <label className="flex flex-col gap-1">
            <span className="text-xs text-muted-foreground">From</span>
            <input type="date" className="rounded border bg-background px-2 py-1" value={start} onChange={(e) => setStart(e.target.value)} />
          </label>
          <label className="flex flex-col gap-1">
            <span className="text-xs text-muted-foreground">To</span>
            <input type="date" className="rounded border bg-background px-2 py-1" value={end} onChange={(e) => setEnd(e.target.value)} />
          </label>
          <label className="flex flex-col gap-1">
            <span className="text-xs text-muted-foreground">Train/test split (optional)</span>
            <input type="date" className="rounded border bg-background px-2 py-1" value={splitDate} onChange={(e) => setSplitDate(e.target.value)} />
          </label>
          <label className="flex items-center gap-2 pb-1 text-xs">
            <input type="checkbox" checked={dailyOnly} onChange={(e) => setDailyOnly(e.target.checked)} />
            Daily bars only
          </label>
          <Button size="sm" onClick={() => run(chosen)} disabled={busy || running}>
            <Play className="mr-1 h-4 w-4" /> Run
          </Button>
          {segment === "bottoms_round2" && (
            <div className="flex w-full flex-wrap items-center gap-2 rounded border p-2 text-xs">
              <Button size="sm" variant="outline" onClick={() => download("older_daily")} disabled={downloading}>
                <Download className="mr-1 h-4 w-4" /> Download older daily prices
              </Button>
              <span className="text-muted-foreground">
                Needed once, with Kite logged in. The dates are fixed for this test: leave them as they are, then press Run.
              </span>
            </div>
          )}
          <p className="w-full text-xs text-muted-foreground">
            One run at a time. To compare, run each rule set on the same segment and dates, then tick both below. Stock futures runs take longer (hourly bars).
            A split date reports the rules&apos; results before it (train) and from it (test) side by side: set rules on the train half, trust only what holds in the test half.
            &quot;Daily bars only&quot; models every entry on the next day&apos;s daily bar and skips the 4H check, the same way the years before the hourly history are tested, so periods can be compared on equal terms.
          </p>
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="flex flex-wrap items-center gap-2 text-sm">
            Runs
            <PeriodFilter value={period} onChange={changePeriod} />
            <span className="text-xs font-normal text-muted-foreground">{runs.length} · made {describeRange(range)}{hiddenRuns > 0 ? ` · ${hiddenRuns} of retired strategies not shown` : ""}</span>
            {runs.some((r) => r.status !== "running") && (
              <Button size="sm" variant="ghost" className="ml-auto h-7 text-xs text-red-600" onClick={() => remove("all")}>
                <Trash2 className="mr-1 h-3 w-3" />
                {armed === "all" ? "Click again to delete all finished runs (retired ones too)" : "Delete all finished"}
              </Button>
            )}
          </CardTitle>
        </CardHeader>
        <CardContent>
          {loading ? (
            <Loader2 className="h-5 w-5 animate-spin" />
          ) : runs.length === 0 ? (
            <p className="text-sm text-muted-foreground">
              No runs made in this period ({describeRange(range)}). Pick &quot;All&quot; to see older runs, or download history first, then run.
            </p>
          ) : (
            <div className="space-y-2">
              {runs.map((r) => (
                <label key={r.id} className="flex flex-wrap items-center gap-2 border-b pb-2 text-xs">
                  <input
                    type="checkbox"
                    disabled={r.status !== "done"}
                    checked={selected.some((x) => x.id === r.id)}
                    onChange={() => toggle(r.id)}
                  />
                  <span className="font-medium">#{r.id}</span>
                  <span>{SEGMENT_LABEL[r.segment] ?? r.segment}</span>
                  <Badge variant="outline">{r.rule_set}</Badge>
                  {r.options?.daily_only ? <Badge variant="outline">daily bars only</Badge> : null}
                  <span className="text-muted-foreground">{r.start_date} → {r.end_date}</span>
                  {r.status === "done" ? (
                    <span className="ml-auto">
                      {r.headline && r.headline.n > 0
                        ? `shortlisted: ${r.headline.n} trades · win ${r.headline.win_rate}% · avg ${r.headline.avg_r}R`
                        : `${r.trades ?? 0} trades`}
                    </span>
                  ) : (
                    <span className={`ml-auto ${r.status === "error" ? "text-red-600" : "text-muted-foreground"}`}>
                      {r.status === "running" && <Loader2 className="mr-1 inline h-3 w-3 animate-spin" />}
                      {r.progress}
                    </span>
                  )}
                  {r.status !== "running" && (
                    <button
                      type="button"
                      className="text-red-600 hover:underline"
                      title="Delete this run"
                      onClick={(e) => {
                        e.preventDefault();
                        void remove(r.id);
                      }}
                    >
                      {armed === r.id ? "Delete?" : <Trash2 className="h-3 w-3" />}
                    </button>
                  )}
                </label>
              ))}
            </div>
          )}
        </CardContent>
      </Card>

      {selected.map((r) => (
        <RunDetailCard key={r.id} run={r} />
      ))}
      <p className="text-xs text-muted-foreground">* fewer than 30 trades: too few to draw conclusions.</p>
    </div>
  );
}
