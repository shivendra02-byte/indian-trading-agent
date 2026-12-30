"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { Loader2, RefreshCw, Wallet } from "lucide-react";
import { getTodayPnl } from "@/lib/api";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { QuantityInput } from "@/components/journal/QuantityInput";
import { setupName } from "@/lib/utils";

// GET /api/pnl/today (backend/pnl_today.py)
type Row = {
  book: "mine" | "system";
  id: number;
  name: string;
  segment: string;
  setup?: string;
  direction: string;
  state: "closed" | "awaiting_exit" | "open" | "pending";
  at: string | null;
  price: number | null;
  entry: number | null;
  r: number | null;
  pnl: number | null;               // since the entry
  day_pnl: number | null;           // today only; null = no price from today, or no stored close for the day before
  note?: string | null;
  alert?: "AI approved" | "rules only";
  taken?: boolean;
  live?: boolean;
  stale?: boolean;
  stop?: number | null;
  stop_state?: string | null;
  stop_locked_r?: number | null;
  journal_id?: number | null;
  qty?: number | null;
  own_qty?: boolean;
  qty_unit?: string;
  duplicate_of?: string | null;     // the same buy as another row: left out of the totals
};
type Book = {
  rows: Row[];
  day_pnl: number | null;
  day_missing: number;
  realised_pnl: number;
  realised_r: number;
  unrealised_pnl: number;
  unrealised_r: number;
  total_pnl: number;
  ended_today: number;
  wins: number;
  open: number;
  pending: number;
};
type LiveFeed = { state: string; connected: boolean; subscribed: number; last_tick: string | null; refresh_seconds: number };
type Summary = {
  date: string;
  as_of: string;
  live_feed?: LiveFeed;
  notice?: string | null;
  mine: Book;
  system: Book;
  total: Book;
};

const STATE_LABEL: Record<Row["state"], string> = {
  closed: "closed",
  awaiting_exit: "stop/target hit",
  open: "open",
  pending: "waiting entry",
};

function rupees(x: number | null | undefined) {
  if (x == null) return "—";
  const sign = x > 0 ? "+" : x < 0 ? "−" : "";
  return `${sign}₹${Math.abs(x).toLocaleString("en-IN", { maximumFractionDigits: 0 })}`;
}
function rr(x: number | null | undefined) {
  if (x == null) return "—";
  return `${x > 0 ? "+" : ""}${x.toFixed(2)}R`;
}
function tone(x: number | null | undefined) {
  if (x == null || x === 0) return "";
  return x > 0 ? "text-emerald-600" : "text-red-600";
}
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
// the time of a price; an earlier day's price also shows its date ("7 Dec 15:15")
function time(at: string | null, day?: string) {
  if (!at) return "";
  const clock = at.length > 10 ? at.replace("T", " ").slice(11, 16) : "";
  if (day && at.slice(0, 10) !== day) {
    const d = `${Number(at.slice(8, 10))} ${MONTHS[Number(at.slice(5, 7)) - 1] ?? ""}`;
    return clock ? `${d} ${clock}` : d;
  }
  return clock || at.slice(5);
}

