"use client";

import { useCallback, useEffect, useState } from "react";
import { CheckCircle2, Download, FlaskConical, Loader2, Trash2, XCircle } from "lucide-react";
import { toast } from "sonner";
import { deleteBookBacktest, downloadOlderPrices, getBookBacktests, startBookBacktest } from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { errorMessage } from "@/lib/utils";
import { reason, StatRows, type BookStats, type BookStrategy } from "@/components/books/shared";

type Parts = { all: BookStats; before?: BookStats; after?: BookStats };
type Summary = {
  account: Parts;
  signals?: Parts;
  ordinary?: Parts;
  strong_up?: { signals: Parts; ordinary: Parts };
  by_year: Record<string, BookStats>;
  by_regime: Record<string, BookStats>;
  by_exit: Record<string, BookStats>;
  by_symbol?: Record<string, BookStats>;
  skips?: Record<string, number>;
  checks: { check: string; ok: boolean; detail: string }[];
  passed: boolean | null;
  coverage?: { stocks: number; source: string; ready_at_start: number; ready_at_split: number | null };
  hourly?: { days: number; checked: number; exits: number };
  limitations: string[];
};
type Run = {
  id: number;
  strategy: string;
  status: string;
  progress: string | null;
  start_date: string;
  end_date: string;
  split_date: string | null;
  summary: Summary | null;
};
export type Prices = { older: number; missing: number; from_list: boolean; download: { status?: string; done?: number; total?: number; message?: string | null } };

const parts = (name: string, p?: Parts): [string, BookStats | undefined][] => [
  [`${name}, whole period`, p?.all], [`${name}, before the split`, p?.before], [`${name}, after the split`, p?.after],
];

