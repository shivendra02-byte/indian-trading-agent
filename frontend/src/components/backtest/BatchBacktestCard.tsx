"use client";

import { useCallback, useEffect, useState } from "react";
import { CheckCircle2, Download, Loader2, PlayCircle, XCircle } from "lucide-react";
import { toast } from "sonner";
import { backtestBatchFileUrl, getBacktestBatches, startBacktestBatch } from "@/lib/api";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { errorMessage } from "@/lib/utils";

// Backtest every trading setup on the same dates, one after another, then one Excel file (4 Dec 2026).

type BatchStats = {
  trades: number;
  win_rate?: number;
  avg_r?: number;
  total_r?: number;
  profit_factor?: number | null;
  max_drawdown_r?: number;
  avg_r_before_costs?: number | null;
};

type Job = {
  key: string;
  label: string;
  status: "waiting" | "running" | "done" | "error";
  progress?: string;
  error?: string;
  headline?: BatchStats;
  period?: { train: BatchStats; test: BatchStats } | null;
  run_id?: number;
  costs_included?: boolean;
  books?: Record<string, BatchStats>;
};

type Batch = {
  id: number;
  created_at: string;
  start_date: string;
  end_date: string;
  split_date: string | null;
  status: "running" | "done" | "error" | "interrupted";
  progress: string | null;
  jobs: Job[] | null;
  file_ready: boolean;
};

type BatchesResponse = { batches: Batch[]; jobs: { key: string; label: string }[] };

function isoDaysAgo(days: number): string {
  const d = new Date();
  d.setDate(d.getDate() - days);
  return d.toISOString().slice(0, 10);
}

function fmt(v: number | null | undefined, digits = 2): string {
  return v === null || v === undefined ? "—" : v.toFixed(digits);
}

function rColor(v: number | null | undefined): string {
  if (v === null || v === undefined) return "";
  return v > 0 ? "text-green-600 dark:text-green-400" : v < 0 ? "text-red-600 dark:text-red-400" : "";
}

function JobIcon({ status }: { status: Job["status"] }) {
  if (status === "running") return <Loader2 className="h-4 w-4 animate-spin text-primary" />;
  if (status === "done") return <CheckCircle2 className="h-4 w-4 text-green-600" />;
  if (status === "error") return <XCircle className="h-4 w-4 text-red-600" />;
  return <span className="inline-block h-4 w-4 rounded-full border" />;
}

