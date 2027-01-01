"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { getSetupGrades } from "@/lib/api";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { num, tone } from "@/components/research/shared";
import { errorMessage } from "@/lib/utils";

type Part = { trades: number; avg_r: number | null };
type Setup = {
  key: string;
  name: string;
  page: string;
  grade: "A" | "B" | "C" | "D" | null;
  reason: string;
  trades: number;
  avg_r: number | null;
  expected_r: number | null;
  before_costs: boolean;
  live: { closed: number; avg_r: number | null } | null;
  test: { split: string; before: Part; after: Part; source: string; day: string; start: string } | null;
};
type Grades = {
  live: Setup[];
  research: Setup[];
  proof_from: string;
  limits: { min_trades: number; min_each: number; min_trades_a: number; min_live: number };
};

const BADGE: Record<string, string> = {
  A: "bg-profit/15 text-profit",
  B: "bg-brand-soft text-brand",
  C: "bg-muted text-muted-foreground",
  D: "bg-loss/15 text-loss",
};

const part = (p: Part) => (p.trades ? `${num(p.avg_r, 3)}R over ${p.trades}` : "no trades");

function SetupRow({ s }: { s: Setup }) {
  return (
    <li className="flex gap-3 border-t py-3 first:border-t-0">
      <span className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-md text-lg font-semibold ${BADGE[s.grade ?? "C"]}`}>
        {s.grade ?? "?"}
      </span>
      <div className="min-w-0 flex-1 space-y-0.5">
        <div className="flex flex-wrap items-baseline justify-between gap-x-3">
          <Link href={s.page} className="font-medium hover:underline">{s.name}</Link>
          <span className="text-sm">
            <span className="text-muted-foreground">Expected </span>
            <span className={`font-medium ${tone(s.expected_r)}`}>{s.expected_r == null ? "—" : `${num(s.expected_r, 3)}R`}</span>
          </span>
        </div>
        <p className="text-sm">{s.reason}</p>
        {s.test && (
          <p className="text-xs text-muted-foreground">
            Backtest from {s.test.start}: {part(s.test.before)} before {s.test.split}, {part(s.test.after)} after. {s.test.source}, {s.test.day}.
          </p>
        )}
        {s.live && (
          <p className="text-xs text-muted-foreground">
            New trades: {s.live.closed} closed{s.live.avg_r == null ? "" : `, average ${num(s.live.avg_r)}R${s.before_costs ? " before costs" : ""}`}.
          </p>
        )}
      </div>
    </li>
  );
}

export default function SetupGradesPage() {
  const [data, setData] = useState<Grades | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let alive = true;
    getSetupGrades()
      .then((res) => {
        if (alive) setData(res as Grades);
      })
      .catch((e) => {
        if (!alive) return;
        setFailed(true);
        toast.error(errorMessage(e, "Could not load the setup grades"));
      });
    return () => {
      alive = false;
    };
  }, []);

  return (
    <div className="space-y-6 p-4 md:p-6">
      <div>
        <h1 className="text-xl font-semibold">Setup Grades</h1>
        <p className="text-sm text-muted-foreground">
          How good the evidence is that a setup makes money. For information only: no alert, trade size or ranking uses it.
        </p>
      </div>

      {!data && <p className="text-sm text-muted-foreground">{failed ? "Could not load the grades. Reload the page to try again." : "Loading…"}</p>}

      {data && (
        <>
          <Card>
            <CardHeader className="pb-2">
              <CardTitle className="text-sm">What the grades mean</CardTitle>
            </CardHeader>
            <CardContent className="space-y-1 text-sm">
              <p><b>A</b>: profit in both backtest periods over {data.limits.min_trades_a}+ trades, clearly above luck, and {data.limits.min_live}+ new trades that also made money.</p>
              <p><b>B</b>: profit in both backtest periods, but not proven yet.</p>
              <p>
                <b>C</b>: mixed results, no usable test, or too few trades (under {data.limits.min_trades}, or under {data.limits.min_each} in one period).
              </p>
              <p><b>D</b>: lost in both periods.</p>
              <p className="text-xs text-muted-foreground">
                Backtests are after costs. New trades are signals from {data.proof_from} on, because the live strategies were chosen just before that, after seeing
                older results. Expected R is the backtest average, pulled towards zero when there are few trades. It is not a forecast for one trade.
              </p>
            </CardContent>
          </Card>
          {([["Live", data.live], ["Research", data.research]] as const).map(([title, rows]) => (
            <Card key={title}>
              <CardHeader className="pb-2">
                <CardTitle className="text-sm">{title}</CardTitle>
              </CardHeader>
              <CardContent>
                <ul>{rows.map((s) => <SetupRow key={s.key} s={s} />)}</ul>
              </CardContent>
            </Card>
          ))}
        </>
      )}
    </div>
  );
}