function Result({ run, label, onDelete }: { run: Run; label: string; onDelete: () => void }) {
  const s = run.summary;
  const groups: [string, Record<string, BookStats> | undefined][] = s
    ? [["By year", s.by_year], ["By index", s.by_symbol], ["By NIFTY regime", s.by_regime], ["How trades ended", s.by_exit]]
    : [];
  return (
    <Card>
      <CardHeader className="pb-2">
        <div className="flex items-start justify-between gap-2">
          <div>
            <CardTitle className="text-base">
              {label}{" "}
              {s && s.passed !== null && <Badge variant={s.passed ? "default" : "secondary"}>{s.passed ? "passed every check" : "did not pass"}</Badge>}
              {!s && <Badge variant="outline">{run.status}</Badge>}
            </CardTitle>
            <p className="text-xs text-muted-foreground">
              #{run.id} · {run.start_date} to {run.end_date}{run.split_date ? ` · split ${run.split_date}` : ""}
            </p>
          </div>
          {run.status !== "running" && (
            <Button size="sm" variant="ghost" aria-label={`Delete run ${run.id}`} onClick={onDelete}><Trash2 className="h-4 w-4" /></Button>
          )}
        </div>
      </CardHeader>
      <CardContent className="space-y-3">
        {run.progress && <p className={`text-sm ${run.status === "error" ? "text-red-600 dark:text-red-400" : "text-muted-foreground"}`}>{run.progress}</p>}
        {s && (
          <>
            <StatRows rows={parts("Paper account", s.account)} />
            {!!s.checks.length && (
              <ul className="space-y-1 text-sm">
                {s.checks.map((c) => (
                  <li key={c.check} className="flex items-start gap-2">
                    {c.ok ? <CheckCircle2 aria-label="passed" className="mt-0.5 h-4 w-4 shrink-0 text-emerald-600" />
                      : <XCircle aria-label="failed" className="mt-0.5 h-4 w-4 shrink-0 text-red-600" />}
                    <span>{c.check} <span className="text-muted-foreground">({c.detail})</span></span>
                  </li>
                ))}
              </ul>
            )}
            <details className="text-sm">
              <summary className="cursor-pointer font-medium">Details</summary>
              <div className="mt-3 space-y-4">
                {s.signals && (
                  <div>
                    <p className="font-medium">Does the pattern add anything?</p>
                    <p className="text-xs text-muted-foreground">Every signal, next to buying the same stocks on ordinary days with the same {s.strong_up ? "stop distances and exits" : "exits but a 2 ATR stop"}.</p>
                    <StatRows rows={[...parts("Every signal", s.signals), ...parts("Ordinary days", s.ordinary)]} />
                  </div>
                )}
                {s.strong_up && (
                  <div>
                    <p className="font-medium">Only while NIFTY trends strongly up</p>
                    <StatRows rows={[...parts("Every signal", s.strong_up.signals), ...parts("Ordinary days", s.strong_up.ordinary)]} />
                  </div>
                )}
                {groups.filter(([, g]) => g && Object.keys(g).length).map(([name, g]) => (
                  <div key={name}>
                    <p className="font-medium">{name}</p>
                    <StatRows rows={Object.entries(g ?? {}).map(([k, v]) => [name === "How trades ended" ? reason(k) : k.replaceAll("_", " "), v])} />
                  </div>
                ))}
                {s.skips && !!Object.keys(s.skips).length && (
                  <div>
                    <p className="font-medium">Days without a new trade</p>
                    <ul className="text-xs text-muted-foreground">
                      {Object.entries(s.skips).slice(0, 14).map(([k, n]) => <li key={k}>{k.replaceAll("_", " ")}: {n}</li>)}
                    </ul>
                  </div>
                )}
                {s.hourly && (
                  <p className="text-xs text-muted-foreground">
                    Checked every hour on {s.hourly.checked} of {s.hourly.days} trade days; {s.hourly.exits} trades ended at an hourly check. The other days had no hourly
                    prices and were checked at the close only.
                  </p>
                )}
                {s.coverage && (
                  <p className="text-xs text-muted-foreground">
                    {s.coverage.stocks} stocks; {s.coverage.ready_at_start} had enough history on the first day
                    {s.coverage.ready_at_split !== null ? `, ${s.coverage.ready_at_split} on the split date` : ""}.
                    {s.coverage.source !== "list" && " NSE's NIFTY 200 list was not available, so the 200 most traded stocks were used."}
                  </p>
                )}
                <ul className="list-disc space-y-1 pl-5 text-xs text-muted-foreground">{s.limitations.map((x) => <li key={x}>{x}</li>)}</ul>
              </div>
            </details>
          </>
        )}
      </CardContent>
    </Card>
  );
}

