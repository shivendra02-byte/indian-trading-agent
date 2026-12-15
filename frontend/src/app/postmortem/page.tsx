"use client";

import { useCallback, useEffect, useState } from "react";
import ReactMarkdown from "react-markdown";
import { Download, Loader2, Play } from "lucide-react";
import { toast } from "sonner";
import { getPostmortem, listPostmortems, postmortemFileUrl, runPostmortem } from "@/lib/api";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { errorMessage, setupName } from "@/lib/utils";
import { OutcomeSummaryTable, type OutcomeSummary } from "@/components/scans/OutcomeSummaryTable";

type Stats = {
  n: number;
  sufficient: boolean;
  win_rate?: number;
  avg_r?: number;
  profit_factor?: number | null;
  avg_mfe_r?: number;
  avg_mae_r?: number;
  pnl_rupees?: number;
  sharpe_annual?: number | null;
  sortino_annual?: number | null;
  // 5 Dec 2026: separate signal days; evidence = enough trades on enough days (older reports lack these)
  days?: number;
  evidence?: boolean;
  ratios_hidden?: boolean;
  // 14 Dec 2026: ₹ per R on losing / winning trades (MCX lots can risk up to 3.5%, so R hides ₹)
  rupees_per_r_loss?: number | null;
  rupees_per_r_win?: number | null;
};
type LiveVsBacktest = {
  backtest_run: number | null;
  same_rules_as_live: boolean | null;
  backtest: { n: number | null; win_rate: number | null; avg_r: number | null };
  live: { n: number; days: number | null; win_rate: number | null; avg_r: number | null };
  win_rate_range?: [number, number];
  avg_r_range?: [number, number];
  verdict: "inside" | "below" | "above" | "too_few" | "no_backtest";
};
type Rolling = {
  weeks: number;
  from: string;
  to: string;
  closed: number;
  books: Record<"paper" | "shadow" | "shadow_strategies" | "taken" | "all", Stats> & { near_miss?: Stats };
  near_miss_by_reason?: Record<string, Stats>;
  by_setup_all: Record<string, Stats>;
  by_segment: Record<string, Stats>;
  by_stage: Record<string, Stats>;
  ai_value: { approved: Stats; rejected_or_not_sent: Stats; evidence: boolean };
  mcx_by_commodity_setup?: McxTable;
};
type McxTable = { paper: Record<string, Stats>; all: Record<string, Stats> };
type WeekRow = { week_start: string; week_end: string; created_at: string; ai_status: string | null; headline: Stats | null };
type Expectation = {
  run_id: number;
  rule_set: string;
  same_rules_as_live: boolean;
  period: string;
  shortlisted: Stats | null;
  all_trackable: Stats | null;
};
type Summary = {
  retired_closes?: { n: number; pnl_r: number; pnl_rupees: number; by_setup: Record<string, number> };
  week_start: string;
  week_end: string;
  min_sample: number;
  min_days?: number;
  closed: number;
  books: Record<"paper" | "shadow" | "taken" | "all", Stats> & { shadow_strategies?: Stats; near_miss?: Stats };
  near_miss_by_reason?: Record<string, Stats>;
  other_books?: OtherBooks; // 15 Dec 2026: option spreads and momentum; older reports lack it
  your_trades_vs_system?: YourTradesVsSystem;
  previous_4_weeks: { paper: Stats; all: Stats };
  by_setup: Record<string, Stats>;
  by_setup_basis?: "paper" | "all";
  by_stage?: Record<string, Stats>;
  stage_labels?: Record<string, string>;
  rolling?: Rolling;
  live_vs_backtest?: Record<string, LiveVsBacktest>;
  by_setup_all: Record<string, Stats>;
  by_regime: Record<string, Stats>;
  by_segment: Record<string, Stats>;
  by_exit: Record<string, Stats>;
  mcx_by_commodity_setup?: McxTable;
  tags: Record<string, number>;
  paper_tags: Record<string, number>;
  tag_labels: Record<string, string>;
  user_marked: { taken: number; skipped: number; unmarked_paper: number };
  your_execution?: {
    taken_with_fill: number;
    taken_with_exit: number;
    avg_entry_diff_r: number | null;
    your_avg_r: number | null;
    rules_avg_r_same_trades: number | null;
    total_deviation_r: number | null;
    exit_better: number;
    exit_worse: number;
    same_as_rules: number;
    skip_notes: { symbol: string; note: string }[];
  };
  ideas?: {
    error?: string;
    closed_this_week?: { symbol: string; direction: string; source: string; pattern: string; exit_reason: string; result_r: number | null }[];
    record_by_source?: Record<string, OutcomeSummary>;
    all?: OutcomeSummary;
  };
  open_at_week_end: { symbol: string; segment: string; setup: string; direction: string; mfe_r: number | null }[];
  backtest_expectation: Record<string, Expectation>;
  adherence: { approved_week?: number; shortlisted_week?: number; max_open_at_once: number; issues: string[] };
};
type OtherBooks = {
  error?: string;
  labels?: Record<string, string>;
  note?: string;
  week?: Record<string, Stats>;
  rolling?: Record<string, Stats>;
  rolling_by_kind?: Record<string, Stats>;
  open_now?: Record<string, number>;
};
type SystemView = {
  symbol: string;
  contract: string | null;
  exchange: string;
  direction: string;
  entry_time: string;
  status: string | null;
  result_r: number | null;
  verdict: "signalled" | "rejected" | "not_scanned";
  decision?: string;
  setup?: string;
  reason?: string | null;
  reasons?: string[];
};
type YourTradesVsSystem = {
  error?: string;
  trades?: SystemView[];
  summary?: Record<string, { n: number; total_r: number; with_result: number }>;
};
type Trade = {
  id: number;
  segment: string;
  symbol: string;
  setup: string;
  direction: string;
  regime: string | null;
  book: string;
  exit_ts: string | null;
  exit_reason: string | null;
  pnl_r: number | null;
  mfe_r: number | null;
  tags: string[];
  user_action: string | null;
  user_r?: number;
  deviation_r?: number;
  entry_diff_r?: number;
};
type Postmortem = {
  week_start: string;
  created_at: string;
  summary: Summary;
  trades: Trade[];
  ai_status: string | null;
  ai_model: string | null;
  ai_review: string | null;
};

