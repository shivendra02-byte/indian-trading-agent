// The arithmetic of the Trade History page (27 Dec 2026). Pure functions over closed trades.
// A trade counts on the day it closed; entry time is only used where a table says so.

export type Trade = {
  key: string; book: string; symbol: string; setup: string; direction: string;
  entry: string | null; exit: string;                    // "2026-12-01" or "2026-12-01T10:15:00"
  pnl: number; charges: number | null; r: number | null; reason: string | null;
  option: string | null; dte: number | null; after_costs: boolean;
};

export type Day = { day: string; pnl: number; trades: number; wins: number; losses: number; total: number };
export type Group = { key: string; rows: Trade[] };

export const DAY_NAMES = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
export const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
export const EARLY = 30;                                  // fewer trades than this = too early to judge

const sum = (xs: number[]) => xs.reduce((a, b) => a + b, 0);
const mean = (xs: number[]) => (xs.length ? sum(xs) / xs.length : null);
export const dayOf = (t: Trade) => t.exit.slice(0, 10);
export const weekday = (day: string) => new Date(`${day}T12:00:00`).getDay();

export const rupees = (x: number, sign = true) =>
  `${x < 0 ? "−" : sign && x > 0 ? "+" : ""}₹${Math.abs(Math.round(x)).toLocaleString("en-IN")}`;
export const shortRupees = (x: number) => {
  const a = Math.abs(x);
  const n = a >= 1e5 ? `${+(a / 1e5).toFixed(1)}L` : a >= 1e3 ? `${+(a / 1e3).toFixed(1)}k` : `${Math.round(a)}`;
  return `${x < 0 ? "−" : ""}₹${n}`;
};
export const longDay = (d: string) => `${Number(d.slice(8, 10))} ${MONTHS[Number(d.slice(5, 7)) - 1]} ${d.slice(0, 4)}`;
export const shortDay = (d: string) => `${Number(d.slice(8, 10))} ${MONTHS[Number(d.slice(5, 7)) - 1]}`;
export const monthName = (m: string) => `${MONTHS[Number(m.slice(5, 7)) - 1]} ${m.slice(0, 4)}`;

/** Minutes held, or null when a time is missing (a date alone says nothing about minutes). */
export function heldMinutes(t: Trade): number | null {
  if (!t.entry || t.entry.length <= 10 || t.exit.length <= 10) return null;
  const m = (new Date(t.exit).getTime() - new Date(t.entry).getTime()) / 60000;
  return Number.isFinite(m) && m >= 0 ? m : null;
}
export function heldDays(t: Trade): number | null {
  if (!t.entry) return null;
  return Math.max(0, Math.round((Date.parse(t.exit.slice(0, 10)) - Date.parse(t.entry.slice(0, 10))) / 86400000));
}
export function duration(minutes: number | null): string {
  if (minutes === null) return "–";
  const d = Math.floor(minutes / 1440), h = Math.floor((minutes % 1440) / 60), m = Math.round(minutes % 60);
  return d ? `${d}d ${h}h` : h ? `${h}h ${String(m).padStart(2, "0")}m` : `${m}m`;
}

export function byDay(rows: Trade[]): Day[] {
  const days = new Map<string, Day>();
  for (const t of rows) {
    const d = days.get(dayOf(t)) ?? { day: dayOf(t), pnl: 0, trades: 0, wins: 0, losses: 0, total: 0 };
    d.pnl += t.pnl;
    d.trades += 1;
    d.wins += t.pnl > 0 ? 1 : 0;
    d.losses += t.pnl < 0 ? 1 : 0;
    days.set(d.day, d);
  }
  let total = 0;
  return [...days.values()].sort((a, b) => a.day.localeCompare(b.day)).map((d) => ({ ...d, total: (total += d.pnl) }));
}

export function cumulative(rows: Trade[]): number[] {
  let total = 0;
  return rows.map((t) => (total += t.pnl));
}

export function groupBy(rows: Trade[], key: (t: Trade) => string | null, order?: string[]): Group[] {
  const groups = new Map<string, Trade[]>((order ?? []).map((k) => [k, []]));
  for (const t of rows) {
    const k = key(t);
    if (k !== null) groups.set(k, [...(groups.get(k) ?? []), t]);
  }
  return [...groups].filter(([, v]) => v.length).map(([k, v]) => ({ key: k, rows: v }));
}

function longest(flags: boolean[]): number {
  let best = 0, run = 0;
  for (const f of flags) best = Math.max(best, (run = f ? run + 1 : 0));
  return best;
}

