"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { LineChart } from "lucide-react";
import { useTheme } from "next-themes";
import type { IChartApi } from "lightweight-charts";
import { getPerformance } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { errorMessage, setupName } from "@/lib/utils";

// GET /api/pnl/performance (backend/system_performance.py)
type Point = { date: string; pnl: number; total: number; won: number; lost: number; wins: number; losses: number };
type View = "net" | "split";
type Book = {
  key: string;
  label: string;
  open: number;
  trades: number;
  win_rate: number | null;
  pnl: number;
  pnl_pct: number;
  avg_r: number | null;
  profit_factor: number | null;
  max_drawdown: number;
  max_drawdown_pct: number;
  enough: boolean;
  curve: Point[];
  months: { month: string; trades: number; pnl: number }[];
};
type Trade = {
  book: string;
  symbol: string;
  setup: string;
  direction: string;
  exit: string;
  reason: string | null;
  r: number | null;
  pnl: number;
};
type Performance = { capital: number; min_trades: number; books: Book[]; latest: Trade[] };

const PERIODS: { label: string; days?: number }[] = [{ label: "30 days", days: 30 }, { label: "90 days", days: 90 }, { label: "All" }];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const monthName = (m: string) => `${MONTHS[Number(m.slice(5, 7)) - 1]} ${m.slice(0, 4)}`;
const shortDay = (d: string) => `${Number(d.slice(8, 10))} ${MONTHS[Number(d.slice(5, 7)) - 1]}`;
const rupees = (x: number) =>
  `${x > 0 ? "+" : x < 0 ? "−" : ""}₹${Math.abs(x).toLocaleString("en-IN", { maximumFractionDigits: 0 })}`;
const signed = (x: number | null, digits = 2) => (x === null ? "–" : `${x > 0 ? "+" : ""}${x.toFixed(digits)}`);
const tone = (x: number | null) =>
  !x ? "" : x > 0 ? "text-emerald-600 dark:text-emerald-400" : "text-red-600 dark:text-red-400";

function EquityChart({ points }: { points: Point[] }) {
  const { resolvedTheme } = useTheme();
  const box = useRef<HTMLDivElement>(null);
  const [view, setView] = useState<View>("net");
  const [hover, setHover] = useState<string | null>(null);
  useEffect(() => {
    let chart: IChartApi | null = null;
    let gone = false;
    (async () => {
      const lc = await import("lightweight-charts");
      if (gone || !box.current) return;
      const dark = resolvedTheme === "dark";
      const line = dark ? "rgba(255,255,255,0.08)" : "rgba(0,0,0,0.08)";
      chart = lc.createChart(box.current, {
        autoSize: true,
        layout: { background: { type: lc.ColorType.Solid, color: "transparent" }, textColor: dark ? "#9c9c9c" : "#666666" },
        grid: { vertLines: { visible: false }, horzLines: { color: line } },
        rightPriceScale: { borderColor: line },
        timeScale: { borderColor: line },
        handleScroll: false,
        handleScale: false,
      });
      const priceFormat = { type: "custom" as const, minMove: 1, formatter: rupees };
      if (view === "net") {
        chart
          .addSeries(lc.BaselineSeries, {
            baseValue: { type: "price", price: 0 },
            topLineColor: "#059669", topFillColor1: "rgba(5,150,105,0.25)", topFillColor2: "rgba(5,150,105,0.03)",
            bottomLineColor: "#dc2626", bottomFillColor1: "rgba(220,38,38,0.03)", bottomFillColor2: "rgba(220,38,38,0.25)",
            lineWidth: 2,
            priceFormat,
          })
          .setData(points.map((p) => ({ time: p.date, value: p.total })));
      } else {
        const plain = { type: "custom" as const, minMove: 1, formatter: (x: number) => rupees(x).replace("+", "") };
        chart.addSeries(lc.LineSeries, { color: "#059669", lineWidth: 2, priceFormat: plain })
          .setData(points.map((p) => ({ time: p.date, value: p.won })));
        chart.addSeries(lc.LineSeries, { color: "#dc2626", lineWidth: 2, lineStyle: lc.LineStyle.Dashed, priceFormat: plain })
          .setData(points.map((p) => ({ time: p.date, value: p.lost })));
      }
      chart.subscribeCrosshairMove((e) => setHover(typeof e.time === "string" ? e.time : null));
      chart.timeScale().fitContent();
    })();
    return () => {
      gone = true;
      chart?.remove();
    };
  }, [points, resolvedTheme, view]);

  const at = points.find((p) => p.date === hover) ?? points[points.length - 1];
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap gap-x-4 gap-y-1 text-sm">
          <span className="text-muted-foreground">Up to {shortDay(at.date)}</span>
          <span className="flex items-center gap-1.5">
            <span className="w-4 border-t-2 border-emerald-600" /> {at.wins} won, {rupees(at.won)}
          </span>
          <span className="flex items-center gap-1.5">
            <span className="w-4 border-t-2 border-dashed border-red-600" /> {at.losses} lost, {rupees(-at.lost)}
          </span>
          <span className={`font-medium ${tone(at.total)}`}>Net {rupees(at.total)}</span>
        </div>
        <div className="flex gap-1">
          {([["net", "Net total"], ["split", "Wins vs losses"]] as [View, string][]).map(([key, name]) => (
            <Button key={key} size="sm" variant={view === key ? "default" : "outline"} aria-pressed={view === key} onClick={() => setView(key)}>
              {name}
            </Button>
          ))}
        </div>
      </div>
      <div ref={box} className="h-56 w-full" role="img"
           aria-label={view === "net" ? "Net running total in rupees" : "Cumulative wins and cumulative losses in rupees"} />
    </div>
  );
}