const BOOK_LABEL: Record<string, string> = {
  paper: "Shortlisted (paper book)",
  shadow: "Shadow (tracked, not picked)",
  shadow_strategies: "Shadow strategies (on trial, never alerted)",
  near_miss: "Near misses (failed one context check, watch ideas)",
  taken: "Marked as taken by you",
  all: "Everything tracked, all books mixed (don't judge the rules on this)",
};

const VIEW_LABEL: Record<string, string> = {
  signalled: "system signalled it",
  rejected: "system saw it, rejected",
  not_scanned: "not scanned",
};

const VERDICT: Record<LiveVsBacktest["verdict"], { label: string; cls: string }> = {
  inside: { label: "inside the backtest range", cls: "text-emerald-600" },
  below: { label: "below the backtest range", cls: "text-red-600" },
  above: { label: "above the backtest range", cls: "text-emerald-600" },
  too_few: { label: "too few live trades to tell", cls: "text-muted-foreground" },
  no_backtest: { label: "no backtest of this segment", cls: "text-muted-foreground" },
};

// Enough trades on enough separate days to read as evidence (older reports: trades only).
const isEvidence = (s: Stats) => s.evidence ?? s.sufficient;

function StatsRows({ rows }: { rows: [string, Stats | null | undefined][] }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-xs">
        <thead className="text-muted-foreground">
          <tr>
            {["Group", "Trades", "Days", "Win", "Avg R", "PF", "₹", "₹/R lost · won", "Sharpe", "Sortino"].map((h) => (
              <th key={h} className={`px-2 py-1 font-medium ${h === "Group" ? "text-left" : "text-right"}`}>{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map(([label, s]) => (
            <tr key={label} className="border-t">
              <td className="px-2 py-1">{label}</td>
              {!s || s.n === 0 ? (
                <td colSpan={9} className="px-2 py-1 text-right text-muted-foreground">no closed trades</td>
              ) : (
                <>
                  <td className="px-2 py-1 text-right">
                    {s.n}
                    {!isEvidence(s) && (
                      <span className="text-amber-600" title="Too few trades or too few separate days to conclude anything"> *</span>
                    )}
                  </td>
                  <td className="px-2 py-1 text-right">{s.days ?? "—"}</td>
                  <td className="px-2 py-1 text-right">{s.win_rate}%</td>
                  <td className={`px-2 py-1 text-right ${(s.avg_r ?? 0) < 0 ? "text-red-600" : "text-emerald-600"}`}>{s.avg_r}R</td>
                  <td className="px-2 py-1 text-right">{s.profit_factor ?? "—"}</td>
                  <td className="px-2 py-1 text-right">{s.pnl_rupees?.toLocaleString("en-IN") ?? "—"}</td>
                  <td
                    className={`px-2 py-1 text-right ${
                      (s.rupees_per_r_loss ?? 0) > 1.25 * (s.rupees_per_r_win ?? Infinity) ? "text-red-600" : ""
                    }`}
                    title="₹ per R on losing trades · on winning trades. Red: a lost R costs well over a won R earns"
                  >
                    {s.rupees_per_r_loss != null || s.rupees_per_r_win != null
                      ? `${s.rupees_per_r_loss?.toLocaleString("en-IN") ?? "—"} · ${s.rupees_per_r_win?.toLocaleString("en-IN") ?? "—"}`
                      : "—"}
                  </td>
                  {/* 5 Dec 2026: ratios from a week or a few clustered days are noise (a Sortino of 38,493) */}
                  <td className="px-2 py-1 text-right">{isEvidence(s) ? (s.sharpe_annual ?? "—") : "—"}</td>
                  <td className="px-2 py-1 text-right">{isEvidence(s) ? (s.sortino_annual ?? "—") : "—"}</td>
                </>
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// Option spreads and the momentum book keep their trades outside the Trade Journal (15 Dec 2026).
function OtherBooksCard({ books, weeks }: { books: OtherBooks; weeks: number }) {
  const named = (group?: Record<string, Stats>) =>
    Object.entries(group ?? {}).map(([k, v]) => [books.labels?.[k] ?? k, v] as [string, Stats]);
  const open = Object.entries(books.open_now ?? {}).filter(([, n]) => n > 0);
  return (
    <Card>
      <CardHeader className="pb-2"><CardTitle className="text-sm">Option spreads, momentum and the live total</CardTitle></CardHeader>
      <CardContent className="space-y-3">
        {books.error ? (
          <p className="text-xs text-red-600">Could not read these books: {books.error}</p>
        ) : (
          <>
            <p className="text-xs font-medium">This week</p>
            <StatsRows rows={named(books.week)} />
            <p className="text-xs font-medium">Last {weeks} weeks</p>
            <StatsRows rows={named(books.rolling)} />
            {Object.keys(books.rolling_by_kind ?? {}).length > 0 && (
              <>
                <p className="text-xs font-medium">Last {weeks} weeks, by type</p>
                <StatsRows rows={named(books.rolling_by_kind)} />
              </>
            )}
            <p className="text-xs text-muted-foreground">
              {books.note}
              {open.length > 0 && ` Open when this report was built: ${open.map(([k, n]) => `${books.labels?.[k] ?? k} ${n}`).join(", ")}.`}
            </p>
          </>
        )}
      </CardContent>
    </Card>
  );
}

// "orb short" -> "orb ↓" with the display name ("breakout short" -> "breakdown").
function setupLabel(key: string): string {
  const [setup, direction] = key.split(" ");
  return `${setupName(setup, direction)} ${direction === "short" ? "↓" : direction === "long" ? "↑" : direction ?? ""}`;
}

// Monday..Sunday of the current week, local date (asked 24 Nov 2026: check a week mid-way).
function currentWeek(): { start: string; end: string } {
  const d = new Date();
  const monday = new Date(d.getFullYear(), d.getMonth(), d.getDate() - ((d.getDay() + 6) % 7));
  const sunday = new Date(monday.getFullYear(), monday.getMonth(), monday.getDate() + 6);
  const iso = (x: Date) =>
    `${x.getFullYear()}-${String(x.getMonth() + 1).padStart(2, "0")}-${String(x.getDate()).padStart(2, "0")}`;
  return { start: iso(monday), end: iso(sunday) };
}

export default function PostmortemPage() {
  const [thisWeek] = useState(currentWeek);
  const [weeks, setWeeks] = useState<WeekRow[]>([]);
  const [selected, setSelected] = useState<string>("");
  const [pm, setPm] = useState<Postmortem | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [withAi, setWithAi] = useState(true);

  const fetchWeek = useCallback((week: string) => {
    getPostmortem(week)
      .then((r) => setPm(r as Postmortem))
      .catch((e) => {
        setPm(null);
        const msg = errorMessage(e, "Could not load that week");
        if (msg.includes("no post-mortem")) toast.message("Not built yet. Press \"Run this week so far\" to see the trades closed so far.");
        else toast.error(msg);
      })
      .finally(() => setLoading(false));
  }, []);

  const fetchWeeks = useCallback(() => {
    listPostmortems()
      .then((r) => {
        const stored = (r as { weeks: WeekRow[] }).weeks;
        const list = stored.some((w) => w.week_start === thisWeek.start)
          ? stored
          : [{ week_start: thisWeek.start, week_end: thisWeek.end, created_at: "", ai_status: null, headline: null }, ...stored];
        setWeeks(list);
        // open the newest stored report; this week shows once it has been run
        const first = stored[0]?.week_start ?? list[0].week_start;
        setSelected(first);
        fetchWeek(first);
      })
      .catch((e) => {
        toast.error(errorMessage(e, "Could not load post-mortems"));
        setLoading(false);
      });
  }, [fetchWeek, thisWeek]);

  useEffect(() => {
    fetchWeeks();
  }, [fetchWeeks]);

  const pick = (week: string) => {
    setSelected(week);
    setLoading(true);
    fetchWeek(week);
  };

  const runNow = async () => {
    setBusy(true);
    try {
      const r = (await runPostmortem({ week_start: selected || undefined, with_ai: withAi })) as {
        week_start: string;
        closed: number;
        ai_status: string;
      };
      toast.success(`Week of ${r.week_start}: ${r.closed} closed trades · AI ${r.ai_status}`);
      setLoading(true);
      fetchWeeks();
    } catch (e) {
      toast.error(errorMessage(e, "Post-mortem failed"));
    } finally {
      setBusy(false);
    }
  };

  const s = pm?.summary;
  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold">Weekly post-mortem</h1>
        <p className="text-sm text-muted-foreground">
          Runs every Saturday at 08:00 on the week&apos;s closed trades. It explains and proposes; it never changes a rule.
          Verdicts rest on the last 8 weeks. Groups marked * have fewer than 30 trades or fewer than 15 separate days
          (trades on one day move together): read them as anecdotes, not evidence. Sharpe and Sortino show only for groups
          that are evidence.
        </p>
      </div>

      <Card>
        <CardContent className="flex flex-wrap items-end gap-3 pt-6 text-sm">
          <label className="flex flex-col gap-1">
            <span className="text-xs text-muted-foreground">Week</span>
            <select className="rounded border bg-background px-2 py-1" value={selected} onChange={(e) => pick(e.target.value)}>
              {weeks.length === 0 && <option value="">No post-mortems yet</option>}
              {weeks.map((w) => (
                <option key={w.week_start} value={w.week_start}>
                  {w.week_start} → {w.week_end}
                  {w.week_start === thisWeek.start ? (w.created_at ? " · this week so far" : " · this week (not run yet)") : ""}
                  {w.headline?.n ? ` · ${w.headline.n} paper trades, ${w.headline.avg_r}R avg` : ""}
                </option>
              ))}
            </select>
          </label>
          <label className="flex items-center gap-2 pb-1 text-xs">
            <input type="checkbox" checked={withAi} onChange={(e) => setWithAi(e.target.checked)} />
            Include the AI review (one Claude call)
          </label>
          <Button size="sm" onClick={runNow} disabled={busy}>
            {busy ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : <Play className="mr-1 h-4 w-4" />}
            {selected === thisWeek.start ? (pm ? "Update this week so far" : "Run this week so far") : "Re-run this week"}
          </Button>
          {pm && (
            <a href={postmortemFileUrl(pm.week_start)}
               className="inline-flex items-center gap-1 rounded border px-3 py-1.5 text-xs text-primary hover:bg-muted">
              <Download className="h-4 w-4" /> Download (Excel)
            </a>
          )}
        </CardContent>
      </Card>

      {loading ? (
        <div className="flex justify-center py-10"><Loader2 className="h-6 w-6 animate-spin" /></div>
      ) : !s || !pm ? (
        <p className="text-sm text-muted-foreground">No post-mortem yet. The first one runs on Saturday, or use the button above.</p>
      ) : (
        <>
          <Card>
            <CardHeader className="pb-2">
              <CardTitle className="text-sm">
                Week of {s.week_start} · {s.closed} closed records
                <span className="font-normal text-muted-foreground"> · generated {pm.created_at}</span>
              </CardTitle>
            </CardHeader>
            <CardContent className="space-y-4">
              <StatsRows rows={[
                ...(Object.keys(BOOK_LABEL) as (keyof typeof BOOK_LABEL)[]).map(
                  (k) => [BOOK_LABEL[k], s.books[k as keyof Summary["books"]]] as [string, Stats],
                ),
                ["Previous 4 weeks: shortlisted", s.previous_4_weeks.paper],
                ...Object.entries(s.backtest_expectation).map(([seg, e]) => [
                  `Backtest #${e.run_id} ${seg} (${e.rule_set}${e.same_rules_as_live ? "" : ", older rules"}): shortlisted`,
                  e.shortlisted,
                ] as [string, Stats | null]),
              ]} />
              {(s.retired_closes?.n ?? 0) > 0 && (
                <p className="text-xs text-muted-foreground">
                  Left out of every number: {s.retired_closes?.n} records closed because their book was retired
                  (at their last price, {s.retired_closes?.pnl_r}R) — not results of the rules.
                </p>
              )}
              <p className="text-xs text-muted-foreground">
                You marked {s.user_marked.taken} taken and {s.user_marked.skipped} skipped;{" "}
                {s.user_marked.unmarked_paper} shortlisted trades are unmarked (mark them on the Trade Journal page).
              </p>
            </CardContent>
          </Card>

          {s.other_books && <OtherBooksCard books={s.other_books} weeks={s.rolling?.weeks ?? 8} />}

          {s.rolling && (
            <Card>
              <CardHeader className="pb-2">
                <CardTitle className="text-sm">
                  Last {s.rolling.weeks} weeks · {s.rolling.closed} closed records
                  <span className="font-normal text-muted-foreground"> · {s.rolling.from} → {s.rolling.to} · what the verdicts rest on</span>
                </CardTitle>
              </CardHeader>
              <CardContent className="space-y-4">
                <StatsRows rows={(Object.keys(BOOK_LABEL) as (keyof Rolling["books"])[]).map(
                  (k) => [BOOK_LABEL[k], s.rolling?.books[k]] as [string, Stats | undefined],
                )} />
                <div className="space-y-1">
                  <p className="text-xs font-medium">Does the AI panel add value? Live setups by where they ended up</p>
                  <StatsRows rows={Object.entries(s.rolling.by_stage).map(
                    ([k, v]) => [s.stage_labels?.[k] ?? k.replaceAll("_", " "), v] as [string, Stats],
                  )} />
                  <p className="text-xs text-muted-foreground">
                    {s.rolling.ai_value.evidence
                      ? `AI approved ${s.rolling.ai_value.approved.avg_r}R per trade vs ${s.rolling.ai_value.rejected_or_not_sent.avg_r}R for the ones it rejected or never saw.`
                      : `Not enough yet: AI-approved ${s.rolling.ai_value.approved.n ?? 0} trades, rejected or not sent ${s.rolling.ai_value.rejected_or_not_sent.n} (each needs ${s.min_sample} trades on ${s.min_days ?? 15} days).`}
                  </p>
                </div>
                {s.live_vs_backtest && Object.keys(s.live_vs_backtest).length > 0 && (
                  <div className="space-y-1">
                    <p className="text-xs font-medium">Live paper book vs its backtest</p>
                    <ul className="space-y-1 text-xs">
                      {Object.entries(s.live_vs_backtest).map(([seg, v]) => (
                        <li key={seg}>
                          <span className="font-medium">{seg}</span>: live {v.live.n} trades
                          {v.live.n ? ` (${v.live.days} days), ${v.live.win_rate}% win, ${v.live.avg_r}R` : ""} · backtest
                          #{v.backtest_run}{v.same_rules_as_live ? "" : " (older rules)"} {v.backtest.win_rate ?? "—"}% win,{" "}
                          {v.backtest.avg_r ?? "—"}R
                          {v.win_rate_range ? ` · expected win ${v.win_rate_range[0]}–${v.win_rate_range[1]}%` : ""}
                          {v.avg_r_range ? `, ${v.avg_r_range[0]}R to ${v.avg_r_range[1]}R` : ""}
                          {" · "}<span className={VERDICT[v.verdict].cls}>{VERDICT[v.verdict].label}</span>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
                <p className="text-xs font-medium">By setup (all)</p>
                <StatsRows rows={Object.entries(s.rolling.by_setup_all).map(
                  ([k, v]) => [setupLabel(k), v] as [string, Stats],
                )} />
              </CardContent>
            </Card>
          )}

          {s.your_execution && s.your_execution.taken_with_fill > 0 && (
            <Card>
              <CardHeader className="pb-2"><CardTitle className="text-sm">Your execution vs the rules</CardTitle></CardHeader>
              <CardContent className="space-y-1 text-xs">
                <p>
                  {s.your_execution.taken_with_fill} trades with your fill · entry vs plan{" "}
                  {s.your_execution.avg_entry_diff_r ?? "—"}R on average (+ = you paid more than planned).
                </p>
                {s.your_execution.taken_with_exit > 0 ? (
                  <p>
                    {s.your_execution.taken_with_exit} trades with your exit: your average {s.your_execution.your_avg_r}R vs the
                    rules&apos; {s.your_execution.rules_avg_r_same_trades}R on the same trades (total difference{" "}
                    <span className={(s.your_execution.total_deviation_r ?? 0) < 0 ? "text-red-600" : "text-emerald-600"}>
                      {s.your_execution.total_deviation_r}R
                    </span>
                    ). Your exit was better {s.your_execution.exit_better}×, worse {s.your_execution.exit_worse}×, about the same{" "}
                    {s.your_execution.same_as_rules}×.
                  </p>
                ) : (
                  <p className="text-muted-foreground">Add your exit price on the Trade Journal to compare exits.</p>
                )}
                {s.your_execution.skip_notes.length > 0 && (
                  <p className="text-muted-foreground">
                    Why you skipped: {s.your_execution.skip_notes.map((n) => `${n.symbol}: ${n.note}`).join(" · ")}
                  </p>
                )}
              </CardContent>
            </Card>
          )}

          {s.near_miss_by_reason && Object.keys(s.near_miss_by_reason).length > 0 && (
            <Card>
              <CardHeader className="pb-2">
                <CardTitle className="text-sm">Near misses by the check they failed</CardTitle>
              </CardHeader>
              <CardContent className="space-y-2">
                <StatsRows rows={Object.entries(s.near_miss_by_reason).map(([k, v]) => [k, v] as [string, Stats])} />
                <p className="text-xs text-muted-foreground">
                  If a check&apos;s near misses do as well as the shortlisted book over enough trades and days, that
                  check is costing you trades.
                </p>
              </CardContent>
            </Card>
          )}

          {(s.your_trades_vs_system?.trades ?? []).length > 0 && (
            <Card>
              <CardHeader className="pb-2">
                <CardTitle className="text-sm">Your trades vs the system</CardTitle>
              </CardHeader>
              <CardContent className="space-y-2 text-xs">
                <p className="text-muted-foreground">
                  {Object.entries(s.your_trades_vs_system?.summary ?? {})
                    .map(([k, v]) => `${VIEW_LABEL[k] ?? k}: ${v.n} (${v.total_r}R)`)
                    .join(" · ")}
                </p>
                <ul className="space-y-1">
                  {(s.your_trades_vs_system?.trades ?? []).map((t) => (
                    <li key={`${t.symbol}-${t.entry_time}`}>
                      <span className="font-medium">{t.contract ?? t.symbol}</span> {t.direction} ·{" "}
                      {t.entry_time.replace("T", " ").slice(0, 16)} · {t.result_r ?? "—"}R ·{" "}
                      <span className={t.verdict === "signalled" ? "text-emerald-600" : "text-amber-600"}>
                        {VIEW_LABEL[t.verdict]}
                        {t.verdict === "signalled" ? ` (${t.setup ? setupLabel(t.setup) : ""}, ${t.decision})` : ""}
                      </span>
                      {t.verdict === "rejected" && (t.reasons ?? []).length > 0 && (
                        <span className="text-muted-foreground"> — {(t.reasons ?? []).join("; ")}</span>
                      )}
                      {t.verdict === "not_scanned" && t.reason && (
                        <span className="text-muted-foreground"> — {t.reason}</span>
                      )}
                    </li>
                  ))}
                </ul>
              </CardContent>
            </Card>
          )}

          {s.ideas && !s.ideas.error && (s.ideas.all?.n ?? 0) > 0 && (
            <Card>
              <CardHeader className="pb-2"><CardTitle className="text-sm">Ideas from other sources</CardTitle></CardHeader>
              <CardContent className="space-y-2 text-xs">
                {(s.ideas.closed_this_week ?? []).length > 0 && (
                  <p>
                    Closed this week:{" "}
                    {(s.ideas.closed_this_week ?? [])
                      .map((i) => `${i.symbol} ${i.direction} (${i.source}, ${i.exit_reason}) ${i.result_r ?? "—"}R`)
                      .join(" · ")}
                  </p>
                )}
                <OutcomeSummaryTable rows={Object.entries(s.ideas.record_by_source ?? {})} showMoves={false} />
              </CardContent>
            </Card>
          )}

          <Card>
            <CardHeader className="pb-2"><CardTitle className="text-sm">Why trades won or lost</CardTitle></CardHeader>
            <CardContent>
              <table className="w-full text-xs">
                <thead className="text-muted-foreground">
                  <tr>
                    <th className="px-2 py-1 text-left font-medium">Cause</th>
                    <th className="px-2 py-1 text-left font-medium">Rule</th>
                    <th className="px-2 py-1 text-right font-medium">Shortlisted</th>
                    <th className="px-2 py-1 text-right font-medium">All</th>
                  </tr>
                </thead>
                <tbody>
                  {Object.entries(s.tag_labels).map(([tag, label]) => (
                    <tr key={tag} className="border-t">
                      <td className="px-2 py-1 font-medium">{tag.replaceAll("_", " ")}</td>
                      <td className="px-2 py-1 text-muted-foreground">{label}</td>
                      <td className="px-2 py-1 text-right">{s.paper_tags[tag] ?? 0}</td>
                      <td className="px-2 py-1 text-right">{s.tags[tag] ?? 0}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="pb-2"><CardTitle className="text-sm">Breakdown</CardTitle></CardHeader>
            <CardContent className="space-y-3">
              <p className="text-xs font-medium">
                By setup ({s.by_setup_basis === "all" ? "all closed: nothing shortlisted closed this week" : "shortlisted"})
              </p>
              <StatsRows rows={Object.entries(s.by_setup)} />
              <p className="text-xs font-medium">By regime (all)</p>
              <StatsRows rows={Object.entries(s.by_regime)} />
              <p className="text-xs font-medium">By segment (all)</p>
              <StatsRows rows={Object.entries(s.by_segment)} />
              <p className="text-xs font-medium">By exit (all)</p>
              <StatsRows rows={Object.entries(s.by_exit)} />
            </CardContent>
          </Card>

          {(s.rolling?.mcx_by_commodity_setup || s.mcx_by_commodity_setup) && (
            <Card>
              <CardHeader className="pb-2">
                <CardTitle className="text-sm">MCX by commodity and setup</CardTitle>
              </CardHeader>
              <CardContent className="space-y-3">
                {s.rolling?.mcx_by_commodity_setup && (
                  <>
                    <p className="text-xs font-medium">Last {s.rolling.weeks} weeks, shortlisted / approved</p>
                    <StatsRows rows={Object.entries(s.rolling.mcx_by_commodity_setup.paper)} />
                    <p className="text-xs font-medium">Last {s.rolling.weeks} weeks, every tracked MCX record</p>
                    <StatsRows rows={Object.entries(s.rolling.mcx_by_commodity_setup.all)} />
                  </>
                )}
                {s.mcx_by_commodity_setup && (
                  <>
                    <p className="text-xs font-medium">This week, every tracked MCX record</p>
                    <StatsRows rows={Object.entries(s.mcx_by_commodity_setup.all)} />
                  </>
                )}
              </CardContent>
            </Card>
          )}

          <Card>
            <CardHeader className="pb-2"><CardTitle className="text-sm">Rules followed?</CardTitle></CardHeader>
            <CardContent className="space-y-1 text-xs">
              <p>
                {s.adherence.approved_week !== undefined
                  ? `${s.adherence.approved_week} AI-approved this week · at most ${s.adherence.max_open_at_once} approved positions open at once (shadow strategies not counted).`
                  : `${s.adherence.shortlisted_week} shortlisted this week · at most ${s.adherence.max_open_at_once} paper positions open at once.`}
              </p>
              {s.adherence.issues.length === 0 ? (
                <p className="text-emerald-600">No limit was broken.</p>
              ) : (
                <ul className="list-disc pl-5 text-red-600">
                  {s.adherence.issues.map((i) => <li key={i}>{i}</li>)}
                </ul>
              )}
              {s.open_at_week_end.length > 0 && (
                <p className="text-muted-foreground">
                  Still open: {s.open_at_week_end.map((o) => `${o.symbol} ${setupName(o.setup, o.direction)} ${o.direction}`).join(", ")}
                </p>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="pb-2">
              <CardTitle className="text-sm">
                AI review <Badge variant="outline" className="ml-1">{pm.ai_status ?? "—"}</Badge>
                {pm.ai_model && <span className="ml-2 font-normal text-muted-foreground">{pm.ai_model}</span>}
              </CardTitle>
            </CardHeader>
            <CardContent className="prose prose-sm max-w-none dark:prose-invert">
              {pm.ai_review ? <ReactMarkdown>{pm.ai_review}</ReactMarkdown> : (
                <p className="text-sm text-muted-foreground">No AI review for this week.</p>
              )}
              <p className="text-xs text-muted-foreground">
                Proposals are experiments to backtest, not changes. Nothing is applied without a backtest and your approval.
              </p>
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="pb-2"><CardTitle className="text-sm">Trades</CardTitle></CardHeader>
            <CardContent className="overflow-x-auto">
              <table className="w-full text-xs">
                <thead className="bg-muted/50 text-left">
                  <tr>
                    {["Exit", "Symbol", "Setup", "Book", "Regime", "Exit reason", "R", "MFE", "Causes", "You", "Your R"].map((h) => (
                      <th key={h} className="px-2 py-1.5 font-medium">{h}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {pm.trades.map((t) => (
                    <tr key={t.id} className="border-t">
                      <td className="px-2 py-1">{t.exit_ts?.slice(0, 16).replace("T", " ")}</td>
                      <td className="px-2 py-1 font-medium">{t.symbol}</td>
                      <td className="px-2 py-1">{setupName(t.setup, t.direction)} {t.direction === "short" ? "↓" : "↑"}</td>
                      <td className="px-2 py-1">{t.book}</td>
                      <td className="px-2 py-1">{t.regime ?? "—"}</td>
                      <td className="px-2 py-1">{t.exit_reason}</td>
                      <td className={`px-2 py-1 ${(t.pnl_r ?? 0) < 0 ? "text-red-600" : "text-emerald-600"}`}>{t.pnl_r}</td>
                      <td className="px-2 py-1">{t.mfe_r}</td>
                      <td className="px-2 py-1">{t.tags.map((g) => g.replaceAll("_", " ")).join(", ")}</td>
                      <td className="px-2 py-1">{t.user_action ?? "—"}</td>
                      <td className="px-2 py-1">
                        {t.user_r !== undefined ? `${t.user_r} (${(t.deviation_r ?? 0) >= 0 ? "+" : ""}${t.deviation_r})` : "—"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </CardContent>
          </Card>
        </>
      )}
    </div>
  );
}
