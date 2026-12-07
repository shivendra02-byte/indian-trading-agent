"use client";

import { useCallback, useEffect, useState } from "react";
import { Loader2, Play, RefreshCw } from "lucide-react";
import { toast } from "sonner";
import { getNr7, runNr7Shortlist, runNr7Trigger } from "@/lib/api";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { errorMessage } from "@/lib/utils";

// Shapes from GET /api/scans/nr7 (backend/routers/marketdata.py, backend/signals/nr7.py)
type Watch = {
  id: number;
  symbol: string;
  signal_date: string;
  watch_until: string;
  high: number;
  low: number;
  atr: number;
  range_atr: number;
  inside_bar: boolean;
  vol_ratio: number | null;
  trend: string;
  score: number;
  rank: number;
  status: string;
  direction: string | null;
  trigger_ts: string | null;
  reason: string | null;
  journal_decision: string | null;
};
type Run = {
  started_at: string;
  status: string;
  signal_date: string;
  detail: { results?: Record<string, string>; reason?: string; shortlisted?: string[]; signal_bar?: string };
} | null;
type Nr7Response = {
  watchlist: Watch[];
  active: Watch[];
  shortlist_run: Run;
  trigger_run: Run;
  settings: {
    enabled: boolean;
    lookback: number;
    shortlist_size: number;
    min_score: number;
    watch_sessions: number;
    min_rr: number;
    max_extension_atr: number;
    stop_buffer_atr: number;
    max_hold_trading_days: number;
  };
};

const STATUS: Record<string, string> = {
  watching: "bg-blue-100 text-blue-800 dark:bg-blue-950 dark:text-blue-200",
  triggered: "bg-green-100 text-green-800 dark:bg-green-950 dark:text-green-200",
  rejected: "bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-200",
  expired: "bg-muted text-muted-foreground",
};

