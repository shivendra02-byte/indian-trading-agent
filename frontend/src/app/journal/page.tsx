"use client";

import { ToolPicker } from "@/components/ToolPicker";
import { useCallback, useEffect, useState } from "react";
import { BarChart3, Bot, Loader2, RefreshCw } from "lucide-react";
import { toast } from "sonner";
import {
  getJournal, getJournalFunnel, getJournalUsage, getLearningReport, getOptionSpreads, markJournalAction, runAiPanel, trackJournal,
} from "@/lib/api";
import {
  DEFAULT_PERIOD, PeriodFilter, describeRange, loadPeriod, periodRange, savePeriod, type Period, type Range,
} from "@/components/PeriodFilter";
import { WhyNoTrade, type Funnel } from "@/components/journal/WhyNoTrade";
import { QuantityInput } from "@/components/journal/QuantityInput";
import { DownloadJournals } from "@/components/journal/DownloadJournals";
import { AiComparison } from "@/components/journal/AiComparison";
import { StrategyRecords } from "@/components/journal/StrategyRecords";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { errorMessage, setupName } from "@/lib/utils";

type Stats = {
  n: number;
  sufficient: boolean;
  win_rate?: number;
  avg_r?: number;
  profit_factor?: number | null;
  avg_mfe_r?: number;
  avg_mae_r?: number;
  pnl_rupees?: number;
};
type Ranked = (Stats & { group: string }) | null;
type Report = {
  min_sample: number;
  records: number;
  closed: number;
  overall: Stats;
  q1_best_setup_trending: { by_setup: Record<string, Stats>; best: Ranked };
  q2_worst_setup_sideways: { by_setup: Record<string, Stats>; worst: Ranked };
  q3_volume_confirmation: { passed_1_5x: Stats; failed_1_5x: Stats; by_volume_ratio: Record<string, Stats> };
  q4_rsi_filter: { rsi_turn_passed: Stats; rsi_turn_failed: Stats };
  q5_agents: { note: string };
  q6_rejected_but_profitable: {
    by_decision: Record<string, Stats>;
    profitable_count: number;
    top_examples: { symbol: string; signal_date: string; setup: string; decision: string; reject_reason: string | null; pnl_r: number }[];
  };
  trailing_vs_fixed: { fixed: Stats; trailing: Stats };
};
type JournalRecord = {
  id: number;
  symbol: string;
  segment: string;
  signal_date: string;
  signal_ts?: string | null;
  repeat_of?: number | null;   // the same signal again while the earlier one was still running
  setup: string;
  direction: string;
  regime: string | null;
  score: number | null;
  decision: string;
  reject_reason: string | null;
  entry: number;
  stop: number;
  target: number;
  track_status: string;
  exit_reason: string | null;
  pnl_r: number | null;
  net_r?: number | null;     // after charges, like ₹
  mfe_r: number | null;
  mae_r: number | null;
  pnl_rupees: number | null;
  user_action?: "taken" | "skipped" | null;
  user_fill_price?: number | null;
  user_exit_price?: number | null;
  user_qty?: number | null;
  user_note?: string | null;
  panel?: { confidence?: number; reasons?: string[]; risks?: string[]; error?: string; skipped?: string } | null;
  // backend/journal/tracker.py _stop_now: the managed stop while the trade is open
  extra?: {
    stop_now?: {
      level: number;
      state: "initial" | "breakeven" | "trailing";
      locked_r: number;
      mfe_r?: number;
      last_close?: number | null;
      at: string;
      alert?: string | null;
    };
  } | null;
};

function StopNow({ r }: { r: JournalRecord }) {
  const sn = r.extra?.stop_now;
  if (r.track_status !== "open" || !sn) return <span className="text-muted-foreground">—</span>;
  const tone = sn.state === "trailing" ? "text-green-600" : sn.state === "breakeven" ? "text-amber-600" : "";
  const title = `Updated ${sn.at.replace("T", " ").slice(0, 16)} · locks ${sn.locked_r >= 0 ? "+" : ""}${sn.locked_r}R` +
    (sn.last_close != null ? ` · last close ${sn.last_close}` : "") + (sn.alert ? ` · Telegram: ${sn.alert}` : "");
  return (
    <span className={tone} title={title}>
      {sn.level} <span className="text-muted-foreground">{sn.state}</span>
    </span>
  );
}

