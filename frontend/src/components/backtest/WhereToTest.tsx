"use client";

import Link from "next/link";
import { GROUP_NAME, useStrategyGroups, type GroupName } from "@/lib/strategyGroups";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";

/** Where each strategy is backtested, in the two groups (29 Dec 2026). */
export function WhereToTest() {
  const { groups, failed } = useStrategyGroups();
  return (
    <Card>
      <CardHeader className="pb-1"><CardTitle className="text-base">Where to backtest each strategy</CardTitle></CardHeader>
      <CardContent className="grid gap-6 text-sm md:grid-cols-2">
        {failed && <p className="text-loss">{failed}</p>}
        {groups && (["live", "research"] as GroupName[]).map((g) => (
          <details key={g} open={g === "live"}>
            <summary className="cursor-pointer font-medium">{GROUP_NAME[g]} ({groups[g].length})</summary>
            <ul className="mt-2 divide-y">
              {groups[g].map((s) => (
                <li key={s.key} className="flex justify-between gap-3 py-1.5">
                  <span>{s.name}</span>
                  <span className="text-right text-xs text-muted-foreground">
                    {s.backtest.startsWith("here: ") ? `Below: ${s.backtest.slice(6)}`
                      : s.backtest.startsWith("MCX in ") ? "Backtest every setup (MCX)"
                      : s.backtest === "no backtest" ? "No backtest"
                      : <Link href={s.page} className="underline">{s.backtest}</Link>}
                  </span>
                </li>
              ))}
            </ul>
          </details>
        ))}
      </CardContent>
    </Card>
  );
}