export function stats(rows: Trade[]) {
  const wins = rows.filter((t) => t.pnl > 0), losses = rows.filter((t) => t.pnl < 0);
  const won = sum(wins.map((t) => t.pnl)), lost = -sum(losses.map((t) => t.pnl));
  const avgWin = mean(wins.map((t) => t.pnl)), avgLoss = mean(losses.map((t) => t.pnl));
  const days = byDay(rows);
  const curve = cumulative(rows);
  let peak = 0, peakAt = -1, drawdown = 0, trough = -1, from = -1;
  const under = curve.map((total, i) => {
    if (total >= peak) [peak, peakAt] = [total, i];
    if (peak - total > drawdown) [drawdown, trough, from] = [peak - total, i, peakAt];
    return total - peak;
  });
  const back = trough < 0 ? -1 : under.findIndex((x, i) => i > trough && x >= 0);
  const held = rows.map(heldMinutes).filter((x) => x !== null);
  const rs = rows.map((t) => t.r).filter((x) => x !== null);
  const winDays = days.filter((d) => d.pnl > 0).length, lossDays = days.filter((d) => d.pnl < 0).length;
  let streak = 0;                                          // + winning days in a row, − losing days
  for (let i = days.length - 1; i >= 0 && days[i].pnl && (!streak || streak > 0 === days[i].pnl > 0); i--) {
    streak += days[i].pnl > 0 ? 1 : -1;
  }
  const pnl = won - lost;
  const bestDays = [...days].sort((a, b) => b.pnl - a.pnl);
  return {
    trades: rows.length, wins: wins.length, losses: losses.length, won, lost, pnl,
    charges: sum(rows.map((t) => t.charges ?? 0)), avgWin, avgLoss,
    winRate: rows.length ? (100 * wins.length) / rows.length : null,
    profitFactor: lost ? won / lost : null,
    payoff: avgWin !== null && avgLoss ? avgWin / -avgLoss : null,
    expectancy: mean(rows.map((t) => t.pnl)), avgR: mean(rs),
    held: mean(held), days, winDays, lossDays, streak,
    dayWinRate: days.length ? (100 * winDays) / days.length : null,
    best: bestDays[0] ?? null, worst: bestDays[bestDays.length - 1] ?? null,
    largestWin: Math.max(0, ...wins.map((t) => t.pnl)), largestLoss: Math.min(0, ...losses.map((t) => t.pnl)),
    /** Share of the net profit made on the two best days; null when there is no profit to share. */
    topTwoShare: pnl > 0 && days.length > 2 ? (100 * sum(bestDays.slice(0, 2).map((d) => d.pnl))) / pnl : null,
    curve, under, drawdown, trough, peakAt: from, recovered: back,
    winRun: longest(rows.map((t) => t.pnl > 0)), lossRun: longest(rows.map((t) => t.pnl < 0)),
    winDayRun: longest(days.map((d) => d.pnl > 0)), lossDayRun: longest(days.map((d) => d.pnl < 0)),
  };
}
export type Stats = ReturnType<typeof stats>;

const minuteOfDay = (t: Trade) =>
  t.entry && t.entry.length > 10 ? Number(t.entry.slice(11, 13)) * 60 + Number(t.entry.slice(14, 16)) : null;

export const SESSIONS = ["Open · to 10:30", "Mid-day · 10:30–13:30", "Close · 13:30–15:30", "Evening · after 15:30 (MCX)"];
export function sessionOf(t: Trade): string | null {
  const m = minuteOfDay(t);
  return m === null ? null : SESSIONS[m < 630 ? 0 : m < 810 ? 1 : m < 930 ? 2 : 3];
}
export function entryHour(t: Trade): string | null {
  const m = minuteOfDay(t);
  if (m === null) return null;
  const h = Math.floor(m / 60);
  return `${String(h).padStart(2, "0")}:00–${String(h).padStart(2, "0")}:59`;
}

export const DTE_ORDER = ["0 DTE", "1 DTE", "2–3 DTE", "4–7 DTE", "8–14 DTE", "15–21 DTE", "22+ DTE"];
export function dteBucket(t: Trade): string | null {
  const d = t.dte;
  if (d === null || d < 0) return null;
  return DTE_ORDER[d <= 1 ? d : d <= 3 ? 2 : d <= 7 ? 3 : d <= 14 ? 4 : d <= 21 ? 5 : 6];
}

export const HOLD_ORDER = ["Under 1h", "1–3h", "Over 3h, same day", "Same day (time not known)", "1–2 days", "3–7 days", "Over a week"];
export function holdBucket(t: Trade): string | null {
  const d = heldDays(t);
  if (d === null) return null;
  if (d > 0) return HOLD_ORDER[d <= 2 ? 4 : d <= 7 ? 5 : 6];
  const m = heldMinutes(t);
  return HOLD_ORDER[m === null ? 3 : m < 60 ? 0 : m < 180 ? 1 : 2];
}

/** "First trade of the day", "Second", "Third and later", by entry; only trades with an entry time. */
export const NTH_ORDER = ["First trade of the day", "Second trade", "Third and later"];
export function nthOfDay(rows: Trade[]): Group[] {
  const seen = new Map<string, number>();
  const rank = new Map<string, string>();
  for (const t of rows.filter((x) => minuteOfDay(x) !== null).sort((a, b) => (a.entry ?? "").localeCompare(b.entry ?? ""))) {
    const day = (t.entry ?? "").slice(0, 10), n = seen.get(day) ?? 0;
    seen.set(day, n + 1);
    rank.set(t.key, NTH_ORDER[Math.min(n, 2)]);
  }
  return groupBy(rows, (t) => rank.get(t.key) ?? null, NTH_ORDER);
}

export function toCsv(rows: Trade[]): string {
  const cols: (keyof Trade)[] = ["exit", "entry", "book", "symbol", "setup", "direction", "option", "dte", "pnl", "charges", "after_costs", "r", "reason"];
  const cell = (x: unknown) => {
    const s = String(x ?? "");
    const safe = typeof x === "string" && /^[=+\-@]/.test(s) ? `'${s}` : s;      // never a spreadsheet formula
    return /[",\n]/.test(safe) ? `"${safe.replace(/"/g, '""')}"` : safe;
  };
  return [cols.join(","), ...rows.map((t) => cols.map((c) => cell(t[c])).join(","))].join("\n");
}
