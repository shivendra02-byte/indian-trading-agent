"use client";

import { Fragment, useState } from "react";
import { Loader2, Play } from "lucide-react";
import { toast } from "sonner";
import { runGridTest } from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { errorMessage } from "@/lib/utils";
import { num, tone } from "@/components/research/shared";

// POST /api/research/lab/grid-test (backend/research/grid.py). Backtest only.
type Stats = {
  baskets: number;
  pnl: number;
  win_rate: number | null;
  avg_win: number | null;
  avg_loss: number | null;
  worst: number;
  profit_factor: number | null;
};
type Row = Stats & {
  side: string;
  version: string;
  label: string;
  before: Stats;
  after: Stats;
  markets: number;
  markets_up: number;
  margin_calls: number;
  misses?: string[];
};
type Market = Stats & {
  symbol: string;
  side: string;
  version: string;
  from: string;
  money_needed: number;
  account_end: number;
  margin_call: string | null;
  blown: string | null;
};
type Result = {
  split: string;
  from: string | null;
  to: string | null;
  capital: number;
  sides: Record<string, string>;
  table: Row[];
  markets: Market[];
  skipped: string[];
};

// ₹ in lakh / crore: these numbers run from thousands to crores
function rupees(x: number | null) {
  if (x === null) return "–";
  const a = Math.abs(x);
  const text = a >= 1e7 ? `${(a / 1e7).toFixed(1)} cr` : a >= 1e5 ? `${(a / 1e5).toFixed(1)} lakh` : a.toLocaleString("en-IN", { maximumFractionDigits: 0 });
  return `${x < 0 ? "−" : ""}₹${text}`;
}

