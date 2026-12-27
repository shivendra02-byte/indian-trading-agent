"use client";

import type { ReactNode } from "react";
import { DAY_NAMES, MONTHS, longDay, rupees, shortRupees, stats, type Day, type Group } from "@/lib/tradeStats";

export const tone = (x: number | null | undefined) => (!x ? "" : x > 0 ? "text-profit" : "text-loss");

export function Panel({ title, sub, chip, children, className = "" }: {
  title: string; sub?: string; chip?: string; children: ReactNode; className?: string;
}) {
  return (
    <section className={`min-w-0 rounded-xl bg-card p-4 shadow-sm ring-1 ring-border ${className}`}>
      <div className="mb-3 flex items-start justify-between gap-3">
        <div>
          <h2 className="text-[15px] font-semibold">{title}</h2>
          {sub && <p className="text-xs text-muted-foreground">{sub}</p>}
        </div>
        {chip && <span className="shrink-0 rounded-md bg-brand-soft px-2 py-1 text-[11px] font-semibold text-brand">{chip}</span>}
      </div>
      {children}
    </section>
  );
}

export function Stat({ name, value, note, color = "" }: { name: string; value: ReactNode; note?: ReactNode; color?: string }) {
  return (
    <div className="min-w-0 rounded-xl bg-card p-4 shadow-sm ring-1 ring-border">
      <div className="text-xs font-medium text-muted-foreground">{name}</div>
      <div className={`mt-2 text-xl font-bold tabular-nums ${color}`}>{value}</div>
      {note && <div className="mt-1.5 text-xs text-muted-foreground">{note}</div>}
    </div>
  );
}

export const Empty = ({ children }: { children: ReactNode }) => (
  <p className="py-8 text-center text-sm text-muted-foreground">{children}</p>
);

