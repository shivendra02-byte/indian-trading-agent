"use client";

import { useCallback, useEffect, useState } from "react";
import { Loader2, Play, RefreshCw } from "lucide-react";
import { toast } from "sonner";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { errorMessage } from "@/lib/utils";
import { WolfeChart, type WolfePattern } from "@/components/scans/WolfeChart";

type Factors = Record<string, number | null>;
type Pattern = {
  pivot: number;
  cup_weeks: number;
  cup_depth_pct: number;
  handle_days: number;
  handle_depth_pct: number;
};
type ReversalPattern = {
  kind: "reversal";
  extreme: number;
  extreme_ts: string;
  z: number;
  divergence: { first_price: number; first_rsi: number; rsi: number } | null;
  sfp: { swing_price: number } | null;
  effort: number | null;
  trigger_level: number;
  mean_level: number | null;
  daily_stage: string | null;
};
type VcpPattern = {
  kind: "vcp";
  pivot: number;
  contractions: { high: number; low: number; depth_pct: number }[];
  base_days: number;
  dryup_ratio: number | null;
  breakout_volume: number;
  daily_stage: string | null;
};
type AnyPattern = Pattern | WolfePattern | ReversalPattern | VcpPattern;
type Candidate = {
  id: number;
  symbol: string;
  setup: string | null;
  direction: string | null;
  valid: number;
  reject_reason: string | null;
  score: number | null;
  factors: Factors | null;
  entry: number | null;
  stop: number | null;
  target: number | null;
  rr: number | null;
  regime: string | null;
  shortlisted: number;
  extra: {
    stop_atr?: number;
    vol_ratio?: number;
    rs_vs_nifty_pct?: number | null;
    turnover_cr?: number;
    tradingsymbol?: string;
    lots?: number;
    oi_change_pct?: number | null;
    pattern?: AnyPattern | null;
    token?: number | null;
    or_high?: number | null;
    or_low?: number | null;
    stop_type?: string | null;
    penalties?: Record<string, number> | null;
  };
};
type ScanRun = {
  status: string;
  signal_date?: string;
  started_at?: string;
  detail: {
    reason?: string;
    regime?: { regime: string; reason?: string };
    entry_window?: string;
    signal_bar?: string;
    instruments?: number;
    time_stop?: string;
    stocks?: number;
    valid_setups?: number;
    above_60?: number;
    preview?: boolean;
    note?: string;
    funnel?: { step: string; dropped: number; left: number }[];
  };
  candidates: Candidate[];
};

const SETUP_LABEL: Record<string, string> = {
  pullback: "Trend pullback",
  breakout: "Volume breakout",
  range_reversal: "Range reversal",
  mean_reversion: "Mean reversion (band)",
  cup_handle: "Cup and handle",
  orb: "Opening range breakout",
  mcx_trend: "Trend pullback (4H → 2H → 1H)",
  trend_pullback: "Trend pullback (4H → 2H → 1H, shadow)",
  reversal: "Trend reversal (shadow)",
  vcp: "VCP breakout (shadow)",
};
const FACTOR_LABEL: [string, string, number][] = [
  ["htf_trend", "Higher-timeframe trend", 25],
  ["setup_quality", "Setup quality", 25],
  ["volume_oi", "Volume", 15],
  ["rr_stop", "Reward:risk & stop", 15],
  ["regime_fit", "Regime fit", 10],
  ["relative_strength", "Strength vs NIFTY", 10],
  // cup and handle
  ["breakout_volume", "Breakout volume", 25],
  ["handle_tightness", "Handle tightness", 20],
  ["cup_depth", "Cup depth", 15],
  ["handle_dry_up", "Handle volume dry-up", 10],
  ["near_pivot", "Close near pivot", 10],
  // opening range breakout
  ["volume", "Breakout volume", 30],
  ["nifty_alignment", "NIFTY same direction", 25],
  ["range_quality", "Range quality", 15],
  ["close_strength", "Close strength", 15],
  // Wolfe Wave
  ["symmetry", "Wave symmetry", 25],
  ["reward_risk", "Reward:risk", 25],
  ["sweet_zone", "Point 5 in sweet zone", 15],
  ["convergence", "Lines converge", 15],
  ["rsi_divergence", "RSI divergence at 5", 20],
  // trend reversal
  ["stretch", "Stretch (z-score)", 20],
  ["exhaustion", "Divergence / swing failure", 25],
  ["effort", "Volume at the extreme", 15],
  ["daily_stage", "Daily stage", 20],
  ["adx", "ADX turning", 10],
  ["trigger_bar", "Trigger bar", 10],
  // VCP
  ["contractions", "Contractions", 20],
  ["tightness", "Last contraction tight", 20],
  ["dryup", "Volume dry-up", 20],
  ["near_high", "Near the 52-week high", 20],
];

