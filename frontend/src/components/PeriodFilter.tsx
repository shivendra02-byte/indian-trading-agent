"use client";

// Period filter shared by the Trade Journal and Rule Backtest pages (asked 2 Dec 2026): this week
// (default), this month, one day, one month, or everything. The choice is remembered per page in
// localStorage (a light per-browser convenience; reads and writes may fail and are ignored).

export type PeriodKind = "week" | "month" | "day" | "month_pick" | "all";
export type Period = { kind: PeriodKind; day: string; month: string };
export type Range = { from?: string; to?: string };

const pad = (n: number) => String(n).padStart(2, "0");
const iso = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;

/** Inclusive date range (YYYY-MM-DD, local time) for a period; {} = everything. Call from handlers,
 *  effects or state initialisers, not during render (it reads the clock). */
export function periodRange(p: Period, now: Date = new Date()): Range {
  if (p.kind === "all") return {};
  if (p.kind === "week") {
    const monday = new Date(now);
    monday.setDate(now.getDate() - ((now.getDay() + 6) % 7));   // Monday = start of the week
    return { from: iso(monday), to: iso(now) };
  }
  if (p.kind === "month") return { from: `${iso(now).slice(0, 7)}-01`, to: iso(now) };
  if (p.kind === "day") return p.day ? { from: p.day, to: p.day } : {};
  if (!p.month) return {};
  const [y, m] = p.month.split("-").map(Number);
  const last = new Date(y, m, 0).getDate();                       // day 0 of next month = last day of this one
  return { from: `${p.month}-01`, to: `${p.month}-${pad(last)}` };
}

export function describeRange(r: Range): string {
  if (!r.from && !r.to) return "all dates";
  return r.from === r.to ? r.from ?? "" : `${r.from} → ${r.to}`;
}

export const DEFAULT_PERIOD: Period = { kind: "week", day: "", month: "" };

/** The period last chosen on this page, or "this week". Call from an effect (reads localStorage). */
export function loadPeriod(key: string): Period {
  try {
    const raw = window.localStorage.getItem(key);
    return raw ? { ...DEFAULT_PERIOD, ...(JSON.parse(raw) as Partial<Period>) } : DEFAULT_PERIOD;
  } catch {
    return DEFAULT_PERIOD;
  }
}

export function savePeriod(key: string, p: Period): void {
  try {
    window.localStorage.setItem(key, JSON.stringify(p));
  } catch {
    // storage unavailable (private mode etc.): the choice just isn't remembered
  }
}

const LABELS: Record<PeriodKind, string> = {
  week: "This week", month: "This month", day: "Pick a day", month_pick: "Pick a month", all: "All",
};

export function PeriodFilter({ value, onChange }: { value: Period; onChange: (p: Period) => void }) {
  const input = "rounded-md border bg-background px-2 py-1 text-xs";
  return (
    <div className="flex flex-wrap items-center gap-1">
      <select
        aria-label="Period"
        className={input}
        value={value.kind}
        onChange={(e) => onChange({ ...value, kind: e.target.value as PeriodKind })}
      >
        {(Object.keys(LABELS) as PeriodKind[]).map((k) => <option key={k} value={k}>{LABELS[k]}</option>)}
      </select>
      {value.kind === "day" && (
        <input type="date" aria-label="Day" className={input} value={value.day}
          onChange={(e) => onChange({ ...value, day: e.target.value })} />
      )}
      {value.kind === "month_pick" && (
        <input type="month" aria-label="Month" className={input} value={value.month}
          onChange={(e) => onChange({ ...value, month: e.target.value })} />
      )}
    </div>
  );
}
