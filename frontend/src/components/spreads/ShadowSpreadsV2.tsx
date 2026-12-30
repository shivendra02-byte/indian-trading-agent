"use client";

import { useCallback, useEffect, useState } from "react";
import { Loader2, Play, RefreshCw } from "lucide-react";
import { toast } from "sonner";
import { getSpreadsV2, getSpreadsV2Backtest, runSpreadsV2, startSpreadsV2Backtest } from "@/lib/api";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { errorMessage } from "@/lib/utils";

// Shapes from backend/options/spread_v2.py and GET /api/options/spreads/v2 (agreed 4 Dec 2026)
type Tf = { ok: boolean | null; note: string } | null;
type Ev = { regime: string; confirm: Tf; entry: Tf; signal: Record<string, unknown> | null; reason?: string; source?: string };
type Row = {
  id: number;
  book: string;
  symbol: string;
  strategy: string;
  signal_ts: string;
  expiry: string;
  dte: number | null;
  credit: number | null;
  width: number | null;
  lots: number | null;
  legs: { side: string; strike: number; type: string; price: number }[] | null;
  last_check_at?: string | null;
  open_r?: number | null;     // open spreads: result at the last check, after costs
  open_inr?: number | null;
  regime: string | null;
  decision: string;
  panel_decision: string | null;
  status: string;
  last_value: number | null;
  exit_reason: string | null;
  pnl_r: number | null;
  pnl_inr: number | null;
  extra?: { daily_regime?: string; iv?: number; rv?: number; iv_rv?: number; skew?: number; size_mult?: number } | null;
};

function Result({ r, inr, open }: { r?: number | null; inr?: number | null; open: boolean }) {
  const tone = r == null || r === 0 ? "" : r < 0 ? "text-red-600" : "text-green-600";
  return (
    <>
      <td className={`px-2 py-1 whitespace-nowrap ${tone}`}>{r ?? "—"}</td>
      <td className={`px-2 py-1 whitespace-nowrap ${tone}`}>
        {inr == null ? "—" : Math.round(inr).toLocaleString("en-IN")}
        {open && inr != null && <span className="block text-muted-foreground">at last check</span>}
      </td>
    </>
  );
}

type S = { trades: number; win_rate?: number; avg_r?: number; profit_factor?: number | null; max_drawdown_r?: number; total_inr?: number };
type Status = {
  enabled: boolean;
  ai_reviews_today: number;
  settings: { variants: string[]; ai_reviews_per_day: number; min_dte: number; max_dte: number };
  alignment: { variants: Record<string, Record<string, Ev>>; error?: string };
  open: Row[];
  closed: Row[];
  record: Record<string, { all: S; ai_approved?: S; ai_rejected?: S; condor?: S; directional?: S } | S>;
  last_scan: { at?: string; results?: Record<string, Record<string, string>> };
};
type BtVariant = {
  variant: string;
  label: string;
  signal_days: number;
  all: S;
  by_symbol: Record<string, S>;
  by_strategy: Record<string, S>;
  by_regime: Record<string, S>;
  by_exit: Record<string, S>;
  by_period?: { train: S; test: S };
  by_spread_type?: { condor: S; directional: S };
  pricing?: { all_traded: number; with_settle_leg: number; with_model_leg: number };
  skipped: Record<string, number>;
};
type Job = {
  status: string;
  progress: string | null;
  error: string | null;
  result: {
    variants: BtVariant[];
    ablation?: { variant: string; label: string; trades: number; win_rate?: number; avg_r?: number; total_r?: number;
      profit_factor?: number | null; max_drawdown_r?: number; total_inr?: number; test?: S }[] | null;
    settings?: { min_credit_ratio_single: number; repair_prices: boolean };
    limitations: string[]; coverage: Record<string, Record<string, string | null>> } | null;
};

const VARIANT_LABEL: Record<string, string> = {
  "2h": "2H regime → 1H → 15m",
  "1h": "1H regime → 15m → 5m",
  "2h_daily": "2H + daily veto",
  "1h_daily": "1H + daily veto",
  v3_premium: "v3: premium (IV/RV) only",
  v3_term: "v3: term structure only",
  v3_late: "v3: late entry only",
  v3_skew: "v3: skew only",
  v3_size: "v3: size by premium only",
  mr_a: "MR-A: 1H mean reversion",
  mr_b: "MR-B: mean reversion + %B",
};

