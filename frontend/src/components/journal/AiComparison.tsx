"use client";

import { useEffect, useState } from "react";
import { getAiComparison } from "@/lib/api";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

// GET /api/journal/ai-comparison (backend/journal/panel.py ai_comparison)
type Stats = { n: number; win_rate?: number; avg_r?: number; profit_factor?: number | null };
type Comparison = Record<string, Stats | string> & { verdict: string };

const ROWS: [string, string][] = [
  ["ai_says_yes", "AI says yes (live approvals + shadow approvals)"],
  ["ai_says_no", "AI says no (live rejections + shadow rejections)"],
  ["ai_approved", "  live: approved"],
  ["ai_rejected", "  live: rejected"],
  ["ai_below_threshold", "    of which: AI said approve, below the confidence threshold"],
  ["shadow_approved", "  shadow review: would approve"],
  ["shadow_rejected", "  shadow review: would reject"],
  ["not_reviewed", "Not reviewed by any AI"],
  ["rules_only", "  of which: approved by rules only (liquidity sweep; earlier first-half-hour, low-vol momentum)"],
];

export function AiComparison() {
  const [data, setData] = useState<Comparison | null>(null);

  useEffect(() => {
    getAiComparison()
      .then((r) => setData(r as Comparison))
      .catch(() => undefined);
  }, []);

  if (!data) return null;
  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="text-base">Is the AI review worth it?</CardTitle>
        <CardDescription>
          Closed trades of the live books by what the AI said. Rejected and skipped trades are tracked like approved ones,
          and skipped trades also get a stored &quot;shadow&quot; review (no alert), so the groups compare like for like.
          All time. <strong>{data.verdict}</strong>
        </CardDescription>
      </CardHeader>
      <CardContent>
        <table className="w-full text-sm">
          <thead className="text-xs text-muted-foreground">
            <tr className="border-b text-left">
              <th className="py-1 pr-2">Group</th>
              <th className="py-1 pr-2 text-right">Closed</th>
              <th className="py-1 pr-2 text-right">Win %</th>
              <th className="py-1 pr-2 text-right">Avg R after charges</th>
              <th className="py-1 pr-2 text-right">PF</th>
            </tr>
          </thead>
          <tbody>
            {ROWS.map(([key, label]) => {
              const s = data[key] as Stats | undefined;
              return (
                <tr key={key} className="border-b last:border-0">
                  <td className="whitespace-pre py-1 pr-2">{label}</td>
                  <td className="py-1 pr-2 text-right">{s?.n ?? 0}</td>
                  <td className="py-1 pr-2 text-right">{s?.n ? s.win_rate : "—"}</td>
                  <td className="py-1 pr-2 text-right">{s?.n ? s.avg_r : "—"}</td>
                  <td className="py-1 pr-2 text-right">{s?.n ? (s.profit_factor ?? "—") : "—"}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </CardContent>
    </Card>
  );
}