function isWolfe(p: AnyPattern | null | undefined): p is WolfePattern {
  return !!p && "points" in p;
}

function isReversal(p: AnyPattern | null | undefined): p is ReversalPattern {
  return !!p && "kind" in p && p.kind === "reversal";
}

function isVcp(p: AnyPattern | null | undefined): p is VcpPattern {
  return !!p && "kind" in p && p.kind === "vcp";
}

function patternText(p: AnyPattern): string {
  if (isWolfe(p)) {
    return `Points ${p.points.map((q) => q.price).join(" → ")} · span ${p.span_bars} bars · symmetry ${p.time_ratio} · point 5 ${p.overshoot_atr} ATR below 1–3 line${p.rsi_divergence ? " · RSI divergence" : ""} · `;
  }
  if (isReversal(p)) {
    const evidence = [p.divergence ? `RSI divergence (${p.divergence.first_rsi} → ${p.divergence.rsi})` : "",
      p.sfp ? `swing failure of ${p.sfp.swing_price}` : ""].filter(Boolean).join(" + ");
    return `Extreme ${p.extreme} · z ${p.z} · ${evidence} · trigger ${p.trigger_level}${p.mean_level !== null ? ` · mean ${p.mean_level}` : ""}${p.daily_stage ? ` · ${p.daily_stage}` : ""} · `;
  }
  if (isVcp(p)) {
    return `Pivot ${p.pivot} · ${p.contractions.map((x) => `${x.depth_pct}%`).join(" → ")} over ${p.base_days} d${p.dryup_ratio !== null ? ` · dry-up ${p.dryup_ratio}×` : ""} · `;
  }
  return `Pivot ${p.pivot} · cup ${p.cup_weeks} wk, ${p.cup_depth_pct}% deep · handle ${p.handle_days} d, ${p.handle_depth_pct}% deep · `;
}

function pct(a: number, b: number) {
  return `${(((a - b) / b) * 100).toFixed(1)}%`;
}

const NUM = /\d[\d.,]*/g;

function toNumber(t: string): number {
  return Number(t.replace(/,/g, "").replace(/\.$/, ""));
}

function fmt(n: number): string {
  return Number.isInteger(n) ? String(n) : n.toFixed(Math.abs(n) >= 100 ? 0 : 1);
}

/** Group rejection reasons that differ only in their numbers. A number that is the same in every
 * reason of a group (a threshold like "< ₹50 cr" or "20-bar") is kept; one that varies is shown as
 * its range ("₹3–48 cr"). */
export function groupReasons(all: string[]): Record<string, number> {
  const groups = new Map<string, { n: number; values: number[][]; parts: string[] }>();
  for (const r of all) {
    const key = r.replace(NUM, "#");
    const nums = (r.match(NUM) ?? []).map(toNumber);
    const g = groups.get(key) ?? { n: 0, values: nums.map(() => [] as number[]), parts: key.split("#") };
    g.n += 1;
    nums.forEach((v, i) => g.values[i]?.push(v));
    groups.set(key, g);
  }
  const out: Record<string, number> = {};
  for (const g of groups.values()) {
    const shown = g.values.map((vals) => {
      const lo = Math.min(...vals);
      const hi = Math.max(...vals);
      return lo === hi ? fmt(lo) : `${fmt(lo)}–${fmt(hi)}`;
    });
    const text = g.parts.map((p, i) => p + (i < shown.length ? shown[i] : "")).join("");
    out[text] = (out[text] ?? 0) + g.n;
  }
  return out;
}

