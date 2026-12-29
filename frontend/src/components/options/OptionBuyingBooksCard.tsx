"use client";

import { useEffect, useState } from "react";
import { getNiftyOptionsScan } from "@/lib/api";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";

// GET /api/scans/nifty-options → books (backend/signals/nifty_options.live_books): the shadow
// record of the NIFTY option-buying v2 pullback books, priced on the real option after costs.
type Book = {
  trades: number;
  days: number;
  open: number;
  skipped: number;
  win_rate: number | null;
  avg_net_r: number | null;
  total_r: number;
  rupees: number;
  evidence: boolean;
};
type ScanResponse = { books?: Record<string, Book> };

const LABEL: Record<string, string> = {
  opt_pb_a: "A · VWAP pullback",
  opt_pb_b: "B · EMA20 pullback",
  opt_pb_c: "C · VWAP + volume, no 15m regime",
  opt_pb_d: "D · VWAP + volume + 15m regime",
};

function label(name: string): string {
  const timed = name.endsWith("_ts");
  const base = LABEL[timed ? name.slice(0, -3) : name] ?? name;
  return timed ? `${base} + time stop` : base;
}

export function OptionBuyingBooksCard() {
  const [books, setBooks] = useState<Record<string, Book> | null>(null);

  useEffect(() => {
    getNiftyOptionsScan()
      .then((r) => setBooks((r as ScanResponse).books ?? {}))
      .catch(() => setBooks({}));
  }, []);

  const rows = Object.entries(books ?? {});
  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="flex items-center gap-2 text-base">
          NIFTY option buying v2 <Badge variant="outline">research</Badge>
        </CardTitle>
        <CardDescription>
          Pullback books on 5-minute bars, each trade priced on the real call or put after costs. No AI review,
          no Telegram. A book needs 30 trades on 15 days before its numbers mean anything.
        </CardDescription>
      </CardHeader>
      <CardContent>
        {books === null ? (
          <p className="text-sm text-muted-foreground">Loading…</p>
        ) : rows.length === 0 ? (
          <p className="text-sm text-muted-foreground">The v2 books are switched off.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead>
                <tr className="text-left text-muted-foreground">
                  {["Book", "Closed", "Days", "Open", "Skipped", "Win rate", "Avg net R", "Total R", "₹ after costs", "Evidence"].map((h) => (
                    <th key={h} className="whitespace-nowrap py-1 pr-3 font-medium">{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {rows.map(([name, b]) => (
                  <tr key={name} className="border-t">
                    <td className="py-1 pr-3">{label(name)}</td>
                    <td className="py-1 pr-3">{b.trades}</td>
                    <td className="py-1 pr-3">{b.days}</td>
                    <td className="py-1 pr-3">{b.open}</td>
                    <td className="py-1 pr-3">{b.skipped}</td>
                    <td className="py-1 pr-3">{b.win_rate == null ? "—" : `${b.win_rate}%`}</td>
                    <td className={`py-1 pr-3 ${(b.avg_net_r ?? 0) > 0 ? "text-emerald-600" : (b.avg_net_r ?? 0) < 0 ? "text-red-600" : ""}`}>
                      {b.avg_net_r == null ? "—" : `${b.avg_net_r > 0 ? "+" : ""}${b.avg_net_r}`}
                    </td>
                    <td className="py-1 pr-3">{b.total_r}</td>
                    <td className="py-1 pr-3">{b.rupees.toLocaleString("en-IN")}</td>
                    <td className="py-1 pr-3">{b.evidence ? "yes" : "not yet"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </CardContent>
    </Card>
  );
}
