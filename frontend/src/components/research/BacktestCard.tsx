"use client";

import { useEffect, useState } from "react";
import { FlaskConical, Loader2, Play, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { deleteResearchBacktest, getResearchBacktests, startResearchBacktest } from "@/lib/api";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { errorMessage } from "@/lib/utils";
import { BearLine, StatsTable, num, tone, type RStats, type ResearchSummary } from "@/components/research/shared";

type GridRow = RStats & { params: Record<string, number | string> };
type ImprovementRow = {
  name: string;
  all: RStats;
  train?: RStats;
  test?: RStats;
  by_symbol: Record<string, { all: RStats; train?: RStats; test?: RStats }>;
};
type MicroRow = {
  contract: string | null;
  trades: number;
  longs: number;
  shorts: number;
  median_lots: number | null;
  median_risk_pct: number | null;
  largest_risk_pct: number | null;
  one_lot_over_1r: number;
  skipped: number;
};

type SizingRow = {
  trades: number;
  median_lot_risk: number;
  max_lot_risk: number;
  median_risk_pct_of_capital: number;
  capital_for_1_lot: number;
};
const rupees = (x: number) => `₹${Math.round(x).toLocaleString("en-IN")}`;
// 15 Dec 2026: the combined trend portfolio's own results
type LotRiskRow = { lot_risk_rupees?: number; pct_of_capital?: number; tradable?: boolean; capital_for_1r?: number; note?: string };
type PortfolioReport = {
  funnel?: Record<string, number>;
  skips?: Record<string, number>;
  capital?: number;
  lot_risk?: Record<string, LotRiskRow>;
};
type CompareRow = { book: string; book_r?: RStats; test_book_r?: RStats; error?: string };
// 21 Dec 2026: breakout study (Donchian rules vs the TTM squeeze)
type StudyRow = {
  label: string;
  all: RStats;
  train?: RStats;
  test?: RStats;
  by_symbol: Record<string, { all: RStats; train?: RStats; test?: RStats }>;
  by_direction: Record<string, RStats>;
};
type BuyHold = Record<string, { all: number | null; train: number | null; test: number | null }>;
type HourlyStudy = { from?: string | null; all?: RStats; by_symbol?: Record<string, { all: RStats }>; double_costs?: RStats; error?: string };

// 29 Dec 2026: two forum rules against the live EWMA book, with a pass mark set before the first run
type ForumReport = {
  official: boolean;
  start: string;
  split: string;
  missing: string[];
  history_from: Record<string, string | null>;
  live_per_drop: number | null;
  versions: Record<string, {
    label: string;
    double_costs: RStats;
    overlap_pct: number | null;
    per_drop: number | null;
    passed?: boolean;
    checks?: { check: string; value: number | null; ok: boolean }[];
  }>;
};

function ForumVerdict({ report }: { report: ForumReport }) {
  return (
    <div className="space-y-3 text-xs">
      {report.missing.length > 0 && (
        <p className="text-amber-600">
          Too little price history, so the comparison is not complete: {report.missing.join(", ")}. Download the
          research history first.
        </p>
      )}
      {!report.official && (
        <p className="text-amber-600">
          No verdict on these dates: the pass mark was set for {report.start} with the split on {report.split}.
        </p>
      )}
      <p className="text-muted-foreground">
        Prices start:{" "}
        {Object.entries(report.history_from).map(([sym, d]) => `${sym} ${d ?? "none"}`).join(" · ")}
      </p>
      {Object.values(report.versions).map((v) => (
        <div key={v.label} className="rounded border p-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium">{v.label}</span>
            {v.passed != null && (
              <Badge variant="outline" className={v.passed ? "text-green-600" : "text-red-600"}>
                {v.passed ? "Passed" : "Did not pass"}
              </Badge>
            )}
          </div>
          <ul className="mt-1 space-y-0.5">
            {(v.checks ?? []).map((c) => (
              <li key={c.check}>
                <span className={c.ok ? "text-green-600" : "text-red-600"}>{c.ok ? "✓" : "✗"}</span> {c.check}:{" "}
                {c.value ?? "—"}
              </li>
            ))}
          </ul>
          <p className="mt-1 text-muted-foreground">
            With doubled costs: {v.double_costs.n ? `${num(v.double_costs.total_r ?? 0, 1)}R` : "no trades"}. Your live
            EWMA held the same trade on {v.overlap_pct == null ? "—" : `${v.overlap_pct}%`} of the days.
          </p>
        </div>
      ))}
    </div>
  );
}

function StudyTables({ variants, buyHold, hourly, doubleCosts, riskPct }: {
  variants: Record<string, StudyRow>;
  buyHold?: BuyHold;
  hourly?: HourlyStudy;
  doubleCosts?: RStats;
  riskPct?: number;
}) {
  const rows = Object.values(variants);
  const pct = (r?: RStats) => (r && r.n ? `${num((r.total_r ?? 0) * (riskPct ?? 1), 1)}%` : "—");
  return (
    <details open>
      <summary className="cursor-pointer text-xs text-muted-foreground">
        Rules compared — judge on the test (unseen) rows; R after costs
      </summary>
      <div className="mt-2 space-y-3">
        <StatsTable rows={rows.map((r) => [`${r.label}${r.test ? " · test" : ""}`, r.test ?? r.all] as [string, RStats])} />
        <details>
          <summary className="cursor-pointer text-xs text-muted-foreground">All years, before the split, longs and shorts</summary>
          <StatsTable
            rows={rows.flatMap((r) => [
              [`${r.label} · all`, r.all] as [string, RStats],
              ...(r.train ? [[`${r.label} · before split`, r.train] as [string, RStats]] : []),
              ...Object.entries(r.by_direction).map(([d, z]) => [`${r.label} · ${d}`, z] as [string, RStats]),
            ])}
          />
        </details>
        <details>
          <summary className="cursor-pointer text-xs text-muted-foreground">Per market, against buy-and-hold</summary>
          <table className="mt-1 w-full text-xs">
            <thead className="text-muted-foreground">
              <tr>
                <th className="py-1 pr-3 text-left font-normal">Market</th>
                {rows.map((r) => <th key={r.label} className="py-1 pr-3 text-right font-normal">{r.label}</th>)}
                <th className="py-1 text-right font-normal">Buy and hold</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(buyHold ?? {}).map(([sym, bh]) => (
                <tr key={sym} className="border-t">
                  <td className="py-1 pr-3">{sym}</td>
                  {rows.map((r) => (
                    <td key={r.label} className="py-1 pr-3 text-right">{pct(r.by_symbol[sym]?.all)}</td>
                  ))}
                  <td className="py-1 text-right">{bh.all == null ? "—" : `${num(bh.all, 1)}%`}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="mt-1 text-[11px] text-muted-foreground">
            Rules: total R × {riskPct ?? 1}% risk per trade, not compounded. Buy and hold: % change of the
            continuous series, no leverage, no roll costs.
          </p>
        </details>
        {doubleCosts && <StatsTable
          rows={[
            ["TTM squeeze, costs doubled", doubleCosts],
            ...(hourly?.all ? ([[`TTM squeeze on 1H (from ${hourly.from ?? "—"})`, hourly.all]] as [string, RStats][]) : []),
            ...Object.entries(hourly?.by_symbol ?? {}).map(([sym, z]) => [`1H · ${sym}`, z.all] as [string, RStats]),
            ...(hourly?.double_costs ? ([["1H, costs doubled", hourly.double_costs]] as [string, RStats][]) : []),
          ]}
          minSample={30}
        />}
        {hourly?.error && <p className="text-xs text-muted-foreground">1H: {hourly.error}</p>}
      </div>
    </details>
  );
}

export function LotRiskTable({ rows, capital }: { rows?: Record<string, LotRiskRow>; capital?: number }) {
  if (!rows || !Object.keys(rows).length) return null;
  return (
    <div className="overflow-x-auto">
      <p className="mb-1 text-xs text-muted-foreground">
        One lot at today&apos;s stop{capital ? ` (capital ${rupees(capital)})` : ""} — a market that is not tradable is skipped.
      </p>
      <table className="w-full text-xs">
        <thead className="text-muted-foreground">
          <tr>
            <th className="py-1 pr-3 text-left font-normal">Market</th>
            <th className="py-1 pr-3 text-right font-normal">1 lot risks</th>
            <th className="py-1 pr-3 text-right font-normal">% of capital</th>
            <th className="py-1 pr-3 text-left font-normal">Tradable</th>
            <th className="py-1 text-right font-normal">Capital for 1 lot at 1%</th>
          </tr>
        </thead>
        <tbody>
          {Object.entries(rows).map(([sym, z]) => (
            <tr key={sym} className="border-t">
              <td className="py-1 pr-3">{sym}</td>
              <td className="py-1 pr-3 text-right">{z.lot_risk_rupees != null ? rupees(z.lot_risk_rupees) : z.note ?? "—"}</td>
              <td className="py-1 pr-3 text-right">{z.pct_of_capital != null ? `${z.pct_of_capital}%` : "—"}</td>
              <td className={`py-1 pr-3 ${z.tradable ? "text-green-600" : "text-red-600"}`}>{z.tradable == null ? "—" : z.tradable ? "yes" : "no"}</td>
              <td className="py-1 text-right">{z.capital_for_1r != null ? rupees(z.capital_for_1r) : "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
type Run = {
  id: number;
  strategy: string;
  created_at: string;
  finished_at: string | null;
  status: string;
  progress: string | null;
  params: { start_date: string; end_date: string; split_date: string | null; grid?: Record<string, unknown[]> };
  summary: ResearchSummary | null;
  grid: GridRow[] | null;
};

export function BacktestCard({
  strategy,
  gridKeys = [],
  defaultStart = "2018-01-01",
  defaultSplit = "2024-01-01",
  improvementTests = false,
}: {
  strategy: string;
  gridKeys?: string[];
  defaultStart?: string;
  defaultSplit?: string;
  improvementTests?: boolean;
}) {
  const [start, setStart] = useState(defaultStart);
  const [end, setEnd] = useState(() => new Date().toISOString().slice(0, 10));
  const [split, setSplit] = useState(defaultSplit);
  const [grid, setGrid] = useState<Record<string, string>>({});
  const [improve, setImprove] = useState(false);
  const [runs, setRuns] = useState<Run[]>([]);
  const [selected, setSelected] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [poll, setPoll] = useState(0);

  useEffect(() => {
    let alive = true;
    getResearchBacktests(strategy)
      .then((res) => {
        if (!alive) return;
        const list = (res as { runs: Run[] }).runs;
        setRuns(list);
        setSelected((cur) => cur ?? list.find((r) => r.status === "done")?.id ?? null);
      })
      .catch((e) => toast.error(errorMessage(e, "Could not load backtests")));
    return () => {
      alive = false;
    };
  }, [strategy, poll]);

  const running = runs.some((r) => r.status === "running");
  useEffect(() => {
    if (!running) return;
    const t = setTimeout(() => setPoll((p) => p + 1), 4000);
    return () => clearTimeout(t);
  }, [running, poll]);

  const run = async () => {
    const parsed: Record<string, number[]> = {};
    for (const [k, v] of Object.entries(grid)) {
      const vals = v
        .split(",")
        .map((x) => x.trim())
        .filter((x) => x !== "")
        .map(Number)
        .filter((x) => !Number.isNaN(x));
      if (vals.length) parsed[k] = vals;
    }
    setBusy(true);
    try {
      const res = (await startResearchBacktest({
        strategy,
        start_date: start,
        end_date: end,
        split_date: split || null,
        grid: parsed,
        preset: improvementTests && improve ? "improvements" : null,
      })) as { status: string; id?: number };
      if (res.status === "busy") toast.message("Another research backtest is running — try again when it finishes.");
      else {
        toast.success("Backtest started");
        setSelected(res.id ?? null);
      }
      setPoll((p) => p + 1);
    } catch (e) {
      toast.error(errorMessage(e, "Could not start the backtest"));
    } finally {
      setBusy(false);
    }
  };

  const remove = async (id: number) => {
    try {
      await deleteResearchBacktest(id);
      if (selected === id) setSelected(null);
      setPoll((p) => p + 1);
    } catch (e) {
      toast.error(errorMessage(e, "Could not delete"));
    }
  };

  const current = runs.find((r) => r.id === selected);
  const s = current?.summary;
  const sizing = s?.extra?.sizing as Record<string, SizingRow> | undefined;
  const micro = s?.extra?.micro as Record<string, MicroRow> | undefined;
  const miniSame = s?.extra?.mini_same_signals as RStats | undefined;
  const improvements = s?.extra?.improvements as ImprovementRow[] | undefined;
  const portfolio = s?.extra?.portfolio as PortfolioReport | undefined;
  const byMarket = s?.extra?.by_market as Record<string, RStats> | undefined;
  const compare = s?.extra?.compare as CompareRow[] | undefined;
  const forum = s?.extra?.forum as ForumReport | undefined;
  const studyVariants = s?.extra?.variants as Record<string, StudyRow> | undefined;

  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="flex items-center gap-2 text-sm">
          <FlaskConical className="h-4 w-4" /> Backtest on stored history
        </CardTitle>
        <CardDescription className="text-xs">
          Same rules as the evening run. Settings grid = a sensitivity check (do neighbouring settings also work?),
          not a way to pick the best one.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        <div className="flex flex-wrap items-end gap-2 text-xs">
          <label className="space-y-1">
            <span className="block text-muted-foreground">From</span>
            <Input type="date" value={start} onChange={(e) => setStart(e.target.value)} className="h-8 w-36" />
          </label>
          <label className="space-y-1">
            <span className="block text-muted-foreground">To</span>
            <Input type="date" value={end} onChange={(e) => setEnd(e.target.value)} className="h-8 w-36" />
          </label>
          <label className="space-y-1">
            <span className="block text-muted-foreground">Train / test split</span>
            <Input type="date" value={split} onChange={(e) => setSplit(e.target.value)} className="h-8 w-36" />
          </label>
          {gridKeys.map((k) => (
            <label key={k} className="space-y-1">
              <span className="block text-muted-foreground">Grid {k}</span>
              <Input
                placeholder="e.g. 10, 20, 40"
                value={grid[k] ?? ""}
                onChange={(e) => setGrid({ ...grid, [k]: e.target.value })}
                className="h-8 w-28"
              />
            </label>
          ))}
          {improvementTests && (
            <label className="flex h-8 items-center gap-1">
              <input type="checkbox" checked={improve} onChange={(e) => setImprove(e.target.checked)} />
              <span>Improvement tests</span>
            </label>
          )}
          <Button size="sm" onClick={run} disabled={busy || running}>
            {busy || running ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : <Play className="mr-1 h-4 w-4" />}
            Run
          </Button>
        </div>

        {runs.length > 0 && (
          <div className="flex flex-wrap gap-1">
            {runs.map((r) => (
              <span key={r.id} className="inline-flex items-center gap-1">
                <Button
                  size="sm"
                  variant={r.id === selected ? "default" : "outline"}
                  className="h-7 px-2 text-xs"
                  onClick={() => setSelected(r.id)}
                >
                  #{r.id} {r.params.start_date} → {r.params.end_date}
                  {r.status !== "done" && <Badge variant="outline" className="ml-1">{r.status}</Badge>}
                </Button>
                {r.status !== "running" && (
                  <button type="button" aria-label="Delete run" onClick={() => remove(r.id)}
                          className="text-muted-foreground hover:text-red-600">
                    <Trash2 className="h-3 w-3" />
                  </button>
                )}
              </span>
            ))}
          </div>
        )}

        {current?.status === "running" && (
          <p className="text-xs text-muted-foreground">Running… {current.progress ?? ""}</p>
        )}
        {current?.status === "error" && <p className="text-xs text-red-600">Failed: {current.progress}</p>}

        {s && (
          <div className="space-y-3">
            <StatsTable
              rows={[
                ["All", s.all],
                ["Train", s.by_period?.train],
                ["Test (unseen)", s.by_period?.test],
              ]}
            />
            <BearLine bear={s.bear} />
            {s.open > 0 && (
              <p className="text-xs text-muted-foreground">
                {s.open} trade(s) still open at the end, marked at the last close:{" "}
                <span className={tone(s.open_r)}>{num(s.open_r)}R</span> (not in the table).
              </p>
            )}
            {portfolio && (
              <details open>
                <summary className="cursor-pointer text-xs text-muted-foreground">
                  Portfolio: entries, skips, markets and the separate books (R = rupees ÷ 1% of capital)
                </summary>
                <div className="mt-2 space-y-3 text-xs">
                  <p>
                    Signals {portfolio.funnel?.signals ?? 0} · opened {portfolio.funnel?.opened ?? 0} · skipped{" "}
                    {portfolio.funnel?.skipped ?? 0}
                  </p>
                  {portfolio.skips && Object.keys(portfolio.skips).length > 0 && (
                    <ul className="list-disc pl-4">
                      {Object.entries(portfolio.skips).map(([why, n]) => <li key={why}>{why}: {n}</li>)}
                    </ul>
                  )}
                  {byMarket && <StatsTable rows={Object.entries(byMarket)} />}
                  <LotRiskTable rows={portfolio.lot_risk} capital={portfolio.capital} />
                  {compare && compare.length > 0 && (
                    <div>
                      <p className="mb-1 text-muted-foreground">
                        The separate books, same period, 1 lot each, in the same rupee R (they do not size, so
                        their R swings with each market&apos;s lot):
                      </p>
                      <StatsTable
                        rows={compare.flatMap((c) =>
                          c.error
                            ? []
                            : ([[`${c.book} · all`, c.book_r], ...(c.test_book_r ? [[`${c.book} · test`, c.test_book_r]] : [])] as [string, RStats | undefined][]),
                        )}
                      />
                    </div>
                  )}
                </div>
              </details>
            )}
            {s.by_symbol_period && (
              <details open>
                <summary className="cursor-pointer text-xs text-muted-foreground">By instrument, train vs test</summary>
                <StatsTable
                  rows={Object.entries(s.by_symbol_period).flatMap(([sym, p]) => [
                    [`${sym} · train`, p.train] as [string, RStats],
                    [`${sym} · test`, p.test] as [string, RStats],
                  ])}
                />
              </details>
            )}
            {micro && Object.keys(micro).length > 0 && (
              <details open>
                <summary className="cursor-pointer text-xs text-muted-foreground">
                  Micro contracts — lots sized so each trade risks about 1% of capital
                </summary>
                <table className="mt-1 w-full text-xs">
                  <thead className="text-muted-foreground">
                    <tr>
                      <th className="py-1 pr-3 text-left font-normal">Contract</th>
                      <th className="py-1 pr-3 text-right font-normal">Trades</th>
                      <th className="py-1 pr-3 text-right font-normal">Long · short</th>
                      <th className="py-1 pr-3 text-right font-normal">Lots (median)</th>
                      <th className="py-1 pr-3 text-right font-normal">Risk (median)</th>
                      <th className="py-1 pr-3 text-right font-normal">Largest</th>
                      <th className="py-1 pr-3 text-right font-normal">1 lot over 1%</th>
                      <th className="py-1 text-right font-normal">Skipped</th>
                    </tr>
                  </thead>
                  <tbody>
                    {Object.entries(micro).map(([sym, z]) => (
                      <tr key={sym} className="border-t">
                        <td className="py-1 pr-3">{z.contract ?? sym}</td>
                        <td className="py-1 pr-3 text-right">{z.trades}</td>
                        <td className="py-1 pr-3 text-right">
                          {z.longs} · {z.shorts}
                        </td>
                        <td className="py-1 pr-3 text-right">{z.median_lots ?? "—"}</td>
                        <td className="py-1 pr-3 text-right">
                          {z.median_risk_pct != null ? `${z.median_risk_pct}%` : "—"}
                        </td>
                        <td className="py-1 pr-3 text-right">
                          {z.largest_risk_pct != null ? `${z.largest_risk_pct}%` : "—"}
                        </td>
                        <td className="py-1 pr-3 text-right">{z.one_lot_over_1r}</td>
                        <td className="py-1 text-right">{z.skipped}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                {miniSame && (
                  <div className="mt-2">
                    <p className="text-xs text-muted-foreground">
                      The same signals in GOLDM / SILVERM lots (the trade&apos;s own R, before the lot-size problem):
                    </p>
                    <StatsTable rows={[["Mini lots, same signals", miniSame]]} />
                  </div>
                )}
              </details>
            )}
            {sizing && Object.keys(sizing).length > 0 && (
              <details>
                <summary className="cursor-pointer text-xs text-muted-foreground">Can it be traded at 1% risk? (one lot)</summary>
                <table className="mt-1 w-full text-xs">
                  <thead className="text-muted-foreground">
                    <tr>
                      <th className="py-1 pr-3 text-left font-normal">Instrument</th>
                      <th className="py-1 pr-3 text-right font-normal">1 lot risks (median)</th>
                      <th className="py-1 pr-3 text-right font-normal">Largest</th>
                      <th className="py-1 pr-3 text-right font-normal">% of capital</th>
                      <th className="py-1 text-right font-normal">Capital for 1 lot at 1%</th>
                    </tr>
                  </thead>
                  <tbody>
                    {Object.entries(sizing).map(([sym, z]) => (
                      <tr key={sym} className="border-t">
                        <td className="py-1 pr-3">{sym}</td>
                        <td className="py-1 pr-3 text-right">{rupees(z.median_lot_risk)}</td>
                        <td className="py-1 pr-3 text-right">{rupees(z.max_lot_risk)}</td>
                        <td className="py-1 pr-3 text-right">{z.median_risk_pct_of_capital}%</td>
                        <td className="py-1 text-right">{rupees(z.capital_for_1_lot)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </details>
            )}
            {forum && <ForumVerdict report={forum} />}
            {studyVariants && (
              <StudyTables
                variants={studyVariants}
                buyHold={s?.extra?.buy_hold as BuyHold | undefined}
                hourly={s?.extra?.hourly as HourlyStudy | undefined}
                doubleCosts={s?.extra?.ttm_double_costs as RStats | undefined}
                riskPct={s?.extra?.risk_pct as number | undefined}
              />
            )}
            {improvements && improvements.length > 0 && (
              <details open>
                <summary className="cursor-pointer text-xs text-muted-foreground">
                  Improvement tests — one change at a time; judge on the test (unseen) rows
                </summary>
                <div className="mt-2 space-y-3">
                  <StatsTable
                    rows={improvements.flatMap((r) =>
                      r.test ? ([[`${r.name} · test`, r.test]] as [string, RStats][]) : ([[r.name, r.all]] as [string, RStats][]),
                    )}
                  />
                  <details>
                    <summary className="cursor-pointer text-xs text-muted-foreground">All years, and per instrument</summary>
                    <StatsTable
                      rows={improvements.flatMap((r) => [
                        [`${r.name} · all`, r.all] as [string, RStats],
                        ...Object.entries(r.by_symbol).map(
                          ([sym, b]) => [`${r.name} · ${sym}${b.test ? " · test" : ""}`, b.test ?? b.all] as [string, RStats],
                        ),
                      ])}
                    />
                  </details>
                </div>
              </details>
            )}
            <details>
              <summary className="cursor-pointer text-xs text-muted-foreground">By instrument, side, exit and year</summary>
              <div className="mt-2 space-y-3">
                <StatsTable rows={Object.entries(s.by_symbol ?? {})} />
                <StatsTable rows={Object.entries(s.by_direction ?? {})} />
                <StatsTable rows={Object.entries(s.by_exit ?? {})} />
                <StatsTable rows={Object.entries(s.by_year ?? {})} />
              </div>
            </details>
            {current?.grid && current.grid.length > 0 && (
              <details open>
                <summary className="cursor-pointer text-xs text-muted-foreground">Settings grid (sensitivity)</summary>
                <StatsTable
                  rows={current.grid.map((g) => [
                    Object.entries(g.params).map(([k, v]) => `${k}=${v}`).join(" · "),
                    g,
                  ] as [string, RStats])}
                />
              </details>
            )}
            {s.limitations && s.limitations.length > 0 && (
              <ul className="list-disc pl-4 text-[11px] text-muted-foreground">
                {s.limitations.map((l) => <li key={l}>{l}</li>)}
              </ul>
            )}
          </div>
        )}
      </CardContent>
    </Card>
  );
}