function SetupCard({ c, label = "Shortlisted for AI" }: { c: Candidate; label?: string }) {
  return (
    <Card className={c.shortlisted ? "border-green-600" : undefined}>
      <CardHeader className="pb-2">
        <CardTitle className="flex flex-wrap items-center gap-2 text-base">
          {c.symbol}
          <Badge variant="outline">
            {c.setup === "breakout" && c.direction === "short" ? "Volume breakdown" : (SETUP_LABEL[c.setup ?? ""] ?? c.setup)}
          </Badge>
          {c.shortlisted ? <Badge className="bg-green-600 text-white">{label}</Badge> : null}
          <span className="ml-auto text-lg font-bold">{c.score?.toFixed(0)}</span>
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        {c.entry !== null && c.stop !== null && c.target !== null && (
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
            <div><p className="text-xs text-muted-foreground">Entry (limit)</p><p className="font-medium">{c.entry}</p></div>
            <div><p className="text-xs text-muted-foreground">Stop</p><p className="font-medium text-red-600">{c.stop} <span className="text-xs">({pct(c.stop, c.entry)})</span></p></div>
            <div><p className="text-xs text-muted-foreground">Target</p><p className="font-medium text-green-600">{c.target} <span className="text-xs">({pct(c.target, c.entry)})</span></p></div>
            <div><p className="text-xs text-muted-foreground">Reward:risk</p><p className="font-medium">{c.rr}R</p></div>
          </div>
        )}
        {c.factors && (
          <div className="grid grid-cols-1 gap-1.5 text-xs sm:grid-cols-3">
            {FACTOR_LABEL.map(([key, label, max]) =>
              c.factors && c.factors[key] !== null && c.factors[key] !== undefined ? (
                <div key={key} className="flex items-center justify-between gap-2 rounded bg-muted/50 px-2 py-1">
                  <span className="text-muted-foreground">{label}</span>
                  <span className="font-medium tabular-nums">{c.factors[key]}/{c.setup === "orb" && key === "relative_strength" ? 15 : max}</span>
                </div>
              ) : null,
            )}
          </div>
        )}
        <p className="text-xs text-muted-foreground">
          {c.extra.tradingsymbol ? `${c.extra.tradingsymbol} · ${c.extra.lots} lot(s) · ` : ""}
          {c.direction === "short" ? "Short · " : ""}
          {c.extra.or_high !== undefined && c.extra.or_high !== null
            ? `Opening range ${c.extra.or_low}–${c.extra.or_high} · stop at ${c.extra.stop_type === "midpoint" ? "range midpoint" : "other side"} · `
            : ""}
          {c.extra.pattern
            ? patternText(c.extra.pattern)
            : c.extra.stop_atr !== undefined && c.extra.stop_atr !== null ? `Stop ${c.extra.stop_atr} ATR · ` : ""}
          {c.extra.vol_ratio !== undefined && c.extra.vol_ratio !== null ? `volume ${c.extra.vol_ratio}×` : ""}
          {c.extra.penalties ? ` · penalties −${Object.values(c.extra.penalties).reduce((a, b) => a + b, 0)}` : ""}
          {c.extra.oi_change_pct !== undefined && c.extra.oi_change_pct !== null ? ` · OI ${c.extra.oi_change_pct}%` : ""}
          {c.extra.rs_vs_nifty_pct !== undefined && c.extra.rs_vs_nifty_pct !== null ? ` · vs NIFTY ${c.extra.rs_vs_nifty_pct}%` : ""}
          {c.extra.turnover_cr ? ` · turnover ₹${c.extra.turnover_cr} cr` : ""}
        </p>
        {isWolfe(c.extra.pattern) && c.extra.token ? (
          <WolfeChart token={c.extra.token} pattern={c.extra.pattern} entry={c.entry} stop={c.stop} target={c.target} />
        ) : null}
      </CardContent>
    </Card>
  );
}

