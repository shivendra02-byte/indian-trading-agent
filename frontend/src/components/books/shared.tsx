// Shared bits of the Strategy from Books section (28 Dec 2026).

export type BookStats = {
  n: number;
  win_rate?: number | null;
  avg_r?: number | null;
  total_r?: number | null;
  profit_factor?: number | null;
  max_drawdown_r?: number | null;
  pnl_rupees?: number | null;
};
export type BookStrategy = {
  key: string;
  label: string;
  kind: "stocks" | "options";
  enabled: boolean;
  off_since: string | null;
  live: string | null;          // the day it went live, null = research
  book: string;
  rules: string;
  record: BookStats;
  open: number;
  waiting: number;
  state: { last_day?: string | null; last_run?: string | null; result?: { status?: string; reason?: string; new?: number; signals?: number; why?: Record<string, string> } };
};

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
export const shortDay = (d: string | null | undefined) => (d ? `${Number(d.slice(8, 10))} ${MONTHS[Number(d.slice(5, 7)) - 1]}` : "–");
export const inr = (x: number) => x.toLocaleString("en-IN", { maximumFractionDigits: 2 });
export const money = (x: number | null | undefined) =>
  x === null || x === undefined ? "–" : `${x < 0 ? "−" : x > 0 ? "+" : ""}₹${Math.abs(Math.round(x)).toLocaleString("en-IN")}`;
export const r = (x: number | null | undefined, digits = 3) =>
  x === null || x === undefined ? "–" : `${x > 0 ? "+" : x < 0 ? "−" : ""}${Math.abs(x).toFixed(digits)}R`;
export const tone = (x: number | null | undefined) =>
  !x ? "" : x > 0 ? "text-emerald-600 dark:text-emerald-400" : "text-red-600 dark:text-red-400";

const REASONS: Record<string, string> = {
  stop: "stop hit", target: "target hit", time_stop: "time limit", take_profit: "profit target hit", day_before_expiry: "day before expiry",
  breakeven_stop: "stop at entry price", trailing_stop: "trailing stop", trail_stop: "trailing stop",
};
export const reason = (x: string | null | undefined) => (x ? REASONS[x] ?? x.replaceAll("_", " ") : "");

export function StatRows({ rows }: { rows: [string, BookStats | undefined][] }) {
  const shown = rows.filter((x): x is [string, BookStats] => !!x[1]?.n);
  if (!shown.length) return <p className="text-sm text-muted-foreground">No closed trades.</p>;
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead className="text-xs text-muted-foreground">
          <tr className="border-b text-right">
            <th className="py-1 pr-3 text-left font-medium" />
            <th className="py-1 pr-3 font-medium">Trades</th>
            <th className="py-1 pr-3 font-medium">Avg R</th>
            <th className="py-1 pr-3 font-medium">Total R</th>
            <th className="py-1 pr-3 font-medium">Won</th>
            <th className="py-1 pr-3 font-medium">Profit factor</th>
            <th className="py-1 font-medium">Biggest drop</th>
          </tr>
        </thead>
        <tbody>
          {shown.map(([name, s]) => (
            <tr key={name} className="border-b text-right last:border-0">
              <td className="min-w-32 !whitespace-normal py-1 pr-3 text-left">{name}</td>
              <td className="py-1 pr-3">{s.n}</td>
              <td className={`py-1 pr-3 ${tone(s.avg_r)}`}>{r(s.avg_r)}</td>
              <td className={`py-1 pr-3 ${tone(s.total_r)}`}>{r(s.total_r, 1)}</td>
              <td className="py-1 pr-3">{Math.round(s.win_rate ?? 0)}%</td>
              <td className="py-1 pr-3">{s.profit_factor?.toFixed(2) ?? "–"}</td>
              <td className="py-1">{s.max_drawdown_r?.toFixed(1) ?? "–"}R</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