export function BatchBacktestCard() {
  const [start, setStart] = useState(isoDaysAgo(365));
  const [end, setEnd] = useState(isoDaysAgo(1));
  const [split, setSplit] = useState("");
  const [batches, setBatches] = useState<Batch[]>([]);
  const [busy, setBusy] = useState(false);

  const fetchData = useCallback(() => {
    getBacktestBatches()
      .then((res) => {
        const r = res as BatchesResponse;
        setBatches(r.batches);
      })
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    fetchData();
  }, [fetchData]);

  const latest = batches[0];
  const running = latest?.status === "running";
  useEffect(() => {
    if (!running) return;
    const t = setInterval(fetchData, 4000);
    return () => clearInterval(t);
  }, [running, fetchData]);

  const go = async () => {
    setBusy(true);
    try {
      await startBacktestBatch({ start_date: start, end_date: end, split_date: split || null });
      toast.success("Backtesting every setup — this takes a while; you can leave the page");
      fetchData();
    } catch (e) {
      toast.error(errorMessage(e, "Could not start the all-setups backtest"));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="text-base">Backtest every setup</CardTitle>
        <p className="text-sm text-muted-foreground">
          Runs the active trading setups on the same dates, one after another, with the live rules — the cash books, index
          futures, first-half-hour momentum, MCX, option spreads (live and shadow v2/v3) and the momentum book — then makes one Excel file with a summary, train vs test, by year/regime/exit and every trade. Avg R is
          after costs (each book&apos;s cost model). Left out: stock futures 1H, RSI fade and liquidity sweep on stock
          futures, which take too long (run them on their own below), and retired setups.
        </p>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="flex flex-wrap items-end gap-3 text-sm">
          <label className="flex flex-col gap-1">
            <span className="text-xs text-muted-foreground">From</span>
            <input type="date" className="rounded border bg-background px-2 py-1" value={start}
                   onChange={(e) => setStart(e.target.value)} />
          </label>
          <label className="flex flex-col gap-1">
            <span className="text-xs text-muted-foreground">To</span>
            <input type="date" className="rounded border bg-background px-2 py-1" value={end}
                   onChange={(e) => setEnd(e.target.value)} />
          </label>
          <label className="flex flex-col gap-1">
            <span className="text-xs text-muted-foreground">Train/test split (optional)</span>
            <input type="date" className="rounded border bg-background px-2 py-1" value={split}
                   onChange={(e) => setSplit(e.target.value)} />
          </label>
          <Button onClick={go} disabled={busy || running}>
            {running ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : <PlayCircle className="mr-1 h-4 w-4" />}
            {running ? "Running…" : "Backtest everything"}
          </Button>
          {latest && latest.status === "done" && latest.file_ready && (
            <a href={backtestBatchFileUrl(latest.id)}
               className="inline-flex items-center gap-1 rounded border px-3 py-1.5 text-primary hover:bg-muted">
              <Download className="h-4 w-4" /> Download results (Excel)
            </a>
          )}
        </div>

        {latest && (
          <div className="space-y-2">
            <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              <span>
                Batch #{latest.id} · {latest.start_date} → {latest.end_date}
                {latest.split_date ? ` · split ${latest.split_date}` : ""} · started {latest.created_at.slice(0, 16)}
              </span>
              <Badge variant={latest.status === "done" ? "secondary" : latest.status === "running" ? "default" : "destructive"}>
                {latest.status}
              </Badge>
              {latest.status === "running" && latest.progress && <span>{latest.progress}</span>}
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead className="text-xs text-muted-foreground">
                  <tr className="border-b text-left">
                    <th className="py-1 pr-2" />
                    <th className="py-1 pr-2">Setup</th>
                    <th className="py-1 pr-2 text-right">Trades</th>
                    <th className="py-1 pr-2 text-right">Win %</th>
                    <th className="py-1 pr-2 text-right">Avg R</th>
                    <th className="py-1 pr-2 text-right">Before costs</th>
                    <th className="py-1 pr-2 text-right">Total R</th>
                    <th className="py-1 pr-2 text-right">PF</th>
                    <th className="py-1 pr-2 text-right">Max DD R</th>
                    {latest.split_date && <th className="py-1 pr-2 text-right">Test avg R (n)</th>}
                  </tr>
                </thead>
                <tbody>
                  {(latest.jobs ?? []).map((j) => {
                    const h = j.headline;
                    const test = j.period?.test;
                    return [
                      <tr key={j.key} className="border-b last:border-0">
                        <td className="py-1 pr-2"><JobIcon status={j.status} /></td>
                        <td className="py-1 pr-2">
                          {j.label}
                          {j.status === "running" && j.progress && (
                            <span className="ml-2 text-xs text-muted-foreground">{j.progress}</span>
                          )}
                          {j.status === "error" && <div className="text-xs text-red-600">{j.error}</div>}
                        </td>
                        <td className="py-1 pr-2 text-right">{h ? h.trades : ""}</td>
                        <td className="py-1 pr-2 text-right">{h?.trades ? fmt(h.win_rate, 0) : ""}</td>
                        <td className={`py-1 pr-2 text-right ${rColor(h?.avg_r)}`}>{h?.trades ? fmt(h.avg_r, 3) : ""}</td>
                        <td className="py-1 pr-2 text-right text-muted-foreground">
                          {h?.trades ? (j.costs_included ? fmt(h.avg_r_before_costs, 3) : "no costs") : ""}
                        </td>
                        <td className={`py-1 pr-2 text-right ${rColor(h?.total_r)}`}>{h?.trades ? fmt(h.total_r, 1) : ""}</td>
                        <td className="py-1 pr-2 text-right">{h?.trades ? fmt(h.profit_factor) : ""}</td>
                        <td className="py-1 pr-2 text-right">{h?.trades ? fmt(h.max_drawdown_r, 1) : ""}</td>
                        {latest.split_date && (
                          <td className={`py-1 pr-2 text-right ${rColor(test?.avg_r)}`}>
                            {test?.trades ? `${fmt(test.avg_r, 3)} (${test.trades})` : ""}
                          </td>
                        )}
                      </tr>,
                      ...Object.entries(j.books ?? {}).map(([book, b]) => (
                        <tr key={`${j.key}-${book}`} className="border-b text-xs text-muted-foreground last:border-0">
                          <td />
                          <td className="py-1 pl-4 pr-2">{book}</td>
                          <td className="py-1 pr-2 text-right">{b.trades}</td>
                          <td className="py-1 pr-2 text-right">{b.trades ? fmt(b.win_rate, 0) : ""}</td>
                          <td className={`py-1 pr-2 text-right ${rColor(b.avg_r)}`}>{b.trades ? fmt(b.avg_r, 3) : ""}</td>
                          <td className="py-1 pr-2 text-right">{b.trades ? fmt(b.avg_r_before_costs, 3) : ""}</td>
                          <td className={`py-1 pr-2 text-right ${rColor(b.total_r)}`}>{b.trades ? fmt(b.total_r, 1) : ""}</td>
                          <td className="py-1 pr-2 text-right">{b.trades ? fmt(b.profit_factor) : ""}</td>
                          <td className="py-1 pr-2 text-right">{b.trades ? fmt(b.max_drawdown_r, 1) : ""}</td>
                          {latest.split_date && <td />}
                        </tr>
                      )),
                    ];
                  })}
                </tbody>
              </table>
            </div>
            <p className="text-xs text-muted-foreground">
              Numbers are the trades each live book would take (the shortlist, after one open trade per symbol). The Excel
              file also has every other signal, the breakdowns and each setup&apos;s limitations. While it runs, no other rule
              backtest can start.
            </p>
          </div>
        )}
      </CardContent>
    </Card>
  );
}