function extraNote(r: Row): string {
  const x = r.extra;
  if (!x) return "";
  const parts = [
    x.daily_regime ? `daily ${x.daily_regime}` : "",
    x.iv_rv !== undefined && x.iv_rv !== null ? `IV/RV ${x.iv_rv}` : "",
    x.skew !== undefined && x.skew !== null ? `skew ${x.skew}` : "",
    x.size_mult && x.size_mult !== 1 ? `${x.size_mult}× size` : "",
  ];
  return parts.filter(Boolean).join(" · ");
}

function isBook(v: unknown): v is { all: S; condor?: S; directional?: S } {
  return typeof v === "object" && v !== null && "all" in v;
}
const n = (x: number | null | undefined, d = 2) => (x === null || x === undefined ? "—" : x.toFixed(d));

function review(r: Row): string {
  if (r.decision === "approved") return "AI approved";
  if (r.decision === "rejected_panel") return "AI rejected";
  if (r.panel_decision === "not_sent") return "not reviewed";
  if (r.panel_decision === "error") return "AI error";
  return "waiting";
}

function Mark({ t }: { t: Tf }) {
  if (!t) return <span className="text-muted-foreground">—</span>;
  const icon = t.ok === null ? "·" : t.ok ? "✓" : "✗";
  const tone = t.ok === null ? "text-muted-foreground" : t.ok ? "text-green-600" : "text-red-600";
  return <span className={tone} title={t.note}>{icon} <span className="text-muted-foreground">{t.note}</span></span>;
}

function StatRow({ name, s }: { name: string; s?: S }) {
  const tone = (s?.avg_r ?? 0) > 0 ? "text-green-600" : (s?.avg_r ?? 0) < 0 ? "text-red-600" : "";
  return (
    <tr className="border-t">
      <td className="px-2 py-1">{name}</td>
      <td className="px-2 py-1 text-right">{s?.trades ?? 0}</td>
      <td className="px-2 py-1 text-right">{s?.trades ? `${n(s.win_rate, 1)}%` : "—"}</td>
      <td className={`px-2 py-1 text-right font-medium ${tone}`}>{s?.trades ? n(s.avg_r, 3) : "—"}</td>
      <td className="px-2 py-1 text-right">{s?.trades ? n(s.profit_factor) : "—"}</td>
      <td className="px-2 py-1 text-right">{s?.trades ? n(s.max_drawdown_r) : "—"}</td>
      <td className="px-2 py-1 text-right">{s?.total_inr !== undefined ? `₹${Math.round(s.total_inr).toLocaleString("en-IN")}` : "—"}</td>
    </tr>
  );
}

function StatTable({ rows }: { rows: [string, S | undefined][] }) {
  return (
    <table className="w-full text-xs">
      <thead className="text-muted-foreground">
        <tr>
          {["", "Trades", "Win %", "Avg R", "PF", "Max DD R", "Total ₹"].map((h) => (
            <th key={h} className={`px-2 py-1 font-normal ${h ? "text-right" : "text-left"}`}>{h}</th>
          ))}
        </tr>
      </thead>
      <tbody>
        {rows.map(([k, s]) => (
          <StatRow key={k} name={k} s={s} />
        ))}
      </tbody>
    </table>
  );
}

