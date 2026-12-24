"use client";

import { useCallback, useEffect, useState } from "react";
import { Triangle } from "lucide-react";
import { toast } from "sonner";
import { getTriangles, runTriangles, markJournalAction } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { errorMessage } from "@/lib/utils";

// GET /api/scans/triangles (backend/signals/triangles.py today_view)
type Watch = {
  symbol: string;
  direction: "long" | "short";
  close: number;
  away_pct: number;
  stop: number;
  target: number;
  tradeable: boolean;
  pattern: { line: number; since: string; touches: number; lows: number };
};
type Trade = {
  id: number;
  symbol: string;
  contract: string | null;
  direction: "long" | "short";
  status: "pending" | "open";
  signal_date: string;
  entry: number;
  valid_until: string;
  fill_price: number | null;
  stop: number;
  target: number;
  rr: number;
  qty: number;
  unit: string;
  price: number | null;
  r: number | null;
  user_action: string | null;
  note: string | null;
};
type View = {
  trades_on: boolean;
  signal_date: string | null;
  stocks: number | null;
  watch: Watch[];
  forming: number;
  refused: { symbol: string; direction: string; reason: string }[];
  trades: Trade[];
  last_run: { status: string; reason: string | null; at: string } | null;
};

const SHOWN = 8;
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const day = (d: string) => `${Number(d.slice(8, 10))} ${MONTHS[Number(d.slice(5, 7)) - 1]}`;
const num = (x: number) => x.toLocaleString("en-IN", { maximumFractionDigits: 2 });
const green = "text-emerald-600 dark:text-emerald-400";
const red = "text-red-600 dark:text-red-400";

function TradeRow({ t, onTaken }: { t: Trade; onTaken: (id: number) => void }) {
  const long = t.direction === "long";
  return (
    <li className="space-y-1 border-t py-3 first:border-t-0">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm font-medium">
          <span className={long ? green : red}>{long ? "BUY" : "SHORT"}</span> {t.contract ?? t.symbol}
          <span className="font-normal text-muted-foreground"> · {t.qty ? `${t.qty} ${t.unit}` : "size 0"}</span>
        </p>
        {t.user_action === "taken" ? (
          <span className="text-xs text-muted-foreground">Taken</span>
        ) : (
          <Button size="sm" variant="outline" onClick={() => onTaken(t.id)}>I took this</Button>
        )}
      </div>
      <p className="text-sm">
        {t.status === "open" && t.fill_price ? `In at ${num(t.fill_price)}` : `${long ? "Buy up to" : "Sell down to"} ${num(t.entry)}`}
        {" · "}Stop {num(t.stop)} · Target {num(t.target)}
      </p>
      <p className="text-xs text-muted-foreground">
        {t.status === "open" ? (
          <>
            Open
            {t.price !== null && ` · last ${num(t.price)}`}
            {t.r !== null && <span className={t.r >= 0 ? green : red}>{` · ${t.r > 0 ? "+" : ""}${t.r}R`}</span>}
          </>
        ) : (
          `Waiting for entry, ${day(t.valid_until)} only`
        )}
        {` · breakout on ${day(t.signal_date)} · target ${t.rr}× the risk`}
      </p>
      {t.note && <p className="text-xs text-amber-600">{t.note}</p>}
    </li>
  );
}

function WatchList({ title, rows }: { title: string; rows: Watch[] }) {
  const [all, setAll] = useState(false);
  const shown = all ? rows : rows.slice(0, SHOWN);
  return (
    <div className="min-w-0">
      <p className="mb-1 text-xs font-medium">{title}</p>
      {rows.length === 0 ? (
        <p className="text-sm text-muted-foreground">None close to a breakout.</p>
      ) : (
        <ul>
          {shown.map((w) => (
            <li key={w.symbol} className="flex items-baseline justify-between gap-3 border-t py-2 first:border-t-0">
              <div className="min-w-0">
                <p className="text-sm font-medium">{w.symbol}</p>
                <p className="text-xs text-muted-foreground">
                  since {day(w.pattern.since)} · {w.pattern.touches} touches
                  {!w.tradeable && " · no futures, watch only"}
                </p>
              </div>
              <div className="shrink-0 text-right">
                <p className="text-sm tabular-nums">{w.direction === "long" ? "above" : "below"} {num(w.pattern.line)}</p>
                <p className="text-xs tabular-nums text-muted-foreground">now {num(w.close)}, {w.away_pct}% away</p>
              </div>
            </li>
          ))}
        </ul>
      )}
      {rows.length > SHOWN && (
        <button type="button" onClick={() => setAll(!all)} className="mt-1 text-xs text-muted-foreground underline hover:text-foreground">
          {all ? "Show fewer" : `Show all ${rows.length}`}
        </button>
      )}
    </div>
  );
}