type Props = {
  title: string;
  subtitle: string;
  load: () => Promise<unknown>;
  run: () => Promise<unknown>;
  emptyText: string;
  // the badge for a shortlisted row; a rules-only book (low-vol momentum) is never sent to the AI
  shortlistLabel?: string;
};

export function ScanView({ title, subtitle, load: loadScan, run: runScan, emptyText, shortlistLabel }: Props) {
  const [run, setRun] = useState<ScanRun | null>(null);
  const [loading, setLoading] = useState(true);
  const [running, setRunning] = useState(false);
  // a ranking preview (low-vol momentum off its month-end) is never journaled, reviewed or alerted
  const pickLabel = run?.detail?.preview ? "Preview pick (no trade)" : shortlistLabel;

  const fetchData = useCallback(() => {
    loadScan()
      .then((data) => {
        // Before a book's first scan the API answers {status: "none", candidates: []}, with no detail.
        const r = data as Partial<ScanRun> & { status: string };
        setRun({ ...r, detail: r.detail ?? {}, candidates: r.candidates ?? [] } as ScanRun);
      })
      .catch((e) => toast.error(errorMessage(e, "Could not load the scan")))
      .finally(() => setLoading(false));
  }, [loadScan]);

  useEffect(() => {
    fetchData();
  }, [fetchData]);

  const load = () => {
    setLoading(true);
    fetchData();
  };

  const runNow = async () => {
    setRunning(true);
    try {
      const result = (await runScan()) as { status: string; reason?: string };
      if (result.status === "ok") toast.success("Scan finished");
      else toast.warning(`Scan ${result.status}${result.reason ? `: ${result.reason}` : ""}`);
      fetchData();
    } catch (e) {
      toast.error(errorMessage(e, "Scan failed"));
    } finally {
      setRunning(false);
    }
  };

  const valid = run?.candidates.filter((c) => c.valid) ?? [];
  const rejected = run?.candidates.filter((c) => !c.valid) ?? [];
  const reasons = groupReasons(rejected.flatMap((c) => (c.reject_reason ?? "unknown").split("; ")));

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center gap-3">
        <div>
          <h1 className="text-2xl font-bold">{title}</h1>
          <p className="text-sm text-muted-foreground">{subtitle}</p>
        </div>
        <div className="ml-auto flex gap-2">
          <Button variant="outline" size="sm" onClick={load} disabled={loading}>
            <RefreshCw className="mr-1 h-4 w-4" /> Refresh
          </Button>
          <Button size="sm" onClick={runNow} disabled={running}>
            {running ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : <Play className="mr-1 h-4 w-4" />}
            Run scan now
          </Button>
        </div>
      </div>

      {loading ? (
        <Loader2 className="h-6 w-6 animate-spin" />
      ) : !run || run.status === "none" ? (
        <p className="text-sm text-muted-foreground">{emptyText}</p>
      ) : (
        <>
          <Card>
            <CardContent className="grid gap-2 pt-6 text-sm sm:grid-cols-4">
              <div><p className="text-xs text-muted-foreground">Signal</p><p className="font-medium">{run.detail.signal_bar ? `${run.detail.signal_bar.replace("T", " ")} bar` : run.signal_date}</p></div>
              <div><p className="text-xs text-muted-foreground">Status</p><p className="font-medium">{run.status}</p></div>
              <div><p className="text-xs text-muted-foreground">Market regime (NIFTY)</p><p className="font-medium">{run.detail.regime?.regime ?? "—"}</p></div>
              <div><p className="text-xs text-muted-foreground">Entry day · time stop</p><p className="font-medium">{run.detail.entry_window ?? "—"} · {run.detail.time_stop ?? "—"}</p></div>
              {run.detail.reason && <p className="text-amber-600 sm:col-span-4">{run.detail.reason}</p>}
              {run.detail.preview && run.detail.note && <p className="text-amber-600 sm:col-span-4">{run.detail.note}</p>}
              {(run.detail.stocks ?? run.detail.instruments) !== undefined && (
                <p className="text-muted-foreground sm:col-span-4">
                  {run.detail.stocks ?? run.detail.instruments} checked · {run.detail.valid_setups} valid setups · {run.detail.above_60} scored 60+
                </p>
              )}
            </CardContent>
          </Card>

          <div className="space-y-3">
            <h2 className="font-semibold">Valid setups ({valid.length})</h2>
            {valid.length === 0 ? (
              <p className="text-sm text-muted-foreground">None today. No trade is a valid outcome.</p>
            ) : (
              valid.map((c) => <SetupCard key={c.id} c={c} label={pickLabel} />)
            )}
          </div>

          {rejected.length > 0 && rejected.length <= 8 && (
            <Card>
              <CardHeader className="pb-2"><CardTitle className="text-base">Rejected, by instrument</CardTitle></CardHeader>
              <CardContent className="space-y-3 text-xs">
                {rejected.map((c) => {
                  const parts = (c.reject_reason ?? "unknown").split("; ");
                  const shorts = parts.filter((r) => r.startsWith("short "));
                  const longs = parts.filter((r) => r.startsWith("long "));
                  const other = parts.filter((r) => !r.startsWith("short ") && !r.startsWith("long "));
                  return (
                    <div key={c.id}>
                      <p className="font-medium">
                        {c.symbol}
                        {c.regime && <span className="ml-2 text-muted-foreground">{c.regime}</span>}
                      </p>
                      {[...shorts, ...longs, ...other].map((r) => (
                        <p key={r} className={r.startsWith("short ") ? "text-red-600 dark:text-red-400" : r.startsWith("long ") ? "text-green-700 dark:text-green-400" : "text-muted-foreground"}>
                          {r}
                        </p>
                      ))}
                    </div>
                  );
                })}
              </CardContent>
            </Card>
          )}
          {run.detail.funnel && run.detail.funnel.length > 1 && (
            <Card>
              <CardHeader className="pb-2">
                <CardTitle className="text-base">Funnel, in check order</CardTitle>
                <p className="text-xs text-muted-foreground">
                  {run.detail.funnel.some((f) => f.step === "setup pattern found")
                    ? `${run.detail.instruments != null ? "Instruments" : "Stocks"} still in after each check. Each counts at the furthest step any of its setups reached (live setups only).`
                    : "Stocks still in after each check. A stock stops at the first check it fails."}
                </p>
              </CardHeader>
              <CardContent className="space-y-1 text-xs">
                {run.detail.funnel.map((f) => (
                  <div key={f.step} className="flex justify-between gap-4">
                    <span className={f.step === "checked" ? "font-medium" : "text-muted-foreground"}>
                      {f.step === "checked" ? `${run.detail.instruments != null ? "Instruments" : "Stocks"} checked` : f.step}
                    </span>
                    <span>
                      {f.step !== "checked" && f.dropped > 0 && <span className="mr-2 text-red-600">−{f.dropped}</span>}
                      <span className="font-medium">{f.left}</span>
                    </span>
                  </div>
                ))}
              </CardContent>
            </Card>
          )}
          {rejected.length > 0 && (
            <Card>
              <CardHeader className="pb-2"><CardTitle className="text-base">Why the rest were rejected</CardTitle></CardHeader>
              <CardContent className="space-y-1 text-xs">
                {Object.entries(reasons)
                  .sort((a, b) => b[1] - a[1])
                  .slice(0, 12)
                  .map(([reason, n]) => (
                    <div key={reason} className="flex justify-between gap-4">
                      <span className="text-muted-foreground">{reason}</span>
                      <span>{n}</span>
                    </div>
                  ))}
              </CardContent>
            </Card>
          )}
          <p className="text-xs text-muted-foreground">
            The top shortlisted setup of each scan goes to the AI panel; approved ones are sent to Telegram and tracked as paper trades in the Trade Journal. Nothing here is an order.
          </p>
        </>
      )}
    </div>
  );
}