/** One row per group: trades, W / L, win %, average and net. */
export function GroupTable({ head, groups, extra }: {
  head: string; groups: Group[]; extra?: { name: string; cell: (g: Group) => ReactNode }[];
}) {
  if (!groups.length) return <Empty>Nothing to show for these trades.</Empty>;
  return (
    <table className="w-full text-[13px] tabular-nums">
      <thead>
        <tr className="border-b text-[11px] text-muted-foreground">
          <th className="py-2 pr-3 text-left font-semibold">{head}</th>
          {["Trades", "W / L", "Win %", ...(extra ?? []).map((e) => e.name), "Avg / trade", "Net P&L"].map((h) => (
            <th key={h} className="whitespace-nowrap py-2 pl-3 text-right font-semibold">{h}</th>
          ))}
        </tr>
      </thead>
      <tbody>
        {groups.map((g) => {
          const s = stats(g.rows);
          return (
            <tr key={g.key} className="border-b last:border-0">
              <td className="py-2.5 pr-3 font-semibold">{g.key}</td>
              <td className="pl-3 text-right">{s.trades}</td>
              <td className="whitespace-nowrap pl-3 text-right">{s.wins} W / {s.losses} L</td>
              <td className="pl-3 text-right">{s.winRate?.toFixed(1)}%</td>
              {(extra ?? []).map((e) => <td key={e.name} className="whitespace-nowrap pl-3 text-right">{e.cell(g)}</td>)}
              <td className={`pl-3 text-right ${tone(s.expectancy)}`}>{rupees(s.expectancy ?? 0)}</td>
              <td className={`pl-3 text-right font-medium ${tone(s.pnl)}`}>{rupees(s.pnl)}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

/** Green / red shade of a day: darker = larger, against the biggest day shown. */
export function shade(pnl: number, max: number): string {
  const pct = Math.round(22 + 68 * Math.min(1, Math.abs(pnl) / (max || 1)));
  return pnl ? `color-mix(in oklab, var(${pnl > 0 ? "--profit" : "--loss"}) ${pct}%, var(--card))` : "var(--muted)";
}

const describe = (d: Day) => `${longDay(d.day)}: ${rupees(d.pnl)}, ${d.trades} trade${d.trades === 1 ? "" : "s"}, ${d.wins} W / ${d.losses} L`;
const iso = (y: number, m: number, d: number) => `${y}-${String(m + 1).padStart(2, "0")}-${String(d).padStart(2, "0")}`;

export function MonthGrid({ month, days, max, big = false, picked, onPick }: {
  month: string; days: Map<string, Day>; max: number; big?: boolean; picked?: string | null; onPick: (day: string) => void;
}) {
  const [y, m] = [Number(month.slice(0, 4)), Number(month.slice(5, 7)) - 1];
  const first = new Date(y, m, 1).getDay(), count = new Date(y, m + 1, 0).getDate();
  return (
    <div className="grid grid-cols-7 gap-1 text-center">
      {DAY_NAMES.map((d) => <div key={d} className="pb-1 text-[10px] text-muted-foreground">{d}</div>)}
      {Array.from({ length: first }, (_, i) => <div key={`b${i}`} />)}
      {Array.from({ length: count }, (_, i) => {
        const key = iso(y, m, i + 1), d = days.get(key);
        const box = `${big ? "h-14" : "h-7"} flex w-full flex-col items-center justify-center rounded-md text-[11px]`;
        if (!d) return <div key={key} className={`${box} bg-muted text-muted-foreground`}>{i + 1}</div>;
        const strong = Math.abs(d.pnl) / (max || 1) > 0.7;
        return (
          <button key={key} type="button" onClick={() => onPick(key)} title={describe(d)} aria-label={describe(d)} aria-pressed={picked === key}
                  className={`${box} font-semibold ${strong ? "text-white" : "text-foreground"} ${picked === key ? "ring-2 ring-brand" : ""}`}
                  style={{ background: shade(d.pnl, max) }}>
            {i + 1}
            {big && <span className="text-[10px] font-medium">{shortRupees(d.pnl)}</span>}
          </button>
        );
      })}
    </div>
  );
}

/** Weeks across, Monday to Friday down (Saturday only when a trade closed on one). */
export function Tracker({ days, picked, onPick }: { days: Day[]; picked: string | null; onPick: (day: string) => void }) {
  const WEEKS = 9;
  const known = new Map(days.map((d) => [d.day, d]));
  const last = new Date(`${days[days.length - 1].day}T12:00:00`);
  last.setDate(last.getDate() - ((last.getDay() + 6) % 7) - 7 * (WEEKS - 1));       // Monday of the first week shown
  const weeks = Array.from({ length: WEEKS }, (_, w) => Array.from({ length: 6 }, (_, d) => {
    const x = new Date(last);
    x.setDate(last.getDate() + w * 7 + d);
    return iso(x.getFullYear(), x.getMonth(), x.getDate());
  }));
  const shown = weeks.flat().map((k) => known.get(k)).filter((d) => d !== undefined);
  const max = Math.max(...shown.map((d) => Math.abs(d.pnl)), 1);
  const rows = weeks.some((w) => known.has(w[5])) ? 6 : 5;
  const info = picked ? known.get(picked) : undefined;
  return (
    <div>
      <div className="grid gap-1.5" style={{ gridTemplateColumns: `2rem repeat(${WEEKS}, minmax(0, 1fr))` }}>
        <span />
        {weeks.map((w, i) => (
          <span key={w[0]} className="text-[11px] text-muted-foreground">
            {i === 0 || w[0].slice(5, 7) !== weeks[i - 1][0].slice(5, 7) ? MONTHS[Number(w[0].slice(5, 7)) - 1] : ""}
          </span>
        ))}
        {Array.from({ length: rows }, (_, r) => [
          <span key={`l${r}`} className="self-center text-[11px] text-muted-foreground">{DAY_NAMES[r + 1]}</span>,
          ...weeks.map((w) => {
            const d = known.get(w[r]);
            return d ? (
              <button key={w[r]} type="button" onClick={() => onPick(w[r])} onMouseEnter={() => onPick(w[r])} aria-label={describe(d)} aria-pressed={picked === w[r]}
                      className={`h-6 rounded-md ${picked === w[r] ? "ring-2 ring-brand" : ""}`} style={{ background: shade(d.pnl, max) }} />
            ) : <span key={w[r]} className="h-6 rounded-md bg-muted" />;
          }),
        ])}
      </div>
      <div className="mt-3 min-h-10 rounded-lg bg-muted px-3 py-2 text-xs">
        {info ? <DayLine d={info} /> : <span className="text-muted-foreground">Tap a day to see it. Darker = larger P&L.</span>}
      </div>
    </div>
  );
}

export const DayLine = ({ d }: { d: Day }) => (
  <span className="flex flex-wrap justify-between gap-x-3">
    <span className="font-semibold">{longDay(d.day)}</span>
    <span className={`font-semibold ${tone(d.pnl)}`}>{rupees(d.pnl)}</span>
    <span className="text-muted-foreground">{d.trades} closed · {d.wins} W / {d.losses} L</span>
  </span>
);