function WatchTable({ rows }: { rows: Watch[] }) {
  if (!rows.length) return <p className="text-muted-foreground">Nothing here.</p>;
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-xs">
        <thead className="text-left text-muted-foreground">
          <tr>
            <th className="px-2 py-1">NR7 day</th>
            <th className="px-2 py-1">Stock</th>
            <th className="px-2 py-1">Long above</th>
            <th className="px-2 py-1">Short below</th>
            <th className="px-2 py-1">Range / ATR</th>
            <th className="px-2 py-1">Trend</th>
            <th className="px-2 py-1">Score</th>
            <th className="px-2 py-1">Watched until</th>
            <th className="px-2 py-1">Status</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((w) => (
            <tr key={w.id} className="border-t">
              <td className="px-2 py-1">{w.signal_date}</td>
              <td className="px-2 py-1 font-medium">
                {w.symbol}
                {w.inside_bar && <span className="ml-1 text-muted-foreground">(inside bar)</span>}
              </td>
              <td className="px-2 py-1">{w.high}</td>
              <td className="px-2 py-1">{w.low}</td>
              <td className="px-2 py-1">{w.range_atr.toFixed(2)}</td>
              <td className="px-2 py-1">{w.trend}</td>
              <td className="px-2 py-1">{w.score.toFixed(0)}</td>
              <td className="px-2 py-1">{w.watch_until}</td>
              <td className="px-2 py-1">
                <span className={`rounded px-1.5 py-0.5 ${STATUS[w.status] ?? ""}`}>{w.status}</span>
                {w.direction && <span className="ml-1">{w.direction}</span>}
                {w.trigger_ts && <span className="ml-1 text-muted-foreground">{w.trigger_ts.slice(5, 16).replace("T", " ")}</span>}
                {(w.reason || w.journal_decision) && (
                  <span className="block text-muted-foreground">{w.reason ?? w.journal_decision}</span>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export default function Nr7Page() {
  const [data, setData] = useState<Nr7Response | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<"" | "shortlist" | "trigger">("");

  const fetchData = useCallback(() => {
    getNr7()
      .then((d) => setData(d as Nr7Response))
      .catch((e) => toast.error(errorMessage(e, "Could not load NR7")))
      .finally(() => setLoading(false));
  }, []);
  const load = () => {
    setLoading(true);
    fetchData();
  };
  useEffect(() => {
    fetchData();
  }, [fetchData]);

  const run = async (kind: "shortlist" | "trigger") => {
    setBusy(kind);
    try {
      const r = (await (kind === "shortlist" ? runNr7Shortlist() : runNr7Trigger())) as {
        status: string;
        reason?: string;
      };
      if (r.status === "skipped" || r.status === "blocked") toast.info(r.reason ?? r.status);
      else toast.success(kind === "shortlist" ? "Watchlist built" : "1H check done");
      fetchData();
    } catch (e) {
      toast.error(errorMessage(e, "Run failed"));
    } finally {
      setBusy("");
    }
  };

  const s = data?.settings;
  const recent = (data?.watchlist ?? []).filter((w) => !(data?.active ?? []).some((a) => a.id === w.id));
  const results = data?.trigger_run?.detail?.results ?? {};

  return (
    <div className="space-y-4">
      <div className="flex items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold">NR7 breakouts (retired 4 Dec 2026)</h1>
          <p className="text-sm text-muted-foreground">
            After the close: F&amp;O stocks whose day had the narrowest range of the last {s?.lookback ?? 7} days, ranked;
            the best {s?.shortlist_size ?? 10} are watched for {s?.watch_sessions ?? 2} sessions. Each 1H bar: a close above
            the NR7 high = long, below the low = short (stock future, stop beyond the other side, target {s?.min_rr ?? 2}R,
            breakeven then trail, out within {s?.max_hold_trading_days ?? 5} sessions). <strong>Shadow</strong> until its
            backtest (Rule Backtest → NR7, or &quot;Backtest every setup&quot;) shows an edge: tracked in the journal, no AI review,
            no Telegram.
          </p>
        </div>
        <div className="flex shrink-0 gap-2">
          <Button size="sm" variant="outline" onClick={load} disabled={loading}>
            <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} />
          </Button>
          <Button size="sm" variant="outline" disabled={!!busy} onClick={() => run("shortlist")}>
            {busy === "shortlist" ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : <Play className="mr-1 h-4 w-4" />}
            Build watchlist
          </Button>
          <Button size="sm" disabled={!!busy} onClick={() => run("trigger")}>
            {busy === "trigger" ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : <Play className="mr-1 h-4 w-4" />}
            Check 1H now
          </Button>
        </div>
      </div>
      {s && !s.enabled && <Badge variant="secondary">Switched off in the config (nr7_enabled)</Badge>}

      <Card>
        <CardHeader>
          <CardTitle className="text-base">Watched today</CardTitle>
          <CardDescription>
            {data?.trigger_run
              ? `Last 1H check ${data.trigger_run.started_at.slice(0, 16).replace("T", " ")}` +
                (data.trigger_run.detail?.reason ? ` — ${data.trigger_run.detail.reason}` : "")
              : "No 1H check yet today."}
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-3 text-sm">
          <WatchTable rows={data?.active ?? []} />
          {Object.keys(results).length > 0 && (
            <div>
              <p className="mb-1 font-medium">Last 1H check</p>
              <ul className="space-y-0.5 text-xs">
                {Object.entries(results).map(([sym, why]) => (
                  <li key={sym}>
                    <span className="font-medium">{sym}</span>: {why}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle className="text-base">Recent watchlists</CardTitle>
          <CardDescription>
            {data?.shortlist_run
              ? `Last evening shortlist ${data.shortlist_run.started_at.slice(0, 16).replace("T", " ")} (NR7 day ${data.shortlist_run.signal_date})`
              : "No shortlist yet. It runs after the close with the cash swing scan."}
          </CardDescription>
        </CardHeader>
        <CardContent className="text-sm">
          <WatchTable rows={recent} />
        </CardContent>
      </Card>
    </div>
  );
}
