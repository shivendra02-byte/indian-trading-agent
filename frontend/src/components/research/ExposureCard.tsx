"use client";

import { useState } from "react";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { num, tone } from "@/components/research/shared";

// GET /api/research/journal → exposure (backend/research/exposure.py): open research trades by market.
export type ExposureMarket = {
  market: string;
  long: string[];
  short: string[];
  books: number;
  net: number;
  side: string;
  overlap: boolean;
  conflict: boolean;
  open_r: number;
  rupees: number;
  live_books: string[];
};
export type Exposure = {
  markets: ExposureMarket[];
  overlaps: number;
  conflicts: number;
  singles: number;
  note: string;
};

const rupees = (x: number) => `${x < 0 ? "-" : ""}₹${Math.abs(x).toLocaleString("en-IN")}`;

export function ExposureCard({ exposure }: { exposure: Exposure | null }) {
  const [showAll, setShowAll] = useState(false);
  if (!exposure) return null;
  const shown = showAll ? exposure.markets : exposure.markets.filter((m) => m.overlap);
  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="flex flex-wrap items-center gap-2 text-sm">
          Exposure by market
          <span className="text-xs font-normal text-muted-foreground">
            {exposure.overlaps} held in 2+ books · {exposure.conflicts} held both ways · {exposure.singles} in one book
          </span>
          <Button size="sm" variant="outline" className="h-7 px-2 text-xs" onClick={() => setShowAll((v) => !v)}>
            {showAll ? "Only markets in 2+ books" : "Show every market"}
          </Button>
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-2">
        {shown.length === 0 ? (
          <p className="text-xs text-muted-foreground">
            {exposure.markets.length ? "No market is held in more than one book." : "No open research trades."}
          </p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead className="text-muted-foreground">
                <tr>
                  {["Market", "Position", "Long in", "Short in", "Books", "Open R", "₹ (per lot)"].map((h, i) => (
                    <th key={h} className={`py-1 pr-3 font-normal ${i >= 4 ? "text-right" : "text-left"}`}>{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {shown.map((m) => (
                  <tr key={m.market} className={`border-t ${m.conflict ? "bg-amber-50 dark:bg-amber-950/30" : ""}`}>
                    <td className="py-1 pr-3 font-medium">{m.market}</td>
                    <td className={`pr-3 ${m.conflict ? "font-medium text-amber-700" : m.side === "short" ? "text-red-600" : "text-green-600"}`}>
                      {m.side}
                    </td>
                    <td className="pr-3">{m.long.join(", ") || "—"}</td>
                    <td className="pr-3">{m.short.join(", ") || "—"}</td>
                    <td className="pr-3 text-right">{m.books}</td>
                    <td className={`pr-3 text-right ${tone(m.open_r)}`}>{num(m.open_r)}</td>
                    <td className={`pr-3 text-right ${tone(m.rupees)}`}>{rupees(m.rupees)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        <p className="text-xs text-muted-foreground">
          {exposure.note} Live books (Telegram alerts) with an open position:{" "}
          {Array.from(new Set(exposure.markets.flatMap((m) => m.live_books))).join(", ") || "none"}.
        </p>
      </CardContent>
    </Card>
  );
}