// 10 Dec 2026 (page clean-up): ``part="live"`` = the shadow books' record; ``part="backtest"`` = only the
// books / ablation backtest, shown under "Backtests and research".
export function ShadowSpreadsV2({ part = "live" }: { part?: "live" | "backtest" }) {
  const [st, setSt] = useState<Status | null>(null);
  const [job, setJob] = useState<Job | null>(null);
  const [running, setRunning] = useState(false);
  const [showRetired, setShowRetired] = useState(false);
  const [form, setForm] = useState({ start_date: "2025-06-01", end_date: "2026-12-03", split_date: "2026-06-01" });
  const [ablation, setAblation] = useState(true);
  const [minCredit, setMinCredit] = useState("15");
  const [repair, setRepair] = useState(true);

  const fetchData = useCallback(() => {
    getSpreadsV2()
      .then((d) => setSt(d as Status))
      .catch((e) => toast.error(errorMessage(e, "Could not load v2 spreads")));
    getSpreadsV2Backtest()
      .then((d) => setJob(d as Job))
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    fetchData();
  }, [fetchData]);

  useEffect(() => {          // poll while a backtest is going
    if (job?.status !== "running") return;
    const t = setTimeout(() => {
      getSpreadsV2Backtest().then((d) => setJob(d as Job)).catch(() => undefined);
    }, 3000);
    return () => clearTimeout(t);
  }, [job]);

  const scanNow = async () => {
    setRunning(true);
    try {
      const r = (await runSpreadsV2()) as { status: string; reason?: string };
      if (r.status !== "ok") toast.message(r.reason ?? r.status);
      fetchData();
    } catch (e) {
      toast.error(errorMessage(e, "Scan failed"));
    } finally {
      setRunning(false);
    }
  };

  const startBt = async () => {
    try {
      const r = (await startSpreadsV2Backtest({
        ...form,
        split_date: form.split_date || null,
        ablation,
        min_credit_ratio_single: Number(minCredit) / 100,
        repair_prices: repair,
      })) as { status: string };
      if (r.status === "busy") toast.error("A run is already going");
      getSpreadsV2Backtest().then((d) => setJob(d as Job)).catch(() => undefined);
    } catch (e) {
      toast.error(errorMessage(e, "Could not start"));
    }
  };

  // Books no longer running (2H, 1H, v3) are hidden until asked for
  const isRunning = (book: string) => !st?.settings.variants || st.settings.variants.includes(book.replace(/^v2_/, ""));
  const allRows = st ? [...st.open, ...st.closed] : [];
  const rows = showRetired ? allRows : allRows.filter((r) => isRunning(r.book));
  const hiddenTrades = allRows.filter((r) => !isRunning(r.book)).length;
  const btRunning = job?.status === "running";
  if (part === "backtest") {
    return (
      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="text-base">Research spreads v2 / v3: books and filter ablation</CardTitle>
          <CardDescription>Replays the research books on stored bars, priced on the end-of-day chains, after costs and the overnight-gap model.</CardDescription>
        </CardHeader>
        <CardContent className="space-y-4 text-xs">
        <div className="space-y-2">
          <div className="flex flex-wrap items-end gap-3">
            {(["start_date", "end_date", "split_date"] as const).map((k) => (
              <label key={k} className="space-y-1">
                <span className="block text-muted-foreground">{k === "split_date" ? "Train/test split" : k.replace("_", " ")}</span>
                <Input type="date" value={form[k]} onChange={(e) => setForm({ ...form, [k]: e.target.value })} className="w-40" />
              </label>
            ))}
            <label className="flex items-center gap-1">
              <input type="checkbox" checked={ablation} onChange={(e) => setAblation(e.target.checked)} />
              Ablation (2H, 2H + daily veto, each v3 filter alone, the v3 book)
            </label>
            <label className="space-y-1">
              <span className="block text-muted-foreground">Min credit (bull put / bear call)</span>
              <select
                value={minCredit}
                onChange={(e) => setMinCredit(e.target.value)}
                className="h-9 rounded-md border bg-background px-2"
              >
                {["10", "12", "15"].map((v) => (
                  <option key={v} value={v}>
                    {v}% of width
                  </option>
                ))}
              </select>
            </label>
            <label className="flex items-center gap-1" title="Untraded strikes at their settlement price, unpriced strikes from the neighbours' IV, wing at the nearest listed strike">
              <input type="checkbox" checked={repair} onChange={(e) => setRepair(e.target.checked)} />
              Repair missing option prices
            </label>
            <Button size="sm" disabled={btRunning} onClick={startBt}>
              {btRunning ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : <Play className="mr-1 h-4 w-4" />} Run backtest
            </Button>
          </div>
          {btRunning && <p className="text-muted-foreground">Running… {job?.progress}</p>}
          {job?.status === "error" && <p className="text-red-600">{job.error}</p>}
          {job?.result && (
            <div className="space-y-3">
              {job.result.settings && (
                <p className="text-muted-foreground">
                  Run with minimum credit {Math.round(job.result.settings.min_credit_ratio_single * 100)}% ·{" "}
                  {job.result.settings.repair_prices ? "missing prices repaired" : "prices as stored"}
                </p>
              )}
              <StatTable rows={job.result.variants.map((v) => [`${VARIANT_LABEL[v.variant] ?? v.label} · ${v.signal_days} signal days`, v.all])} />
              {job.result.ablation && (
                <div>
                  <p className="mb-1 text-muted-foreground">Ablation, test period only (after costs and the gap model)</p>
                  <StatTable rows={job.result.ablation.map((a) => [VARIANT_LABEL[a.variant] ?? a.label, a.test] as [string, S | undefined])} />
                </div>
              )}
              {job.result.variants.map((v) => (
                <details key={v.variant} className="rounded border p-2">
                  <summary className="cursor-pointer">{VARIANT_LABEL[v.variant] ?? v.label}: by index, spread, regime, exit</summary>
                  <StatTable
                    rows={[
                      ...Object.entries(v.by_symbol),
                      ...(v.by_spread_type
                        ? ([["condor", v.by_spread_type.condor], ["directional", v.by_spread_type.directional]] as [string, S][])
                        : []),
                      ...Object.entries(v.by_strategy).map(([k, s]) => [k.replace(/_/g, " "), s] as [string, S]),
                      ...Object.entries(v.by_regime),
                      ...Object.entries(v.by_exit).map(([k, s]) => [`exit: ${k.replace(/_/g, " ")}`, s] as [string, S]),
                      ...(v.by_period ? ([["train", v.by_period.train], ["test", v.by_period.test]] as [string, S][]) : []),
                    ]}
                  />
                  {v.pricing && (
                    <p className="mt-1 text-muted-foreground">
                      Entry pricing: {v.pricing.all_traded} all legs traded · {v.pricing.with_settle_leg} with a settlement-priced
                      leg · {v.pricing.with_model_leg} with a model-priced leg
                    </p>
                  )}
                  {Object.keys(v.skipped).length > 0 && (
                    <p className="mt-1 text-muted-foreground">
                      Skipped: {Object.entries(v.skipped).map(([k, c]) => `${k} (${c})`).join(" · ")}
                    </p>
                  )}
                </details>
              ))}
              <ul className="list-disc pl-5 text-muted-foreground">
                {job.result.limitations.map((l) => (
                  <li key={l}>{l}</li>
                ))}
              </ul>
            </div>
          )}
        </div>
        </CardContent>
      </Card>
    );
  }
  return (
    <Card>
      <CardHeader>
        <div className="flex items-start justify-between gap-2">
          <div>
            <CardTitle className="text-base">
              Research spreads <Badge variant="outline" className="ml-1">research</Badge>
            </CardTitle>
            <CardDescription>
              NIFTY and SENSEX weeklies, recorded side by side. 2H + daily veto: 2H regime → 1H confirmation → 15m entry,
              only with the daily trend, and no condor when the daily regime is HIGH_VOL or UNSTABLE. MR-A / MR-B (since 22
              Dec 2026, rules only): the previous 1H close at least 1.5 ATR from the 1H EMA20, then a 1H close back inside →
              bear call after a rise, bull put after a fall; MR-B also needs the stretched bar at its Bollinger band. Expiry{" "}
              {st?.settings.min_dte ?? 2}–{st?.settings.max_dte ?? 13} trading days out. Results are after estimated costs.
              Tracked only: no Telegram, not in the live limits or Today&apos;s P&amp;L. AI reviews today:{" "}
              {st ? `${st.ai_reviews_today}/${st.settings.ai_reviews_per_day}` : "—"} (own budget).
            </CardDescription>
          </div>
          <div className="flex gap-1">
            <Button size="sm" variant="outline" onClick={fetchData}><RefreshCw className="h-4 w-4" /></Button>
            <Button size="sm" disabled={running} onClick={scanNow}>
              {running ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : <Play className="mr-1 h-4 w-4" />} Scan now
            </Button>
          </div>
        </div>
      </CardHeader>
      <CardContent className="space-y-4 text-xs">
        {!st ? (
          <Loader2 className="h-4 w-4 animate-spin" />
        ) : !st.enabled ? (
          <p className="text-muted-foreground">Off in config (instruments.option_spreads.v2.enabled).</p>
        ) : (
          <>
            {st.alignment.error && <p className="text-red-600">{st.alignment.error}</p>}
            <div className="overflow-x-auto">
              <table className="w-full">
                <thead className="text-muted-foreground">
                  <tr>
                    {["Book", "Index", "Regime", "Confirmation", "Entry", "Now"].map((h) => (
                      <th key={h} className="px-2 py-1 text-left font-normal">{h}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {Object.entries(st.alignment.variants).flatMap(([v, bySym]) =>
                    Object.entries(bySym).map(([sym, ev]) => (
                      <tr key={`${v}-${sym}`} className="border-t align-top">
                        <td className="px-2 py-1 whitespace-nowrap">{VARIANT_LABEL[v] ?? v}</td>
                        <td className="px-2 py-1 font-medium">{sym}{ev.source && ev.source !== sym ? ` (${ev.source} bars)` : ""}</td>
                        <td className="px-2 py-1"><Badge variant="outline">{ev.regime}</Badge></td>
                        <td className="px-2 py-1"><Mark t={ev.confirm} /></td>
                        <td className="px-2 py-1"><Mark t={ev.entry} /></td>
                        <td className="px-2 py-1">{ev.signal ? <span className="text-green-600">signal</span> : ev.reason ?? "—"}</td>
                      </tr>
                    )),
                  )}
                </tbody>
              </table>
            </div>
            {st.last_scan.at && <p className="text-muted-foreground">Last scan {st.last_scan.at.replace("T", " ")}.</p>}
            {Object.entries(st.record).some(([k, v]) => k !== "all" && isBook(v) && (showRetired || isRunning(k))) && (
              <StatTable
                rows={Object.entries(st.record)
                  .filter(([k, v]) => k !== "all" && isBook(v) && (showRetired || isRunning(k)))
                  .flatMap(([k, v]) => {
                    const b = v as { all: S; condor?: S; directional?: S };
                    const name = VARIANT_LABEL[k.replace(/^v2_/, "")] ?? k;
                    return [
                      [`${name} · all`, b.all],
                      [`${name} · condor`, b.condor],
                      [`${name} · directional`, b.directional],
                    ] as [string, S | undefined][];
                  })}
              />
            )}

            {hiddenTrades > 0 && (
              <Button size="sm" variant="ghost" className="h-7 px-2 text-xs" onClick={() => setShowRetired(!showRetired)}>
                {showRetired ? "Hide retired books" : `Show retired books (${hiddenTrades} trades)`}
              </Button>
            )}
            <div className="overflow-x-auto rounded-md border">
              <table className="w-full">
                <thead className="bg-muted/50 text-left">
                  <tr>
                    {["Signal", "Book", "Index", "Spread", "Strikes", "Expiry (days)", "Credit / width", "Lots", "Regime", "AI", "Status", "Value / exit", "R", "₹"].map((h) => (
                      <th key={h} className="px-2 py-1.5 font-medium">{h}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {rows.map((r) => (
                    <tr key={r.id} className="border-t">
                      <td className="px-2 py-1 whitespace-nowrap">{r.signal_ts.replace("T", " ").slice(0, 16)}</td>
                      <td className="px-2 py-1">{VARIANT_LABEL[r.book.replace(/^v2_/, "")] ?? r.book}</td>
                      <td className="px-2 py-1 font-medium">{r.symbol}</td>
                      <td className="px-2 py-1">{r.strategy.replace(/_/g, " ")}</td>
                      <td className="px-2 py-1 whitespace-nowrap">
                        {(r.legs ?? []).map((l) => (
                          <span key={`${l.side}${l.strike}${l.type}`} className="block">
                            {l.side === "short" ? "Sell" : "Buy"} {l.strike} {l.type} @ {l.price.toFixed(2)}
                          </span>
                        ))}
                        {!r.legs?.length && "—"}
                      </td>
                      <td className="px-2 py-1 whitespace-nowrap">{r.expiry} ({r.dte ?? "—"})</td>
                      <td className="px-2 py-1">{r.credit ?? "—"} / {r.width ?? "—"}</td>
                      <td className="px-2 py-1">{r.lots ?? "—"}</td>
                      <td className="px-2 py-1" title={extraNote(r)}>
                        {r.regime ?? "—"}
                        {extraNote(r) && <span className="block text-muted-foreground">{extraNote(r)}</span>}
                      </td>
                      <td className="px-2 py-1">{review(r)}</td>
                      <td className="px-2 py-1">{r.status}{r.exit_reason ? ` (${r.exit_reason.replace(/_/g, " ")})` : ""}</td>
                      <td className="px-2 py-1">
                        {r.last_value ?? "—"}
                        {r.status === "open" && r.last_check_at && (
                          <span className="block whitespace-nowrap text-muted-foreground">{r.last_check_at.replace("T", " ").slice(5, 16)}</span>
                        )}
                      </td>
                      <Result r={r.status === "open" ? r.open_r : r.pnl_r} inr={r.status === "open" ? r.open_inr : r.pnl_inr} open={r.status === "open"} />
                    </tr>
                  ))}
                  {rows.length === 0 && (
                    <tr><td colSpan={14} className="px-2 py-4 text-center text-muted-foreground">No v2 spreads yet.</td></tr>
                  )}
                </tbody>
              </table>
            </div>
          </>
        )}

      </CardContent>
    </Card>
  );
}