function panelText(r: JournalRecord): string {
  const p = r.panel;
  if (!p) return r.reject_reason ?? "";
  if (p.skipped) return `AI panel not run: ${p.skipped}`;
  if (p.error) return p.error;
  const parts = [`AI confidence ${p.confidence}`, ...(p.reasons ?? [])];
  if (p.risks?.length) parts.push(`Risks: ${p.risks.join("; ")}`);
  return parts.join(" · ");
}

const LOT_SEGMENTS = ["stock_futures", "index_futures", "mcx", "nifty_options"];

// What you did with a shortlisted signal (execution is manual). Feeds the weekly post-mortem,
// which compares your fill and exit with the rules' version of the same trade.
function ActionCell({ r }: { r: JournalRecord }) {
  const [action, setAction] = useState<string>(r.user_action ?? "");
  const [fill, setFill] = useState<string>(r.user_fill_price ? String(r.user_fill_price) : "");
  const [exit, setExit] = useState<string>(r.user_exit_price ? String(r.user_exit_price) : "");
  const [note, setNote] = useState<string>(r.user_note ?? "");
  const save = async (next: { action?: string; fill?: string; exit?: string; note?: string } = {}) => {
    const a = next.action ?? action;
    const f = next.fill ?? fill;
    const x = next.exit ?? exit;
    const n = next.note ?? note;
    try {
      await markJournalAction(r.id, {
        action: a ? (a as "taken" | "skipped") : null,
        fill_price: a === "taken" && f ? Number(f) : null,
        exit_price: a === "taken" && x ? Number(x) : null,
        note: a && n ? n : null,
      });
    } catch (e) {
      toast.error(errorMessage(e, "Could not save"));
    }
  };
  if (!["shortlisted", "approved", "near_miss"].includes(r.decision)) return <span className="text-muted-foreground">—</span>;
  const input = "rounded border bg-background px-1 py-0.5";
  return (
    <div className="flex flex-wrap items-center gap-1">
      <select
        className={input}
        value={action}
        onChange={(e) => {
          setAction(e.target.value);
          void save({ action: e.target.value });
        }}
      >
        <option value="">—</option>
        <option value="taken">Taken</option>
        <option value="skipped">Skipped</option>
      </select>
      {action === "taken" && (
        <>
          <input type="number" step="0.05" placeholder="your fill" className={`w-20 ${input}`} value={fill}
            onChange={(e) => setFill(e.target.value)} onBlur={() => void save()} />
          <input type="number" step="0.05" placeholder="your exit" className={`w-20 ${input}`} value={exit}
            onChange={(e) => setExit(e.target.value)} onBlur={() => void save()} />
          <QuantityInput id={r.id} own={r.user_qty ?? null} unit={LOT_SEGMENTS.includes(r.segment) ? "lots" : "shares"} />
        </>
      )}
      {action && (
        <input type="text" maxLength={500} placeholder={action === "skipped" ? "why skipped?" : "note"}
          className={`w-32 ${input}`} value={note} onChange={(e) => setNote(e.target.value)} onBlur={() => void save()} />
      )}
    </div>
  );
}

function StatLine({ label, s }: { label: string; s: Stats }) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
      <span className="text-muted-foreground">{label}</span>
      {s.n === 0 ? (
        <span className="text-muted-foreground">no closed trades yet</span>
      ) : (
        <span>
          n={s.n} · win {s.win_rate}% · avg {s.avg_r}R
          {!s.sufficient && <span className="ml-1 text-amber-600">(too few)</span>}
        </span>
      )}
    </div>
  );
}

function Question({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="text-sm">{title}</CardTitle>
      </CardHeader>
      <CardContent className="space-y-1">{children}</CardContent>
    </Card>
  );
}

// GET /api/journal/usage (backend/journal/panel.py usage_today)
type Usage = {
  date: string;
  ai_reviews: number;
  ai_limit: number;
  approved_today: number;
  max_new_trades_day: number;
  approved_week: number;
  max_new_trades_week: number;
  fno_open: number;
  fno_max_open: number;
  limit_block: string | null;
  ai_books?: Record<string, { used: number; limit: number | null; reserved: { after: string; reviews: number } | null }>;
  shadow_strategies?: string[];
};