export function Triangles() {
  const [view, setView] = useState<View | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const fetchData = useCallback(
    () =>
      getTriangles()
        .then((v) => {
          setView(v as View);
          setError(null);
        })
        .catch((e) => setError(errorMessage(e, "Could not load the triangles"))),
    [],
  );
  useEffect(() => {
    fetchData();
  }, [fetchData]);

  const scan = async () => {
    setBusy(true);
    try {
      const r = (await runTriangles()) as { status: string; reason?: string; forming?: number; breakouts?: number };
      if (r.status === "ok") toast.success(`${r.forming} triangles forming, ${r.breakouts} breakouts`);
      else toast.error(r.reason ?? "The scan did not run");
      await fetchData();
    } catch (e) {
      toast.error(errorMessage(e, "The scan failed"));
    } finally {
      setBusy(false);
    }
  };
  const taken = async (id: number) => {
    try {
      await markJournalAction(id, { action: "taken" });
      toast.success("Marked as taken. Enter your fill in the Trade Journal.");
      await fetchData();
    } catch (e) {
      toast.error(errorMessage(e, "Could not save"));
    }
  };

  const failed = view?.last_run && view.last_run.status !== "ok" ? view.last_run : null;
  return (
    <Card>
      <CardHeader>
        <div className="flex flex-wrap items-start justify-between gap-2">
          <CardTitle className="flex items-center gap-2 text-base">
            <Triangle className="h-4 w-4" /> Triangle breakouts
          </CardTitle>
          <Button size="sm" variant="outline" onClick={scan} disabled={busy}>{busy ? "Scanning…" : "Scan now"}</Button>
        </div>
        <CardDescription>
          {view?.trades_on === false
            ? "Shortlist only. Trading these lost money in the backtests, so no trades or alerts are made."
            : "On trial: not proven yet, not in the live results."}
          {view?.signal_date && ` ${view.stocks} stocks checked at the close of ${day(view.signal_date)}.`}
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {error && <p className="text-sm text-red-600">{error}</p>}
        {failed && <p className="text-sm text-amber-600">Last scan: {failed.reason ?? failed.status}</p>}
        {view && !view.signal_date && !failed && (
          <p className="text-sm text-muted-foreground">No scan yet. It runs after the close, with the other cash scans.</p>
        )}
        {view && (view.signal_date || view.trades.length > 0) && (
          <>
            <div>
              {(view.trades_on || view.trades.length > 0) && (
                <p className="mb-1 text-xs font-medium">
                  {view.trades_on ? "Trades (breakout confirmed by a daily close)" : "Earlier trades, followed to their exit"}
                </p>
              )}
              {!view.trades_on && view.trades.length === 0 ? null : view.trades.length === 0 ? (
                <p className="text-sm text-muted-foreground">No open trades.</p>
              ) : (
                <ul>{view.trades.map((t) => <TradeRow key={t.id} t={t} onTaken={taken} />)}</ul>
              )}
              {view.refused.length > 0 && (
                <details className="mt-1 text-xs text-muted-foreground">
                  <summary className="cursor-pointer">{view.trades_on ? "Broke out, no trade" : "Broke out"} ({view.refused.length})</summary>
                  <ul className="mt-1 space-y-0.5">
                    {view.refused.map((r) => (
                      <li key={`${r.symbol}-${r.direction}`}>
                        {r.symbol} ({r.direction === "long" ? "up" : "down"}){view.trades_on || r.reason !== "shortlist only" ? `: ${r.reason}` : ""}
                      </li>
                    ))}
                  </ul>
                </details>
              )}
            </div>
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
              <WatchList title="Shortlist: ascending" rows={view.watch.filter((w) => w.direction === "long")} />
              <WatchList title="Shortlist: descending" rows={view.watch.filter((w) => w.direction === "short")} />
            </div>
          </>
        )}
      </CardContent>
    </Card>
  );
}