function BookBlock({ title, book, href, day, onSaved }: { title: string; book: Book; href: string; day: string; onSaved: () => void }) {
  return (
    <div className="min-w-0 space-y-2">
      <div className="flex items-baseline justify-between gap-2">
        <Link href={href} className="text-sm font-medium hover:underline">
          {title}
        </Link>
        <span className="text-sm">
          today <b className={tone(book.day_pnl)}>{rupees(book.day_pnl)}</b>
        </span>
      </div>
      <div className="grid grid-cols-2 gap-2 text-xs">
        <div className="rounded border p-2">
          <div className="text-muted-foreground">Ended today ({book.ended_today}, {book.wins} won)</div>
          <div className={`font-medium ${tone(book.realised_pnl)}`}>
            {rupees(book.realised_pnl)} · {rr(book.realised_r)}
          </div>
        </div>
        <div className="rounded border p-2">
          <div className="text-muted-foreground">Still open ({book.open})</div>
          <div className={`font-medium ${tone(book.unrealised_pnl)}`}>
            {rupees(book.unrealised_pnl)} · {rr(book.unrealised_r)}
          </div>
        </div>
      </div>
      <p className="text-xs text-muted-foreground">Both boxes count from the entry.</p>
      {book.rows.length === 0 ? (
        <p className="text-xs text-muted-foreground">Nothing open or ended today.</p>
      ) : (
        // phones: wrap the text instead of the usual sideways scroll, which hid the ₹ column (24 Dec 2026)
        // fixed column widths: a changing price must not re-wrap the text and move the rows (29 Dec 2026)
        <table className="!table w-full table-fixed text-xs tabular-nums">
          <colgroup>
            <col />
            <col className="w-[34%]" />
            <col className="w-[24%]" />
          </colgroup>
          <tbody>
            {book.rows.map((r) => (
              <tr key={`${r.book}-${r.segment}-${r.id}`} className="border-t align-top" title={r.note ?? undefined}>
                <td className="!whitespace-normal py-1 pr-2">
                  <div className="break-words font-medium">{r.name}</div>
                  <div className="text-muted-foreground">
                    {r.segment}
                    {r.setup && setupName(r.setup, r.direction).toLowerCase() !== r.segment.toLowerCase() ? ` · ${setupName(r.setup, r.direction)}` : ""}
                    {r.alert ? ` · ${r.alert}` : ""}
                    {r.taken ? " · you took it" : ""} ·{" "}
                    <span className={r.direction === "short" ? "text-red-600" : r.direction === "long" ? "text-emerald-600" : ""}>
                      {r.direction}
                    </span>
                  </div>
                  {r.book === "mine" && r.journal_id != null && (
                    <div className="mt-1 flex flex-wrap items-center gap-1 text-muted-foreground">
                      <QuantityInput key={`${r.id}-${r.own_qty ? r.qty : ""}`} id={r.journal_id} own={r.own_qty ? r.qty ?? null : null}
                        system={r.own_qty ? null : r.qty} unit={r.qty_unit ?? "shares"} onSaved={onSaved} />
                      {r.qty_unit}{r.own_qty ? "" : " (system's size)"}
                    </div>
                  )}
                  {r.duplicate_of && (
                    <div className="mt-1 text-amber-600">
                      {r.qty_unit ? `Same buy as ${r.duplicate_of}: not counted again. Bought it twice? Enter your ${r.qty_unit} on both.`
                        : `Same trade as ${r.duplicate_of}: not counted again.`}
                    </div>
                  )}
                </td>
                <td className="!whitespace-normal py-1 pr-2">
                  <Badge variant={r.state === "closed" ? "secondary" : r.state === "awaiting_exit" ? "destructive" : "outline"} className="text-[10px]">
                    {STATE_LABEL[r.state]}
                  </Badge>
                  <div className="text-muted-foreground">
                    {r.live ? (
                      <span className="text-emerald-600">● live {time(r.at, day)}</span>
                    ) : r.stale ? (
                      <span className="text-amber-600" title="No price from today yet: this is the last stored bar close">
                        old price · {time(r.at, day)}
                      </span>
                    ) : (
                      time(r.at, day)
                    )}
                  </div>
                  {r.state === "open" && r.stop != null && (
                    <div
                      className={r.stop_state === "initial" ? "text-muted-foreground" : "text-sky-700 dark:text-sky-400"}
                      title="Current stop-loss: the initial stop until 1R, then breakeven, then trailing"
                    >
                      SL {r.stop.toLocaleString("en-IN", { maximumFractionDigits: 2 })}
                      {r.stop_state && r.stop_state !== "initial" ? ` · ${r.stop_state}` : ""}
                      {r.stop_locked_r != null && r.stop_locked_r >= 0 ? ` · ${rr(r.stop_locked_r)} locked` : ""}
                    </div>
                  )}
                </td>
                <td className={`!whitespace-normal py-1 text-right ${r.duplicate_of ? "text-muted-foreground line-through" : tone(r.pnl)}`}>
                  <div>{rupees(r.pnl)}</div>
                  <div>{r.note && r.pnl == null ? <span className="text-amber-600">{r.note}</span> : rr(r.r)}</div>
                  {r.state !== "pending" && !r.duplicate_of && (
                    <div className="mt-0.5 text-muted-foreground" title={r.day_pnl == null ? "No price from today yet, or yesterday's close is not stored" : "Moved today only"}>
                      today <span className={`whitespace-nowrap ${tone(r.day_pnl)}`}>{rupees(r.day_pnl)}</span>
                    </div>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

export function TodayPnl() {
  const [data, setData] = useState<Summary | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const fetchData = useCallback(() => {
    getTodayPnl()
      .then((res) => {
        setData(res as Summary);
        setError(null);
      })
      .catch(() => setError("Could not load today's P&L"))
      .finally(() => setLoading(false));
  }, []);

  // every few seconds while the Kite live feed is connected, else once a minute (trackers update per bar)
  const live = !!data?.live_feed?.connected;
  const every = live ? Math.max(1, data?.live_feed?.refresh_seconds ?? 5) * 1000 : 60_000;
  useEffect(() => {
    fetchData();
  }, [fetchData]);
  useEffect(() => {
    const t = setInterval(fetchData, every);
    return () => clearInterval(t);
  }, [fetchData, every]);

  const reload = () => {
    setLoading(true);
    fetchData();
  };

  return (
    <Card>
      <CardHeader className="pb-2">
        <div className="flex items-start justify-between gap-2">
          <div>
            <CardTitle className="flex items-center gap-2 text-base">
              <Wallet className="h-4 w-4" /> Today&apos;s P&amp;L
            </CardTitle>
            <CardDescription>
              Yours = My futures trades + journal trades you marked Taken. System = paper trades you were alerted on
              (AI-approved or rules only).
            </CardDescription>
          </div>
          <Button size="sm" variant="ghost" onClick={reload} disabled={loading} aria-label="Refresh today's P&L">
            {loading ? <Loader2 className="h-4 w-4 animate-spin" /> : <RefreshCw className="h-4 w-4" />}
          </Button>
        </div>
      </CardHeader>
      <CardContent>
        {error && <p className="text-sm text-red-600">{error}</p>}
        {data?.notice && <p className="mb-3 rounded-md border border-amber-300 bg-amber-50 p-2 text-sm text-amber-800 dark:bg-amber-950/30 dark:text-amber-300">{data.notice}</p>}
        {data && (
          <div className="mb-4 grid grid-cols-2 gap-2 tabular-nums">
            <div className="rounded-lg border p-3">
              <div className="text-xs text-muted-foreground">Today&apos;s change</div>
              <div className={`text-lg font-semibold ${tone(data.total.day_pnl)}`}>{rupees(data.total.day_pnl)}</div>
              <div className="text-xs text-muted-foreground">
                since the last close, or the entry if opened today
                {data.total.day_missing > 0 && (
                  <span className="text-amber-600"> · {data.total.day_missing} of {data.total.open + data.total.ended_today} trades have no figure for today</span>
                )}
              </div>
            </div>
            <div className="rounded-lg border p-3">
              <div className="text-xs text-muted-foreground">Total since entry</div>
              <div className={`text-lg font-semibold ${tone(data.total.total_pnl)}`}>{rupees(data.total.total_pnl)}</div>
              <div className="text-xs text-muted-foreground">the same trades, from the day each was opened</div>
            </div>
          </div>
        )}
        {data && (
          <div className="grid gap-6 md:grid-cols-2">
            <BookBlock title="Your trades" book={data.mine} href="/my-trades" day={data.date} onSaved={fetchData} />
            <BookBlock title="System paper trades" book={data.system} href="/journal" day={data.date} onSaved={fetchData} />
          </div>
        )}
        {/* below the trades: this line changes length, and above them it pushed the list up and down */}
        {data && (
          <p className="mt-3 text-xs tabular-nums text-muted-foreground">
            Updated {data.as_of.slice(11, 19)}.
            {data.live_feed && (
              <span className={live ? "text-emerald-600" : ""}>
                {" "}
                {live
                  ? `Live prices on (${data.live_feed.subscribed} contracts${data.live_feed.last_tick ? `, last tick ${data.live_feed.last_tick.slice(11, 19)}` : ""}).`
                  : `Live prices ${data.live_feed.state}; open trades use a Kite quote when one can be fetched, else the last bar close.`}
              </span>
            )}
          </p>
        )}
        {data && (
          <p className="mt-3 text-xs text-muted-foreground">
            Total since entry: ended today <b className={tone(data.total.realised_pnl)}>{rupees(data.total.realised_pnl)}</b>{" "}
            ({rr(data.total.realised_r)}) · open <b className={tone(data.total.unrealised_pnl)}>{rupees(data.total.unrealised_pnl)}</b>{" "}
            ({rr(data.total.unrealised_r)}). Stop/target hits on your trades count at the hit price until you enter your
            exit. Live prices only change the open P&L shown here; trades still end on completed bars. System ₹ is after charges once closed; EWMA trend ₹ is at 1% risk (₹10,000 per 1R), not one lot. A trade you took counts once in the total, as yours (your
            fill and exit, the quantity you enter or else the system&apos;s, no charges). The same shares bought on two strategies&apos; signals count once.
          </p>
        )}
      </CardContent>
    </Card>
  );
}