const BOOK_LABEL: Record<string, string> = { futures: "futures", mcx: "MCX", cash: "cash", option_spreads: "spreads" };

const DECISIONS = ["", "shortlisted", "approved", "rejected_panel", "near_miss", "not_selected", "below_score", "soft_rejected"];

// Option spreads live in their own table (option_spreads); shown here read-only (30 Nov 2026).
type SpreadRow = {
  id: number;
  book?: string;          // "live" or a shadow v2 book ("v2_2h", "v2_1h")
  symbol: string;
  strategy: string;
  signal_date: string;
  expiry: string;
  credit: number | null;
  width: number | null;
  lots: number | null;
  legs: { type?: string; strike?: number; side?: string }[] | null;
  decision: string;
  panel_decision: string | null;
  alert: string | null;
  status: string;
  last_value: number | null;
  exit_date: string | null;
  exit_value: number | null;
  exit_reason: string | null;
  pnl_r: number | null;
  pnl_inr: number | null;
  open_r?: number | null;     // open research spreads: result at the last check, after costs
  open_inr?: number | null;
};

function spreadReview(s: SpreadRow): string {
  if (s.decision === "approved") return "AI approved";
  if (s.alert === "sent") return "rules only (alerted)";
  if (s.decision === "rejected_panel") return "AI rejected";
  if (s.panel_decision === "not_sent") return "not reviewed";
  if (!s.panel_decision) return "waiting for review";
  return s.panel_decision;
}

// Open spreads are always shown; closed ones only when their signal date is inside the period.
function inRange(day: string, r: Range): boolean {
  return (!r.from || day >= r.from) && (!r.to || day <= r.to);
}

