"use client";

import { useState } from "react";
import { Loader2, Ruler } from "lucide-react";
import { toast } from "sonner";
import { compareSpreadWidths } from "@/lib/api";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { errorMessage } from "@/lib/utils";

// Shapes from backend/options/spread_research.py compare_widths() (4 Dec 2026)
type S = {
  trades: number;
  win_rate?: number;
  avg_r?: number;
  avg_r_on_risk?: number;
  profit_factor?: number | null;
  max_drawdown_r?: number;
  total_inr?: number;
  avg_cost_points?: number;
};
type Row = {
  wings: Record<string, number>;
  all: S;
  by_strategy: Record<string, S>;
  by_period?: { train: S; test: S };
};
type Result = { status: string; rows: Row[]; notes: string[] };

const n = (x: number | null | undefined, d = 2) => (x === null || x === undefined ? "—" : x.toFixed(d));
const inr = (x: number | null | undefined) => (x === null || x === undefined ? "—" : `₹${Math.round(x).toLocaleString("en-IN")}`);
const tone = (x: number | null | undefined) => (!x ? "" : x > 0 ? "text-green-600" : "text-red-600");

function Cells({ s }: { s: S | undefined }) {
  if (!s || !s.trades) {
    return (
      <>
        <td className="px-2 py-1 text-right">0</td>
        <td className="px-2 py-1 text-right text-muted-foreground" colSpan={5}>—</td>
      </>
    );
  }
  return (
    <>
      <td className="px-2 py-1 text-right">{s.trades}</td>
      <td className="px-2 py-1 text-right">{n(s.win_rate, 1)}%</td>
      <td className={`px-2 py-1 text-right font-medium ${tone(s.avg_r)}`}>{n(s.avg_r, 3)}</td>
      <td className={`px-2 py-1 text-right ${tone(s.avg_r_on_risk)}`}>{n(s.avg_r_on_risk, 3)}</td>
      <td className="px-2 py-1 text-right">{n(s.profit_factor)}</td>
      <td className={`px-2 py-1 text-right ${tone(s.total_inr)}`}>{inr(s.total_inr)}</td>
    </>
  );
}

const HEAD = ["Trades", "Win %", "Avg R", "Avg R on risk", "PF", "Total ₹"];

export function WidthCompare() {
  const [form, setForm] = useState({
    start_date: "2024-06-01",
    end_date: "2026-11-25",
    split_date: "2025-12-01",
    nifty: "200, 300, 400",
    banknifty: "500, 750, 1000",
    sensex: "500, 750, 1000",
  });
  const [busy, setBusy] = useState(false);
  const [res, setRes] = useState<Result | null>(null);

  const parse = (t: string) =>
    t
      .split(",")
      .map((x) => parseInt(x.trim(), 10))
      .filter((x) => x > 0);

  const run = async () => {
    setBusy(true);
    try {
      const out = (await compareSpreadWidths({
        start_date: form.start_date,
        end_date: form.end_date,
        split_date: form.split_date || null,
        widths: { NIFTY: parse(form.nifty), BANKNIFTY: parse(form.banknifty), SENSEX: parse(form.sensex) },
      })) as Result;
      setRes(out);
    } catch (e) {
      toast.error(errorMessage(e, "Comparison failed"));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-base">
          <Ruler className="h-4 w-4" /> Wing width comparison
        </CardTitle>
        <CardDescription>
          The live spread rules re-run with wider wings (costs and 1H stop checks included). Costs are roughly fixed per leg, so a
          wider wing keeps more of the credit — this shows whether it still wins after the larger worst case. Row n uses the n-th
          width of every index.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="flex flex-wrap items-end gap-3 text-sm">
          {(["start_date", "end_date", "split_date"] as const).map((k) => (
            <label key={k} className="space-y-1">
              <span className="block text-xs text-muted-foreground">{k.replace("_", " ")}</span>
              <Input type="date" value={form[k]} onChange={(e) => setForm({ ...form, [k]: e.target.value })} className="w-40" />
            </label>
          ))}
          {(["nifty", "banknifty", "sensex"] as const).map((k) => (
            <label key={k} className="space-y-1">
              <span className="block text-xs text-muted-foreground">{k.toUpperCase()} widths</span>
              <Input value={form[k]} onChange={(e) => setForm({ ...form, [k]: e.target.value })} className="w-36" />
            </label>
          ))}
          <Button onClick={run} disabled={busy}>
            {busy ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Ruler className="mr-2 h-4 w-4" />}
            Compare
          </Button>
        </div>

        {res && (
          <div className="space-y-3 overflow-x-auto">
            <table className="w-full text-xs">
              <thead>
                <tr className="border-b text-muted-foreground">
                  <th className="px-2 py-1 text-left">Wings</th>
                  <th className="px-2 py-1 text-left">Group</th>
                  {HEAD.map((h) => (
                    <th key={h} className="px-2 py-1 text-right">
                      {h}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {res.rows.flatMap((r) => {
                  const label = Object.entries(r.wings)
                    .map(([k, v]) => `${k} ${v}`)
                    .join(" · ");
                  const groups: [string, S | undefined][] = [
                    ["All", r.all],
                    ["Iron condor", r.by_strategy.iron_condor],
                    ["Bull put", r.by_strategy.bull_put],
                    ["Bear call", r.by_strategy.bear_call],
                    ...(r.by_period ? ([["Train", r.by_period.train], ["Test", r.by_period.test]] as [string, S][]) : []),
                  ];
                  return groups
                    .map(([g, s], i) => (
                      <tr key={`${label}-${g}`} className={i === 0 ? "border-t" : ""}>
                        <td className="px-2 py-1">{i === 0 ? label : ""}</td>
                        <td className="px-2 py-1">{g}</td>
                        <Cells s={s} />
                      </tr>
                    ));
                })}
              </tbody>
            </table>
            <ul className="list-disc pl-5 text-xs text-muted-foreground">
              {res.notes.map((x) => (
                <li key={x}>{x}</li>
              ))}
            </ul>
          </div>
        )}
      </CardContent>
    </Card>
  );
}