function Tile({ name, value, note, color }: { name: string; value: string; note?: string; color?: string }) {
  return (
    <div className="rounded border p-2">
      <div className="text-xs text-muted-foreground">{name}</div>
      <div className={`text-lg font-semibold ${color ?? ""}`}>{value}</div>
      {note && <div className="text-xs text-muted-foreground">{note}</div>}
    </div>
  );
}

export function SystemPerformance() {
  const [data, setData] = useState<Performance | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [days, setDays] = useState<number | undefined>(undefined);
  const [picked, setPicked] = useState("all");

  useEffect(() => {
    let alive = true;
    getPerformance(days)
      .then((r) => {
        if (!alive) return;
        setData(r as Performance);
        setFailed(null);
      })
      .catch((e) => alive && setFailed(errorMessage(e, "Could not load the performance")));
    return () => {
      alive = false;
    };
  }, [days]);

  const book = data?.books.find((b) => b.key === picked) ?? data?.books[0];
  return (
    <Card>
      <CardHeader className="pb-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle className="flex items-center gap-2 text-base">
            <LineChart className="h-4 w-4" /> System performance
          </CardTitle>
          <div className="flex gap-1">
            {PERIODS.map((p) => (
              <Button key={p.label} size="sm" variant={p.days === days ? "default" : "outline"} aria-pressed={p.days === days}
                      onClick={() => setDays(p.days)}>
                {p.label}
              </Button>
            ))}
          </div>
        </div>
        <CardDescription className="text-xs">
          Closed paper trades you were alerted on. Research trades and your own trades are not included; a trade two strategies share counts once in the total.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {failed && <p className="text-sm text-red-600 dark:text-red-400">{failed}</p>}
        {!data && !failed && <p className="text-sm text-muted-foreground">Loading…</p>}
        {data && book && (
          <>
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-5">
              <Tile name={book.label} value={rupees(book.pnl)} note={`${signed(book.pnl_pct, 1)}% of capital`} color={tone(book.pnl)} />
              <Tile name="Closed trades" value={String(book.trades)} note={`${book.open} open`} />
              <Tile name="Win rate" value={book.win_rate === null ? "–" : `${book.win_rate.toFixed(0)}%`} note={`average ${signed(book.avg_r)}R`} />
              <Tile name="Profit factor" value={book.profit_factor === null ? "–" : book.profit_factor.toFixed(2)} note="above 1 makes money" />
              <Tile name="Largest drop" value={book.max_drawdown ? rupees(-book.max_drawdown) : "₹0"} note={`${book.max_drawdown_pct.toFixed(1)}% of capital`} />
            </div>
            {book.trades > 0 && !book.enough && (
              <p className="text-sm text-amber-700 dark:text-amber-400">
                Too early to judge: {book.trades} closed trades, at least {data.min_trades} needed.
              </p>
            )}
            {book.trades > 0 ? (
              <EquityChart points={book.curve} />
            ) : (
              <p className="text-sm text-muted-foreground">No closed trades in this period.</p>
            )}
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead className="text-xs text-muted-foreground">
                  <tr className="border-b text-right">
                    <th className="py-1 pr-3 text-left">Book (press for graph)</th>
                    <th className="py-1 pr-3">P&amp;L</th>
                    <th className="py-1 pr-3">Trades</th>
                    <th className="py-1 pr-3">Win %</th>
                    <th className="py-1 pr-3">Avg R</th>
                    <th className="py-1 pr-3">PF</th>
                    <th className="py-1">Largest drop</th>
                  </tr>
                </thead>
                <tbody>
                  {data.books.map((b) => (
                    <tr key={b.key} className={`border-b text-right last:border-0 ${b.key === book.key ? "bg-muted font-medium" : ""}`}>
                      <td className="py-1 pr-3 text-left">
                        <button type="button" className="hover:underline" aria-pressed={b.key === book.key} onClick={() => setPicked(b.key)}>
                          {b.label}
                        </button>
                      </td>
                      <td className={`py-1 pr-3 ${tone(b.pnl)}`}>{rupees(b.pnl)}</td>
                      <td className="py-1 pr-3">{b.trades}</td>
                      <td className="py-1 pr-3">{b.win_rate?.toFixed(0) ?? "–"}</td>
                      <td className="py-1 pr-3">{signed(b.avg_r)}</td>
                      <td className="py-1 pr-3">{b.profit_factor?.toFixed(2) ?? "–"}</td>
                      <td className="py-1">{b.max_drawdown ? rupees(-b.max_drawdown) : "₹0"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <details className="text-sm">
              <summary className="cursor-pointer font-medium">Months and last trades</summary>
              <div className="mt-2 grid gap-4 lg:grid-cols-2">
                <div className="overflow-x-auto">
                  <table className="w-full">
                    <caption className="pb-1 text-left text-xs text-muted-foreground">{book.label}, by month</caption>
                    <tbody>
                      {book.months.map((m) => (
                        <tr key={m.month} className="border-b last:border-0">
                          <td className="py-1 pr-3">{monthName(m.month)}</td>
                          <td className="py-1 pr-3 text-right">{m.trades} trades</td>
                          <td className={`py-1 text-right ${tone(m.pnl)}`}>{rupees(m.pnl)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <div className="overflow-x-auto">
                  <table className="w-full">
                    <caption className="pb-1 text-left text-xs text-muted-foreground">
                      Last trades, all books · <Link href="/journal" className="underline">Trade Journal</Link>
                    </caption>
                    <tbody>
                      {data.latest.map((t, i) => (
                        <tr key={`${t.symbol}-${t.exit}-${i}`} className="border-b last:border-0">
                          <td className="py-1 pr-3">{shortDay(t.exit)}</td>
                          <td className="py-1 pr-3">
                            {t.symbol}
                            <div className="text-xs text-muted-foreground">
                              {t.book} · {setupName(t.setup, t.direction)}
                            </div>
                          </td>
                          <td className="py-1 pr-3 text-right">{signed(t.r)}R</td>
                          <td className={`py-1 text-right ${tone(t.pnl)}`}>{rupees(t.pnl)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            </details>
            <p className="text-xs text-muted-foreground">
              Each trade counts on the day it closed. Option spreads and momentum are before costs. Open trades are in Today&apos;s P&amp;L.
            </p>
          </>
        )}
      </CardContent>
    </Card>
  );
}