export function BacktestTab({ strategies, prices, reload }: { strategies: BookStrategy[]; prices: Prices; reload: () => void }) {
  const [runs, setRuns] = useState<Run[] | null>(null);
  const [off, setOff] = useState<string[]>([]);
  const [start, setStart] = useState("");
  const [split, setSplit] = useState("");
  const [older, setOlder] = useState(false);

  const load = useCallback(() => {
    getBookBacktests()
      .then((x) => setRuns((x as { runs: Run[] }).runs))
      .catch((e) => toast.error(errorMessage(e, "Could not load the backtests")));
  }, []);
  useEffect(() => {
    load();
  }, [load]);
  const running = !!runs?.some((x) => x.status === "running");
  const downloading = ["starting", "running"].includes(prices.download.status ?? "");
  useEffect(() => {
    if (!running && !downloading) return;
    const t = setInterval(() => { if (running) load(); if (downloading) reload(); }, 5000);
    return () => clearInterval(t);
  }, [running, downloading, load, reload]);

  const act = async (fn: () => Promise<unknown>, ok: string, bad: string, then: () => void) => {
    try {
      const res = (await fn()) as { status?: string };
      if (res.status === "busy") toast.error("Another download is running");
      else toast.success(ok);
      then();
    } catch (e) {
      toast.error(errorMessage(e, bad));
    }
  };
  const on = strategies.filter((s) => s.enabled);
  const chosen = on.map((s) => s.key).filter((k) => !off.includes(k));
  const label = (k: string) => strategies.find((s) => s.key === k)?.label ?? k;
  // the newest run of each strategy; older ones behind a button
  const newest = (runs ?? []).filter((x, i, all) => all.findIndex((y) => y.strategy === x.strategy) === i);
  const list = older ? runs ?? [] : newest;

  return (
    <div className="space-y-5">
      {(prices.older < 100 || prices.missing > 20) && (
        <Card>
          <CardContent className="space-y-2 pt-6 text-sm">
            <p>
              {prices.older < 100 ? (
                <><b>Do this first:</b> the stock strategies need daily prices from 2015. {prices.older ? `Only ${prices.older} stocks have them.` : "None are stored yet."}</>
              ) : (
                <>The NIFTY 500 versions in Auto-Tune need daily prices from 2015 for {prices.missing} more stocks. Everything else works without them.</>
              )}
            </p>
            <Button size="sm" variant="outline" disabled={downloading}
                    onClick={() => act(downloadOlderPrices, "Downloading older prices", "Could not start the download", reload)}>
              {downloading ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : <Download className="mr-1 h-4 w-4" />} Download older prices
            </Button>
            {downloading && <p className="text-xs text-muted-foreground" role="status">{prices.download.done ?? 0} of {prices.download.total ?? "?"} stocks</p>}
            {prices.download.status === "error" && <p className="text-xs text-red-600 dark:text-red-400">{prices.download.message}</p>}
          </CardContent>
        </Card>
      )}
      <Card>
        <CardHeader className="pb-2"><CardTitle className="text-base">New backtest</CardTitle></CardHeader>
        <CardContent className="space-y-4">
          <fieldset className="grid gap-2 text-sm sm:grid-cols-2" disabled={running}>
            <legend className="sr-only">Strategies</legend>
            {on.map((s) => (
              <label key={s.key} className="flex items-center gap-2">
                <input type="checkbox" checked={!off.includes(s.key)}
                       onChange={(e) => setOff(e.target.checked ? off.filter((k) => k !== s.key) : [...off, s.key])} />
                {s.label}
              </label>
            ))}
          </fieldset>
          <details className="text-sm">
            <summary className="cursor-pointer text-muted-foreground">Other dates</summary>
            <div className="mt-2 flex flex-wrap gap-3">
              <label className="flex flex-col gap-1 text-xs">From
                <input type="date" className="rounded border bg-background px-2 py-1 text-sm" value={start} onChange={(e) => setStart(e.target.value)} />
              </label>
              <label className="flex flex-col gap-1 text-xs">Split
                <input type="date" className="rounded border bg-background px-2 py-1 text-sm" value={split} onChange={(e) => setSplit(e.target.value)} />
              </label>
            </div>
            <p className="mt-1 text-xs text-muted-foreground">Leave empty for the set dates: stocks from 2016, split 2022; options from June 2024, split September 2025.</p>
          </details>
          <Button disabled={running || !chosen.length}
                  onClick={() => act(() => startBookBacktest({ strategies: chosen, ...(start ? { start_date: start } : {}), ...(split ? { split_date: split } : {}) }),
                                     "Backtests started. You can leave this page.", "Could not start the backtest", load)}>
            {running ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : <FlaskConical className="mr-1 h-4 w-4" />}
            {running ? "Running…" : "Run backtest"}
          </Button>
        </CardContent>
      </Card>
      {runs && !runs.length && <p className="text-sm text-muted-foreground">No backtests yet.</p>}
      {list.map((x) => (
        <Result key={x.id} run={x} label={label(x.strategy)} onDelete={() => act(() => deleteBookBacktest(x.id), "Deleted", "Could not delete it", load)} />
      ))}
      {runs && runs.length > newest.length && (
        <Button size="sm" variant="outline" onClick={() => setOlder(!older)}>{older ? "Show the newest only" : `Show ${runs.length - newest.length} older runs`}</Button>
      )}
    </div>
  );
}
