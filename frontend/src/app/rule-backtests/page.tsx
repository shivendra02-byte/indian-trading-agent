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
import { WhereToTest } from "@/components/backtest/WhereToTest";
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
type GroupStats = {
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
type VersionsSide = {
  groups: Record<string, GroupStats>;
  checks: { check: string; result: string; ok: boolean }[];
  verdicts: Record<string, boolean>;
  notes: string[];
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
  sweep_momentum?: VersionsSide | null;
  sweep_filters?: VersionsSide | null;
  sweep_entry_facts?: VersionsSide | null;
  daily_sweep?: VersionsSide | null;
  dip_buying?: VersionsSide | null;
  credit_spreads?: VersionsSide | null;
  sweep_older?: VersionsSide | null;
  sweep_2016?: VersionsSide | null;
  sweep_score?: VersionsSide | null;
  sweep_bos?: VersionsSide | null;
  index_breakout?: VersionsSide | null;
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
  sweep_proxy: "Liquidity sweep 1H (stock futures)",
  dip_buying: "Dip buying and rally selling, RSI(2) (2022–2026)",
  credit_spreads: "Bull put and bear call spreads, stocks and index (2024–2026)",
  daily_sweep: "Daily sweep: a stock that breaks alone (2016–2025)",
  sweep_older: "Liquidity sweep on older prices (2022–2025)",
  sweep_2016: "Liquidity sweep: last test (2016–2021)",
  index_breakout: "Index futures 1H: breakout with a closer stop (2016–2025)",
  sweep_bos: "Liquidity sweep: enter after the break of structure (2022–2025)",
  sweep_score: "Liquidity sweep: which score parts work (2016–2025)",
  index_futures_proxy: "Index futures 1H (research)",
  stock_futures_proxy: "Stock futures 1H: 10-bar breakout, and the setups switched off",
  nifty_options_proxy: "NIFTY option buying (5-minute, recorded premiums)",
};
// The two groups (29 Dec 2026). Index futures hold the live breakout and research setups; they are tested together.
const LIVE_SEGMENTS = ["sweep_proxy", "index_futures_proxy"];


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
  shadow_setups: "Research setups (not in the groups above)",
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

function GroupsTable({ groups }: { groups: Record<string, GroupStats> }) {
  const r = (x: number | null | undefined) => (x == null ? "—" : `${x > 0 ? "+" : ""}${x}`);
  return (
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
          {Object.entries(groups).map(([name, b]) => (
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
  );
}

function VersionsTable({ title, side }: { title: string; side: VersionsSide }) {
  return (
    <div className="space-y-2">
      <p className="text-xs font-medium">{title}</p>
      <GroupsTable groups={side.groups} />
      {side.checks.length === 0 ? (
        <p className="text-xs text-amber-600">Set a split date to judge this: it has to work before and after it.</p>
      ) : (
        <div className="text-xs">
          {Object.entries(side.verdicts).map(([name, ok]) => (
            <p key={name} className={ok ? "font-medium text-emerald-600" : "font-medium text-red-600"}>
              {name}: {ok ? "passes every check" : "does not pass"}
            </p>
          ))}
          <ul className="pl-4">
            {side.checks.map((c) => (
              <li key={c.check}>{c.ok ? "✓" : "✗"} {c.check}: {c.result}</li>
            ))}
          </ul>
        </div>
      )}
      {side.notes.map((n) => (
        <p key={n} className="text-xs text-muted-foreground">{n}</p>
      ))}
    </div>
  );
}

function SweepMomentum({ v }: { v: VersionsSide }) {
  return (
    <div className="space-y-2">
      <VersionsTable title="Does fading momentum make a sweep better? After costs" side={v} />
      <p className="text-xs text-muted-foreground">
        RSI divergence: price went beyond an earlier low (high) but RSI did not. Falling ADX: at least 20 and lower for two bars in a row. A filter that passes with an average smaller than its “± luck” could still be chance.
      </p>
    </div>
  );
}

function SweepFilters({ v }: { v: VersionsSide }) {
  return (
    <div className="space-y-2">
      <VersionsTable title="Skipping sweeps against a trend, and tighter stops. After costs" side={v} />
      <p className="text-xs text-muted-foreground">
        Against the trend: buying while price is below falling 20 and 50 averages (selling while above rising ones). Sharp move: at least 2 days&apos; normal range against the trade within 5 days. Tighter stops keep the same target price.
      </p>
    </div>
  );
}

function SweepEntryFacts({ v }: { v: VersionsSide }) {
  return (
    <div className="space-y-2">
      <VersionsTable title="What separated winners from losers before entry? After costs" side={v} />
      <p className="text-xs text-muted-foreground">
        Old support / resistance: a daily low (high) at least 10 days old, within one day&apos;s normal range. Bounce: a day in the last 10 on 1.5x volume that moved at least a normal range the trade&apos;s way. Range break: a close outside the previous 20 days within the last 5. Order corrected: when the stop and the target fell in the same hour, shorter bars decide which came first; the other tables on this page still assume the stop.
      </p>
    </div>
  );
}

// The older-prices tests have fixed dates (config/research.yaml, sweep_older, sweep_2016, sweep_bos, index_breakout and sweep_score).
// sweep_score has no download of its own: it reads the prices of the other two.
type HistoryKind = "standard" | "older_hourly" | "hourly_2016" | "index_hourly";
const FIXED_TESTS: { segment: string; start: string; end: string; split: string; download?: HistoryKind | "older_daily"; button?: string; options?: boolean }[] = [
  { segment: "sweep_older", start: "2022-01-01", end: "2025-11-30", split: "2024-01-01", download: "older_hourly", button: "Download older 1H prices" },
  { segment: "sweep_2016", start: "2016-01-01", end: "2021-12-31", split: "2019-01-01", download: "hourly_2016", button: "Download 2016–2021 1H prices" },
  { segment: "index_breakout", start: "2016-01-01", end: "2025-11-30", split: "2021-01-01", download: "index_hourly", button: "Download index 1H prices" },
  { segment: "sweep_bos", start: "2022-01-01", end: "2025-11-30", split: "2024-01-01", download: "older_hourly", button: "Download older 1H prices" },
  { segment: "sweep_score", start: "2016-01-01", end: "2025-11-30", split: "2022-01-01" },
  { segment: "daily_sweep", start: "2016-01-01", end: "2025-12-31", split: "2021-01-01", download: "older_daily", button: "Download older daily prices" },
  { segment: "dip_buying", start: "2022-10-10", end: "2026-12-31", split: "2024-11-01", download: "older_daily", button: "Download older daily prices" },
  { segment: "credit_spreads", start: "2024-06-03", end: "2026-12-31", split: "2025-09-15", download: "older_daily", button: "Download older daily prices", options: true },
];
const fixedTest = (segment: string) => FIXED_TESTS.find((t) => t.segment === segment);

function SweepOlder({ v }: { v: VersionsSide }) {
  return (
    <div className="space-y-2">
      <VersionsTable title="Do the sweep's rules work on prices they were not chosen on? After costs" side={v} />
      <p className="text-xs text-muted-foreground">
        Each version is on its own: one open trade per stock. Steps: the stop goes to the entry at 1R and locks +0.5R at 1.5R; the target stays at 2R. A result smaller than its “± luck” could still be chance.
      </p>
    </div>
  );
}

function Sweep2016({ v }: { v: VersionsSide }) {
  return (
    <div className="space-y-2">
      <VersionsTable title="The sweep's last test, on 2016–2021 prices no sweep rule has seen. After costs" side={v} />
      <p className="text-xs text-muted-foreground">
        Break of structure: a close beyond the last swing before the sweep, within 8 hours. Fair value gap: three candles of one day where the first and third don&apos;t overlap; the order waits at the gap&apos;s near edge. The comparison takes the same breaks at once, without a gap. This is a single try: if nothing passes, the sweep is not tuned further.
      </p>
    </div>
  );
}

function IndexBreakout({ v }: { v: VersionsSide }) {
  return (
    <div className="space-y-2">
      <VersionsTable title="Does a closer stop give more and better index breakouts? After costs" side={v} />
      <p className="text-xs text-muted-foreground">
        The same breakouts (a close beyond the last 20 hours) with three stops, each with and without the trailing stop. Ordinary entries: every day at the 11:15 hour&apos;s close, same direction rules, stop and target size. They show what the market itself gave.
      </p>
    </div>
  );
}

function SweepBos({ v }: { v: VersionsSide }) {
  return (
    <div className="space-y-2">
      <VersionsTable title="Is it better to wait for the break of structure? After costs" side={v} />
      <p className="text-xs text-muted-foreground">
        After a sweep today&apos;s rules take, wait up to 8 hours for a close beyond the last swing before the sweep, then enter at that close. Stop beyond the sweep, target 2R.
      </p>
    </div>
  );
}

function DailySweep({ v }: { v: VersionsSide }) {
  return (
    <div className="space-y-2">
      <VersionsTable title="Does a sweep the stock makes alone turn around? After costs" side={v} />
      <p className="text-xs text-muted-foreground">
        The day trades through the 20-day low (high) and closes back inside while the stock&apos;s sector holds. Entry the next morning, stop beyond the sweep, out after 10 days. The two comparisons have the same exit: sweeps on days the sector broke too, and ordinary days.
      </p>
    </div>
  );
}

function DipBuying({ v }: { v: VersionsSide }) {
  return (
    <div className="space-y-2">
      <VersionsTable title="Do sharp dips in rising stocks bounce, and sharp rallies in falling ones fade? After costs, 1R = 1%" side={v} />
      <p className="text-xs text-muted-foreground">
        Buy the next morning when a stock above its 200-day average has a 2-day RSI below 10; out the morning after a close above the 5-day average, or after 10 days. Sells are the mirror. Ordinary days: the same stocks in the same trend, held as long as the usual trade.
      </p>
    </div>
  );
}

function CreditSpreads({ v }: { v: VersionsSide }) {
  return (
    <div className="space-y-2">
      <VersionsTable title="Do bull put and bear call spreads make money on real option prices? After costs, 1R = the most a spread can lose" side={v} />
      <p className="text-xs text-muted-foreground">
        Stocks: the 40 with the most option turnover; a bull put when a stock above its 200-day average has a 2-day RSI below 10, a bear call when one below it has a 2-day RSI above 90. NIFTY and BANKNIFTY: a bull put while above the 200-day average, a bear call while below. Sold at the next day&apos;s close in the monthly expiry about 20 trading days away (about 0.25 delta, protection at about 0.08). Out at half the credit, after 15 trading days, or 5 trading days before expiry.
      </p>
    </div>
  );
}

function SweepScore({ v }: { v: VersionsSide }) {
  return (
    <div className="space-y-2">
      <VersionsTable title="Does a higher score, or any part of it, pick better sweeps? After costs" side={v} />
      <p className="text-xs text-muted-foreground">
        The same trades split into high and low scorers, one part at a time. Level, depth and volume describe the sweep; the last two describe how the price closed back.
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
        {s.sweep_momentum && <SweepMomentum v={s.sweep_momentum} />}
        {s.sweep_filters && <SweepFilters v={s.sweep_filters} />}
        {s.dip_buying && <DipBuying v={s.dip_buying} />}
        {s.credit_spreads && <CreditSpreads v={s.credit_spreads} />}
        {s.daily_sweep && <DailySweep v={s.daily_sweep} />}
        {s.sweep_older && <SweepOlder v={s.sweep_older} />}
        {s.sweep_2016 && <Sweep2016 v={s.sweep_2016} />}
        {s.index_breakout && <IndexBreakout v={s.index_breakout} />}
        {s.sweep_bos && <SweepBos v={s.sweep_bos} />}
        {s.sweep_score && <SweepScore v={s.sweep_score} />}
        {s.sweep_entry_facts && <SweepEntryFacts v={s.sweep_entry_facts} />}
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
  const [testing, setTesting] = useState<TestingSet[]>([]);
  const [segments, setSegments] = useState<string[]>([]);
  const [runs, setRuns] = useState<RunRow[]>([]);
  const [hiddenRuns, setHiddenRuns] = useState(0);
  const [selected, setSelected] = useState<RunDetail[]>([]);
  const [segment, setSegment] = useState("sector_leaders");
  const [ruleSet, setRuleSet] = useState("current");
  const [start, setStart] = useState(isoDaysAgo(365));
  const [end, setEnd] = useState(isoDaysAgo(10));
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
          { testing?: TestingSet[]; segments: string[] },
          { runs: RunRow[] },
        ];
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
  // decided ones and baselines are not offered (24 Dec 2026).
  const forSegment = testing.filter((t) => t.segments.length === 0 || t.segments.includes(segment));
  const shown = new Set(["current", ...forSegment.map((t) => t.name)]);
  const chosen = shown.has(ruleSet) ? ruleSet : "current";
  const chosenNote = testing.find((t) => t.name === chosen)?.note;

  const run = async (rs: string) => {
    setBusy(true);
    try {
      await startRuleBacktest({
        segment, rule_set: rs, start_date: start, end_date: end,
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

  const picked = fixedTest(segment);
  const pickSegment = (s: string) => {
    setSegment(s);
    const fixed = fixedTest(s);
    if (fixed) {
      setStart(fixed.start);
      setEnd(fixed.end);
      setSplitDate(fixed.split);
    } else if (fixedTest(segment)) {
      setStart(isoDaysAgo(365));
      setEnd(isoDaysAgo(10));
      setSplitDate("");
    }
  };

  const download = async (kind: HistoryKind | "older_daily" | "option_prices" = "standard") => {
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

      <WhereToTest />

      <BatchBacktestCard />

      <Card>
        <CardContent className="flex flex-wrap items-end gap-3 pt-6 text-sm">
          <label className="flex flex-col gap-1">
            <span className="text-xs text-muted-foreground">Strategy</span>
            <select className="rounded border bg-background px-2 py-1" value={segment} onChange={(e) => pickSegment(e.target.value)}>
              {[true, false].map((live) => (
                <optgroup key={String(live)} label={live ? "Live" : "Research"}>
                  {segments.filter((s) => LIVE_SEGMENTS.includes(s) === live).map((s) => (
                    <option key={s} value={s}>{SEGMENT_LABEL[s] ?? s}</option>
                  ))}
                </optgroup>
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
            </select>
            {chosenNote && <span className="max-w-56 text-[11px] text-muted-foreground">{chosenNote}</span>}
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
          <Button size="sm" onClick={() => run(chosen)} disabled={busy || running}>
            <Play className="mr-1 h-4 w-4" /> Run
          </Button>
          {picked && (
            <div className="flex w-full flex-wrap items-center gap-2 rounded border p-2 text-xs">
              {picked.download && (
                <Button variant="outline" size="sm" onClick={() => download(picked.download)} disabled={downloading}>
                  <Download className="mr-1 h-4 w-4" /> {picked.button}
                </Button>
              )}
              {picked.options && (
                <Button variant="outline" size="sm" onClick={() => download("option_prices")} disabled={downloading}>
                  <Download className="mr-1 h-4 w-4" /> Download option prices
                </Button>
              )}
              <span className="text-muted-foreground">
                {picked.options
                  ? "Press both once, one after the other. The daily prices need today's Kite login; the option prices come from NSE and can take an hour or more."
                  : picked.download
                  ? "Needed once, with today's Kite login."
                  : "Uses the prices already downloaded for the two older sweep tests."}{" "}
                The dates of this test are fixed. Backtest only: nothing live changes.
              </span>
            </div>
          )}
          <p className="w-full text-xs text-muted-foreground">
            One run at a time. To compare, run each rule set on the same segment and dates, then tick both below. Stock futures runs take longer (hourly bars).
            A split date reports the rules&apos; results before it (train) and from it (test) side by side: set rules on the train half, trust only what holds in the test half.
          </p>
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="flex flex-wrap items-center gap-2 text-sm">
            Runs
            <PeriodFilter value={period} onChange={changePeriod} />
            <span className="text-xs font-normal text-muted-foreground">{runs.length} · made {describeRange(range)}{hiddenRuns > 0 ? ` · ${hiddenRuns} of finished or retired tests not shown` : ""}</span>
            {runs.some((r) => r.status !== "running") && (
              <Button size="sm" variant="ghost" className="ml-auto h-7 text-xs text-red-600" onClick={() => remove("all")}>
                <Trash2 className="mr-1 h-3 w-3" />
                {armed === "all" ? "Click again to delete all finished runs (hidden ones too)" : "Delete all finished"}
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