function Markets({ rows }: { rows: Market[] }) {
  return (
    <table className="w-full whitespace-nowrap">
      <thead className="text-muted-foreground">
        <tr className="border-b text-right">
          <th className="py-1 pr-3 text-left font-normal">Market</th>
          <th className="pr-3 font-normal">Baskets</th>
          <th className="pr-3 font-normal">Win %</th>
          <th className="pr-3 font-normal">Total</th>
          <th className="pr-3 font-normal">Worst basket</th>
          <th className="pr-3 font-normal">Money needed</th>
          <th className="pr-3 font-normal">₹10 lakh account ends at</th>
          <th className="font-normal">First margin call</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((m) => (
          <tr key={m.symbol} className="border-b text-right last:border-0">
            <td className="py-1 pr-3 text-left">{m.symbol} <span className="text-muted-foreground">from {m.from.slice(0, 4)}</span></td>
            <td className="pr-3">{m.baskets}</td>
            <td className="pr-3">{num(m.win_rate, 1)}</td>
            <td className={`pr-3 ${tone(m.pnl)}`}>{rupees(m.pnl)}</td>
            <td className="pr-3">{rupees(m.worst)}</td>
            <td className="pr-3">{rupees(m.money_needed)}</td>
            <td className="pr-3">{rupees(m.account_end)}</td>
            <td>{m.margin_call ?? m.blown ?? "none"}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function GridTest() {
  const [data, setData] = useState<Result | null>(null);
  const [loading, setLoading] = useState(false);
  const [open, setOpen] = useState<string | null>(null);

  const run = async () => {
    setLoading(true);
    try {
      setData((await runGridTest()) as Result);
    } catch (e) {
      toast.error(errorMessage(e, "The grid test failed"));
    } finally {
      setLoading(false);
    }
  };

  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="flex items-center justify-between text-sm">
          Grid + martingale test
          <Button size="sm" onClick={run} disabled={loading}>
            {loading ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : <Play className="mr-1 h-4 w-4" />}
            Run
          </Button>
        </CardTitle>
        <CardDescription className="text-xs">
          Adds lots each time the price moves one daily ATR against the position and closes the whole basket one ATR in profit.
          Daily bars, after costs. Backtest only. Needs the long daily history above.
        </CardDescription>
      </CardHeader>
      {data && (
        <CardContent className="space-y-3 text-xs">
          {!data.table.length && <p>No market has enough history. Download the research history above first.</p>}
          {!!data.table.length && (
            <>
              <p>
                {data.from} to {data.to}. A high win rate alone means little here: compare the average win with the worst basket.
              </p>
              <div className="overflow-x-auto">
                <table className="w-full whitespace-nowrap">
                  <thead className="text-muted-foreground">
                    <tr className="border-b text-right">
                      <th className="py-1 pr-3 text-left font-normal">Version (press for markets)</th>
                      <th className="pr-3 font-normal">Baskets</th>
                      <th className="pr-3 font-normal">Win %</th>
                      <th className="pr-3 font-normal">Average win</th>
                      <th className="pr-3 font-normal">Worst basket</th>
                      <th className="pr-3 font-normal">Total</th>
                      <th className="pr-3 font-normal">PF before {data.split.slice(0, 4)}</th>
                      <th className="pr-3 font-normal">PF after</th>
                      <th className="pr-3 font-normal">Markets up</th>
                      <th className="pr-3 font-normal">Margin calls</th>
                      <th className="text-left font-normal">Result</th>
                    </tr>
                  </thead>
                  <tbody>
                    {Object.entries(data.sides).map(([side, name]) => (
                      <Fragment key={side}>
                        <tr>
                          <td colSpan={11} className="pb-1 pt-3 font-medium">{name}</td>
                        </tr>
                        {data.table.filter((r) => r.side === side).map((r) => {
                          const key = `${side}:${r.version}`;
                          return (
                            <Fragment key={key}>
                              <tr className="border-b text-right align-top">
                                <td className="min-w-40 !whitespace-normal py-1 pr-3 text-left">
                                  <button type="button" className="text-left hover:underline" aria-expanded={open === key}
                                          onClick={() => setOpen(open === key ? null : key)}>
                                    {r.label}
                                  </button>
                                </td>
                                <td className="py-1 pr-3">{r.baskets}</td>
                                <td className="py-1 pr-3">{num(r.win_rate, 1)}</td>
                                <td className="py-1 pr-3">{rupees(r.avg_win)}</td>
                                <td className="py-1 pr-3">{rupees(r.worst)}</td>
                                <td className={`py-1 pr-3 ${tone(r.pnl)}`}>{rupees(r.pnl)}</td>
                                <td className="py-1 pr-3">{num(r.before.profit_factor)}</td>
                                <td className="py-1 pr-3">{num(r.after.profit_factor)}</td>
                                <td className="py-1 pr-3">{r.markets_up} of {r.markets}</td>
                                <td className="py-1 pr-3">{r.margin_calls} of {r.markets}</td>
                                <td className="min-w-48 !whitespace-normal py-1 text-left">
                                  {!r.misses ? <span className="text-muted-foreground">comparison</span>
                                    : r.misses.length ? <><Badge variant="secondary">fails</Badge> {r.misses.join("; ")}</>
                                    : <Badge>passes</Badge>}
                                </td>
                              </tr>
                              {open === key && (
                                <tr>
                                  <td colSpan={11} className="bg-muted/40 p-2">
                                    <Markets rows={data.markets.filter((m) => m.side === side && m.version === r.version)} />
                                  </td>
                                </tr>
                              )}
                            </Fragment>
                          );
                        })}
                      </Fragment>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
          {!!data.skipped.length && <p className="text-amber-700 dark:text-amber-400">Not enough history: {data.skipped.join(", ")}.</p>}
          <p className="text-muted-foreground">
            Totals assume unlimited money. &quot;Money needed&quot; is the capital that would have covered margin and open loss on the worst day.
            Margin rates are estimates, and index lots use today&apos;s lot size.
          </p>
        </CardContent>
      )}
    </Card>
  );
}