function OptionSpreadsSection({ range, book }: { range: Range; book: BookChoice }) {
  const [all, setAll] = useState<{ open: SpreadRow[]; closed: SpreadRow[] } | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    // Live = the live spread book; Shadow = the v2 shadow books (4 Dec 2026); All = both
    getOptionSpreads(book)
      .then((res) => setAll(res as { open: SpreadRow[]; closed: SpreadRow[] }))
      .catch((e) => setError(errorMessage(e, "Could not load option spreads")));
  }, [book]);
  const rows = all ? [...all.open, ...all.closed.filter((s) => inRange(s.signal_date, range))] : null;

  return (
    <div className="space-y-2">
      <h2 className="font-semibold">Option spreads</h2>
      <p className="text-xs text-muted-foreground">
        Kept in their own book: every open spread, then the closed ones of the chosen period. Research = the 2H and
        mean reversion spreads, tracked only. Only AI-approved or
        alerted spreads count on Today&apos;s P&amp;L; a spread blocks a new one on the same index only on the day it
        was opened. Details on the Option Spreads page.
      </p>
      {error ? (
        <p className="text-xs text-red-600">{error}</p>
      ) : rows === null ? (
        <Loader2 className="h-4 w-4 animate-spin" />
      ) : (
        <div className="overflow-x-auto rounded-md border">
          <table className="w-full text-xs">
            <thead className="bg-muted/50 text-left">
              <tr>
                {["Date", "Book", "Index", "Spread", "Legs", "Expiry", "Credit / width", "Lots", "Review", "Status", "Value now / exit", "R", "₹"].map((h) => (
                  <th key={h} className="px-2 py-1.5 font-medium">{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((s) => (
                <tr key={s.id} className="border-t">
                  <td className="px-2 py-1">{s.signal_date}</td>
                  <td className="px-2 py-1">{!s.book || s.book === "live" ? "live" : `research ${s.book.replace("v2_", "")}`}</td>
                  <td className="px-2 py-1 font-medium">{s.symbol}</td>
                  <td className="px-2 py-1">{s.strategy.replace(/_/g, " ")}</td>
                  <td className="px-2 py-1 whitespace-nowrap">
                    {(s.legs ?? []).map((l) => `${l.side === "short" || l.side === "sell" ? "S" : "B"} ${l.strike ?? ""}${l.type ?? ""}`).join(" · ") || "—"}
                  </td>
                  <td className="px-2 py-1">{s.expiry}</td>
                  <td className="px-2 py-1">{s.credit ?? "—"} / {s.width ?? "—"}</td>
                  <td className="px-2 py-1">{s.lots ?? "—"}</td>
                  <td className="px-2 py-1">
                    <Badge variant={s.decision === "approved" ? "default" : "outline"}>{spreadReview(s)}</Badge>
                  </td>
                  <td className="px-2 py-1">{s.status}{s.exit_reason ? ` (${s.exit_reason.replace(/_/g, " ")})` : ""}</td>
                  <td className="px-2 py-1">{s.status === "closed" ? `${s.exit_value ?? "—"} on ${s.exit_date ?? "—"}` : s.last_value ?? "—"}</td>
                  <td className={`px-2 py-1 whitespace-nowrap ${(s.pnl_r ?? s.open_r ?? 0) < 0 ? "text-red-600" : "text-green-600"}`}>{s.pnl_r ?? s.open_r ?? "—"}</td>
                  <td className="px-2 py-1 whitespace-nowrap">{(s.pnl_inr ?? s.open_inr)?.toLocaleString("en-IN") ?? "—"}</td>
                </tr>
              ))}
              {rows.length === 0 && (
                <tr><td colSpan={13} className="px-2 py-4 text-center text-muted-foreground">No option spreads yet.</td></tr>
              )}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

const PERIOD_KEY = "journal.period";
type BookChoice = "live" | "shadow" | "all";
const BOOKS: { value: BookChoice; label: string }[] = [
  { value: "live", label: "Live" }, { value: "shadow", label: "Research" }, { value: "all", label: "Both" },
];

export default function JournalPage() {
  const [report, setReport] = useState<Report | null>(null);
  const [records, setRecords] = useState<JournalRecord[]>([]);
  const [decision, setDecision] = useState("");
  const [showRepeats, setShowRepeats] = useState(false);
  const [period, setPeriod] = useState<Period>(DEFAULT_PERIOD);
  const [book, setBook] = useState<BookChoice>("live");
  const [range, setRange] = useState<Range>({});
  const [funnel, setFunnel] = useState<Funnel | null>(null);
  const [loading, setLoading] = useState(true);

  const [usage, setUsage] = useState<Usage | null>(null);

  // Live / Shadow / All and the period (this week by default) filter the records; the funnel
  // ("why no trade") covers the same period. The learning report stays all-time.
  const fetchData = useCallback((dec: string, p: Period, bk: BookChoice) => {
    const r = periodRange(p);
    const today = periodRange(DEFAULT_PERIOD).to ?? "";   // "this week" ends today
    Promise.all([getLearningReport(),
      getJournal({ decision: dec || undefined, book: bk, date_from: r.from, date_to: r.to, limit: 1000 }),
      getJournalUsage().catch(() => null),
      getJournalFunnel(r.from ?? "2000-01-01", r.to ?? today).catch(() => null)])
      .then((res) => {
        const [rep, jr, us, fn] = res as [Report, { records: JournalRecord[] }, Usage | null, Funnel | null];
        setReport(rep);
        setRecords(jr.records);
        setUsage(us);
        setFunnel(fn);
        setPeriod(p);
        setRange(r);
      })
      .catch((e) => toast.error(errorMessage(e, "Could not load the journal")))
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => {
    fetchData("", loadPeriod(PERIOD_KEY), "live");
  }, [fetchData]);

  const changeDecision = (value: string) => {
    setDecision(value);
    setLoading(true);
    fetchData(value, period, book);
  };

  const changePeriod = (p: Period) => {
    setPeriod(p);
    savePeriod(PERIOD_KEY, p);
    setLoading(true);
    fetchData(decision, p, book);
  };

  const changeBook = (value: BookChoice) => {
    setBook(value);
    setLoading(true);
    fetchData(decision, period, value);
  };

  const runPanel = async () => {
    setLoading(true);
    try {
      const r = (await runAiPanel()) as { status: string; reason?: string; approved?: string[]; rejected?: string[] };
      if (r.status === "ok") {
        toast.success(`AI panel: ${r.approved?.length ?? 0} approved, ${r.rejected?.length ?? 0} rejected`);
      } else {
        toast.message(`AI panel ${r.status}${r.reason ? `: ${r.reason}` : ""}`);
      }
    } catch (e) {
      toast.error(errorMessage(e, "AI panel failed"));
    }
    fetchData(decision, period, book);
  };

  const refresh = async () => {
    setLoading(true);
    try {
      await trackJournal();
    } catch (e) {
      toast.error(errorMessage(e, "Tracking failed"));
    }
    fetchData(decision, period, book);
  };

  const repeats = new Map<number, number>();
  for (const r of records) if (r.repeat_of) repeats.set(r.repeat_of, (repeats.get(r.repeat_of) ?? 0) + 1);
  const hidden = records.filter((r) => r.repeat_of).length;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center gap-3">
        <div>
          <h1 className="text-2xl font-bold">Trade Journal</h1>
          <p className="text-sm text-muted-foreground">
            Two groups: live strategies, which alert you, and research strategies, which are only tracked.
          </p>
          {usage && (
            <p className="text-xs mt-1">
              Today: AI reviews{" "}
              <span className={usage.ai_reviews >= usage.ai_limit ? "font-medium text-amber-600" : "font-medium"}>
                {usage.ai_reviews}/{usage.ai_limit}
              </span>
              {usage.ai_books && (
                <span className="text-muted-foreground">
                  {" ("}
                  {Object.entries(usage.ai_books)
                    .filter(([, b]) => b.limit !== null)
                    .map(([k, b]) => `${BOOK_LABEL[k] ?? k} ${b.used}/${b.limit}`
                      + (b.reserved ? `, ${b.reserved.reviews} kept for ${b.reserved.after}+` : ""))
                    .join(" · ")}
                  {")"}
                </span>
              )}
              {" · "}approved trades {usage.approved_today}/{usage.max_new_trades_day}
              {" · "}this week {usage.approved_week}/{usage.max_new_trades_week}
              {" · "}F&amp;O open {usage.fno_open}/{usage.fno_max_open}
              {usage.shadow_strategies && usage.shadow_strategies.length > 0 && (
                <span className="text-muted-foreground">
                  {" · "}other strategies are research: tracked, not reviewed
                </span>
              )}
              {usage.limit_block && (
                <span className="ml-1 text-red-600">· new trades blocked: {usage.limit_block}</span>
              )}
            </p>
          )}
        </div>
        <Button className="ml-auto" variant="outline" size="sm" onClick={runPanel} disabled={loading}
          title="Review shortlisted trades whose entry window is still open (the scans do this automatically)">
          <Bot className="mr-1 h-4 w-4" /> Run AI panel
        </Button>
        <Button variant="outline" size="sm" onClick={refresh} disabled={loading}>
          <RefreshCw className="mr-1 h-4 w-4" /> Update outcomes
        </Button>
        <DownloadJournals />
      </div>

      <div role="group" aria-label="Group" className="flex w-fit rounded-lg bg-card p-1 ring-1 ring-border">
        {BOOKS.map((b) => (
          <button key={b.value} type="button" aria-pressed={b.value === book} onClick={() => changeBook(b.value)}
                  className={`rounded-md px-4 py-1.5 text-sm font-medium ${b.value === book ? "bg-primary text-primary-foreground" : ""}`}>{b.label}</button>
        ))}
      </div>
      <StrategyRecords show={book === "live" ? ["live"] : book === "shadow" ? ["research"] : ["live", "research"]} />

      {loading && !report ? (
        <Loader2 className="h-6 w-6 animate-spin" />
      ) : report ? (
        <>
          <Card>
            <CardContent className="grid gap-3 pt-6 text-sm sm:grid-cols-4">
              <div><p className="text-xs text-muted-foreground">Records</p><p className="text-lg font-semibold">{report.records}</p></div>
              <div><p className="text-xs text-muted-foreground">Closed</p><p className="text-lg font-semibold">{report.closed}</p></div>
              <div><p className="text-xs text-muted-foreground">Win rate · avg R after charges</p><p className="text-lg font-semibold">{report.overall.n ? `${report.overall.win_rate}% · ${report.overall.avg_r}R` : "—"}</p></div>
              <div><p className="text-xs text-muted-foreground">Fixed vs trailing (avg R before charges)</p><p className="text-lg font-semibold">{report.trailing_vs_fixed.fixed.avg_r ?? "—"} vs {report.trailing_vs_fixed.trailing.avg_r ?? "—"}</p></div>
              <p className="text-xs text-muted-foreground sm:col-span-4">
                Conclusions need at least {report.min_sample} closed trades per group; smaller groups are marked &quot;too few&quot;.
              </p>
            </CardContent>
          </Card>

          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs text-muted-foreground">Period</span>
            <PeriodFilter value={period} onChange={changePeriod} />
            <span className="text-xs text-muted-foreground">{describeRange(range)}</span>
          </div>

          <div className="space-y-2">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="font-semibold">Signals of the futures and MCX scans</h2>
              <span className="text-xs text-muted-foreground">{records.length} · {describeRange(range)}</span>
              {hidden > 0 && (
                <Button size="sm" variant="ghost" className="h-7 px-2 text-xs" onClick={() => setShowRepeats(!showRepeats)}>
                  {showRepeats ? "Hide repeats" : `Show ${hidden} ${hidden === 1 ? "repeat" : "repeats"}`}
                </Button>
              )}
              <select
                aria-label="Decision"
                className="ml-auto rounded-md border bg-background px-2 py-1 text-xs"
                value={decision}
                onChange={(e) => changeDecision(e.target.value)}
              >
                {DECISIONS.map((d) => <option key={d} value={d}>{d || "all decisions"}</option>)}
              </select>
            </div>
            <div className="overflow-x-auto rounded-md border">
              <table className="w-full text-xs">
                <thead className="bg-muted/50 text-left">
                  <tr>
                    {["Date", "Symbol", "Setup", "Regime", "Score", "Decision", "Entry / Stop / Target", "Stop now", "Status", "Exit", "R after charges", "MFE / MAE", "₹", "You"].map((h) => (
                      <th key={h} className="px-2 py-1.5 font-medium">{h}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {records.filter((r) => showRepeats || !r.repeat_of).map((r) => (
                    <tr key={r.id} className="border-t">
                      <td className="px-2 py-1">
                        {r.signal_date}
                        {r.signal_ts && <span className="block text-muted-foreground">{r.signal_ts.slice(11, 16)}</span>}
                      </td>
                      <td className="px-2 py-1 font-medium">
                        {r.symbol}
                        {(repeats.get(r.id) ?? 0) > 0 && !showRepeats && (
                          <span className="block font-normal text-muted-foreground">
                            signalled {repeats.get(r.id)} more {repeats.get(r.id) === 1 ? "time" : "times"}
                          </span>
                        )}
                        {r.repeat_of && <span className="block font-normal text-muted-foreground">repeat</span>}
                      </td>
                      <td className="px-2 py-1">{setupName(r.setup, r.direction)} {r.direction === "short" ? "↓" : "↑"}</td>
                      <td className="px-2 py-1">{r.regime}</td>
                      <td className="px-2 py-1">{r.score?.toFixed(0)}</td>
                      <td className="px-2 py-1" title={panelText(r)}>
                        <Badge variant={r.decision === "approved" ? "default" : "outline"}>{r.decision.replaceAll("_", " ")}</Badge>
                        {r.decision === "near_miss" && r.reject_reason && (
                          <div className="max-w-64 text-[11px] leading-tight text-amber-700 dark:text-amber-400">
                            {r.reject_reason.replace("near miss: ", "failed: ")}
                          </div>
                        )}
                        {r.panel?.confidence !== undefined && (
                          <span className="ml-1 text-muted-foreground">AI {r.panel.confidence}</span>
                        )}
                        {r.panel && (r.panel.error || r.panel.skipped || r.panel.reasons?.length) ? (
                          <details className="mt-0.5 max-w-64 text-[11px] leading-tight">
                            <summary className={`cursor-pointer select-none ${r.panel.error ? "text-red-600" : "text-muted-foreground"}`}>
                              {r.panel.error ? "AI error" : r.panel.skipped ? "AI not run" : "AI reasons"}
                            </summary>
                            <p className={`mt-0.5 ${r.panel.error ? "text-red-600" : "text-muted-foreground"}`}>
                              {r.panel.error ?? (r.panel.skipped ? r.panel.skipped : panelText(r))}
                            </p>
                          </details>
                        ) : null}
                      </td>
                      <td className="px-2 py-1">{r.entry} / {r.stop} / {r.target}</td>
                      <td className="px-2 py-1"><StopNow r={r} /></td>
                      <td className="px-2 py-1">{r.track_status}</td>
                      <td className="px-2 py-1">{r.exit_reason ?? "—"}</td>
                      <td className={`px-2 py-1 ${(r.net_r ?? 0) < 0 ? "text-red-600" : "text-green-600"}`}>
                        {r.net_r ?? "—"}
                        {r.net_r != null && r.net_r !== r.pnl_r && <span className="block text-muted-foreground">{r.pnl_r} before</span>}
                      </td>
                      <td className="px-2 py-1">{r.mfe_r ?? "—"} / {r.mae_r ?? "—"}</td>
                      <td className="px-2 py-1">{r.pnl_rupees?.toLocaleString("en-IN") ?? "—"}</td>
                      <td className="px-2 py-1"><ActionCell r={r} /></td>
                    </tr>
                  ))}
                  {records.length === 0 && (
                    <tr><td colSpan={14} className="px-2 py-4 text-center text-muted-foreground">
                      No {book === "all" ? "" : book} records in this period — see &quot;Why no trade?&quot; under Analysis below for what stopped them.
                    </td></tr>
                  )}
                </tbody>
              </table>
            </div>
            <p className="text-xs text-muted-foreground">
              ₹ figures use notional sizing (₹10,000 risk, max ₹2.5L per stock) and delivery charges, for every record, research trades included.
              R is after the same charges; &quot;before&quot; is the R without them.
            </p>
          </div>

          <OptionSpreadsSection range={range} book={book} />

          {/* Frontend tidy-up (11 Dec 2026): the records come first; the analysis cards sit behind one selector. */}
          <ToolPicker
            storageKey="journal.analysis"
            defaultKey="why"
            icon={BarChart3}
            title="Analysis"
            description="Pick one. Why no trade? and the AI check use the period above; the six questions are all-time."
            tools={[
              { key: "why", label: "Why no trade?", hint: "scan funnel and AI decisions for the period" },
              { key: "ai", label: "Is the AI review worth it?", hint: "approved vs rejected vs not reviewed" },
              { key: "questions", label: "Six questions", hint: "the learning report (all-time)" },
            ]}
            render={(k) => (
              <>
                {k === "why" && <WhyNoTrade funnel={funnel} rangeLabel={describeRange(range)} />}
                {k === "ai" && <AiComparison />}
                {k === "questions" && (
            <div className="grid gap-4 md:grid-cols-2">
              <Question title="1. Best setup in trending markets">
                {Object.entries(report.q1_best_setup_trending.by_setup).map(([k, v]) => <StatLine key={k} label={k} s={v} />)}
                {report.q1_best_setup_trending.best && <p className="text-xs font-medium">Best so far: {report.q1_best_setup_trending.best.group}</p>}
              </Question>
              <Question title="2. Weakest setup in sideways markets">
                {Object.entries(report.q2_worst_setup_sideways.by_setup).map(([k, v]) => <StatLine key={k} label={k} s={v} />)}
                {report.q2_worst_setup_sideways.worst && <p className="text-xs font-medium">Weakest so far: {report.q2_worst_setup_sideways.worst.group}</p>}
              </Question>
              <Question title="3. Does 1.5× volume help breakouts?">
                <StatLine label="Volume ≥ 1.5×" s={report.q3_volume_confirmation.passed_1_5x} />
                <StatLine label="Volume < 1.5× (research)" s={report.q3_volume_confirmation.failed_1_5x} />
              </Question>
              <Question title="4. Does the RSI filter help pullbacks?">
                <StatLine label="RSI turn passed" s={report.q4_rsi_filter.rsi_turn_passed} />
                <StatLine label="RSI turn failed (research)" s={report.q4_rsi_filter.rsi_turn_failed} />
              </Question>
              <Question title="5. Which AI agent is most useful?">
                <p className="text-xs text-muted-foreground">{report.q5_agents.note}</p>
              </Question>
              <Question title="6. Rejected trades that would have made money">
                {Object.entries(report.q6_rejected_but_profitable.by_decision).map(([k, v]) => <StatLine key={k} label={k} s={v} />)}
                <p className="text-xs">{report.q6_rejected_but_profitable.profitable_count} rejected ideas closed in profit.</p>
              </Question>
            </div>
                )}
              </>
            )}
          />
        </>
      ) : null}
    </div>
  );
}
