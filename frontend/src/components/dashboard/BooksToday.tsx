"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { Library } from "lucide-react";
import { getBooksToday } from "@/lib/api";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { shortDay, inr, money, r, reason, tone } from "@/components/books/shared";

// GET /api/books/today (backend/books/journal.py today_view). Paper only: never part of Today's P&L.
type Row = {
  id: number;
  label: string;
  copy: boolean;
  symbol: string;
  entry_price: number | null;
  stop: number | null;
  target: number | null;
  exit_reason: string | null;
  pnl_r: number | null;
  pnl_rupees: number | null;
};
type View = {
  session: string | null;
  open: Row[];
  waiting: Row[];
  opened: Row[];
  closed: Row[];
  open_r: number;
  open_n: number;
  open_rupees: number;
  record: { n: number; win_rate?: number | null; avg_r?: number | null; total_r?: number | null; pnl_rupees?: number | null };
};

const SHOWN = 6;

function Rows({ title, rows, note }: { title: string; rows: Row[]; note: (t: Row) => string }) {
  if (!rows.length) return null;
  return (
    <div>
      <p className="text-xs font-medium text-muted-foreground">{title}</p>
      <ul>
        {rows.slice(0, SHOWN).map((t) => (
          <li key={t.id} className="flex items-start justify-between gap-3 border-b py-2 text-sm last:border-0">
            <div className="min-w-0">
              <p className="font-medium">{t.symbol}</p>
              <p className="text-xs text-muted-foreground">{t.label} · {note(t)}</p>
            </div>
            {t.pnl_r !== null && (
              <p className={`shrink-0 text-right ${tone(t.pnl_r)}`}>
                {money(t.pnl_rupees)}
                <span className="block text-xs">{r(t.pnl_r, 2)}</span>
              </p>
            )}
          </li>
        ))}
      </ul>
      {rows.length > SHOWN && <p className="pt-1 text-xs text-muted-foreground">and {rows.length - SHOWN} more</p>}
    </div>
  );
}

export function BooksToday() {
  const [view, setView] = useState<View | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    getBooksToday()
      .then((v) => setView(v as View))
      .catch(() => setFailed(true));
  }, []);
  if (failed) return <p className="text-xs text-muted-foreground">Strategy from Books: could not load.</p>;
  if (!view) return null;
  const empty = !view.open.length && !view.waiting.length && !view.closed.length;
  const at = (x: number | null) => (x === null ? "–" : inr(x));
  return (
    <Card>
      <CardHeader className="pb-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle className="flex items-center gap-2 text-base"><Library className="h-4 w-4" /> Strategy from Books</CardTitle>
          <Link href="/books" className="text-xs text-primary underline">Journal and backtests</Link>
        </div>
        <CardDescription>Paper trades only, not part of your P&amp;L above.</CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        <div className="grid grid-cols-3 gap-3 text-sm">
          <div>
            <p className="text-xs text-muted-foreground">Open now</p>
            <p className="font-medium">{view.open_n}</p>
            {!!view.open_n && <p className={`text-xs ${tone(view.open_rupees)}`}>{money(view.open_rupees)}</p>}
          </div>
          <div>
            <p className="text-xs text-muted-foreground">Closed so far</p>
            <p className="font-medium">{view.record.n}</p>
            {!!view.record.n && <p className="text-xs text-muted-foreground">{Math.round(view.record.win_rate ?? 0)}% won</p>}
          </div>
          <div>
            <p className="text-xs text-muted-foreground">Result so far</p>
            <p className={`font-medium ${tone(view.record.pnl_rupees)}`}>{view.record.n ? money(view.record.pnl_rupees) : "–"}</p>
            {!!view.record.n && <p className={`text-xs ${tone(view.record.avg_r)}`}>{r(view.record.avg_r, 2)} a trade</p>}
          </div>
        </div>
        {[...view.open, ...view.waiting, ...view.closed].some((t) => t.copy) && (
          <p className="text-xs text-muted-foreground">Test copies are listed but left out of these totals, because they mostly hold the same trades.</p>
        )}
        {empty && !view.record.n && <p className="text-sm text-muted-foreground">No paper trades yet. New signals are checked every trading evening.</p>}
        <Rows title={`Closed on ${shortDay(view.session)}`} rows={view.closed} note={(t) => reason(t.exit_reason)} />
        <Rows title="To buy at the next open" rows={view.waiting} note={() => "signal today"} />
        <Rows title="Open" rows={view.open} note={(t) => (t.stop === null ? `entered at ${at(t.entry_price)}` : `in at ${at(t.entry_price)}, stop ${at(t.stop)}, target ${at(t.target)}`)} />
      </CardContent>
    </Card>
  );
}
