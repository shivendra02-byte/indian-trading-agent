"use client";

import { useState } from "react";
import { ChevronLeft, ChevronRight } from "lucide-react";
import { setupName } from "@/lib/utils";
import {
  DAY_NAMES, DTE_ORDER, HOLD_ORDER, MONTHS, SESSIONS, byDay, dayOf, dteBucket, duration, entryHour, groupBy, heldMinutes,
  holdBucket, longDay, monthName, nthOfDay, rupees, sessionOf, shortDay, stats, weekday, type Group, type Stats, type Trade,
} from "@/lib/tradeStats";
import { BarChart, LineChart, Ring, type Bar } from "./charts";
import { DayLine, Empty, GroupTable, MonthGrid, Panel, Stat, Tracker, tone } from "./parts";

type Props = { rows: Trade[]; s: Stats };

const setupOf = (t: Trade) => setupName(t.setup, t.direction);
const byNet = (g: Group[]) => [...g].sort((a, b) => stats(b.rows).pnl - stats(a.rows).pnl);
const netBars = (g: Group[], short = (k: string) => k): Bar[] =>
  g.map((x) => ({ key: short(x.key), note: `${x.rows.length} trade${x.rows.length === 1 ? "" : "s"}`, values: [{ name: "net", value: stats(x.rows).pnl }] }));
const num = (x: number | null, digits = 2) => (x === null ? "–" : x.toFixed(digits));
const two = "grid gap-4 lg:grid-cols-2";
const pill = (on: boolean) => `rounded-full px-3.5 py-1.5 text-[13px] font-medium ${on ? "bg-primary text-primary-foreground" : "bg-card ring-1 ring-border"}`;

// --- Overview ----------------------------------------------------------------------------------

export function Overview({ rows, s }: Props) {
  const [day, setDay] = useState<string | null>(null);
  const books = byNet(groupBy(rows, (t) => t.book));
  const top = Math.max(...books.map((b) => Math.abs(stats(b.rows).pnl)), 1);
  const share = s.avgWin && s.avgLoss ? (100 * s.avgWin) / (s.avgWin - s.avgLoss) : 50;
  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-7">
        <Stat name="Net P&L" value={rupees(s.pnl)} color={tone(s.pnl)} note={s.charges > 0 ? `Charges counted ${rupees(s.charges, false)}` : undefined} />
        <Stat name="Profit factor" value={num(s.profitFactor)} note="Total won ÷ total lost" />
        <div className="rounded-xl bg-card p-4 text-center shadow-sm ring-1 ring-border">
          <div className="mb-2 text-xs font-medium text-muted-foreground">Trade win %</div>
          <Ring pct={s.winRate} color="var(--brand)" />
          <div className="mt-1.5 text-xs"><span className="text-profit">{s.wins} won</span> · <span className="text-loss">{s.losses} lost</span></div>
        </div>
        <div className="rounded-xl bg-card p-4 text-center shadow-sm ring-1 ring-border">
          <div className="mb-2 text-xs font-medium text-muted-foreground">Day win %</div>
          <Ring pct={s.dayWinRate} color="var(--profit)" />
          <div className="mt-1.5 text-xs"><span className="text-profit">{s.winDays} days</span> · <span className="text-loss">{s.lossDays} days</span></div>
        </div>
        <Stat name="Current streak" color={tone(s.streak)} value={`${Math.abs(s.streak)} day${Math.abs(s.streak) === 1 ? "" : "s"}`}
              note={s.streak > 0 ? "winning days in a row" : s.streak < 0 ? "losing days in a row" : "last day ended flat"} />
        <Stat name="Trades" value={s.trades} note={`closed on ${s.days.length} days`} />
        <div className="col-span-2 rounded-xl bg-card p-4 shadow-sm ring-1 ring-border xl:col-span-1">
          <div className="text-xs font-medium text-muted-foreground">Avg win ÷ avg loss</div>
          <div className="mt-2 text-xl font-bold">{num(s.payoff)}</div>
          <div className="mt-3 flex h-1.5 overflow-hidden rounded-full"><span className="bg-profit" style={{ width: `${share}%` }} /><span className="flex-1 bg-loss" /></div>
          <div className="mt-2 flex justify-between text-xs"><span className="text-profit">{rupees(s.avgWin ?? 0)}</span><span className="text-loss">{rupees(s.avgLoss ?? 0)}</span></div>
        </div>
      </div>
      <div className="grid gap-4 lg:grid-cols-2 xl:grid-cols-[1fr_1.15fr_1fr]">
        <Panel title="Net P&L by strategy" chip={`${books.length}`}>
          <div className="space-y-4">
            {books.map((b) => {
              const g = stats(b.rows);
              return (
                <div key={b.key}>
                  <div className="flex justify-between gap-3 text-[13px] font-semibold"><span>{b.key}</span><span className={tone(g.pnl)}>{rupees(g.pnl)}</span></div>
                  <div className="my-1.5 h-2 overflow-hidden rounded-full bg-muted">
                    <div className={`h-full rounded-full ${g.pnl < 0 ? "bg-loss" : "bg-profit"}`} style={{ width: `${(100 * Math.abs(g.pnl)) / top}%` }} />
                  </div>
                  <div className="text-[11px] text-muted-foreground">{g.trades} trades · {g.wins} won · {g.winRate?.toFixed(0)}%</div>
                </div>
              );
            })}
          </div>
          <div className="mt-4 flex justify-between border-t pt-3">
            <div><div className="text-xs text-muted-foreground">Total net P&L</div><div className={`text-lg font-bold ${tone(s.pnl)}`}>{rupees(s.pnl)}</div></div>
            <div className="text-right"><div className="text-xs text-muted-foreground">Max drawdown</div><div className={`text-lg font-bold ${tone(-s.drawdown)}`}>{rupees(-s.drawdown)}</div></div>
          </div>
        </Panel>
        <Panel title="Daily net cumulative P&L" chip={`${shortDay(s.days[0].day)} – ${shortDay(s.days[s.days.length - 1].day)}`}>
          <LineChart area dots height={330} label="Running total of net P&L at each day's close" labels={s.days.map((d) => shortDay(d.day))}
                     series={[{ name: "net", color: "var(--brand)", values: s.days.map((d) => d.total) }]}
                     tip={(i) => (
                       <div className="space-y-1">
                         <div className="font-semibold">{longDay(s.days[i].day)}</div>
                         <Line name="Running total" value={s.days[i].total} />
                         <Line name="Day" value={s.days[i].pnl} />
                         <div className="flex justify-between"><span className="text-muted-foreground">Trades</span><span className="font-semibold">{s.days[i].trades} · {s.days[i].wins} W / {s.days[i].losses} L</span></div>
                       </div>
                     )} />
        </Panel>
        <Panel title="Progress tracker" chip="Last 9 weeks" className="lg:col-span-2 xl:col-span-1">
          <Tracker days={s.days} picked={day} onPick={setDay} />
          <div className="mt-4 border-t pt-3">
            <div className="text-xs text-muted-foreground">Winning days</div>
            <div className="flex items-center gap-4">
              <span className="whitespace-nowrap text-lg font-bold">{s.winDays} / {s.days.length}</span>
              <span className="h-2 flex-1 overflow-hidden rounded-full bg-muted"><span className="block h-full rounded-full bg-brand" style={{ width: `${s.dayWinRate ?? 0}%` }} /></span>
            </div>
          </div>
        </Panel>
      </div>
      <div className={two}>
        <Panel title="Daily net P&L" chip="Last 20 days">
          <BarChart label="Net P&L of each day" minSlot={42} newest bars={s.days.slice(-20).map((d) => ({ key: shortDay(d.day), note: `${d.trades} tr`, values: [{ name: "net", value: d.pnl }] }))} />
        </Panel>
        <MonthPanel key={s.days[s.days.length - 1].day} s={s} />
      </div>
    </div>
  );
}

const Line = ({ name, value }: { name: string; value: number }) => (
  <div className="flex justify-between"><span className="text-muted-foreground">{name}</span><span className={`font-semibold ${tone(value)}`}>{rupees(value)}</span></div>
);

const shiftMonth = (m: string, by: number) => {
  const d = new Date(Number(m.slice(0, 4)), Number(m.slice(5, 7)) - 1 + by, 1);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
};

function MonthPanel({ s }: { s: Stats }) {
  const lastMonth = s.days[s.days.length - 1].day.slice(0, 7), firstMonth = s.days[0].day.slice(0, 7);
  const [month, setMonth] = useState(lastMonth);
  const [day, setDay] = useState<string | null>(null);
  const inMonth = s.days.filter((d) => d.day.startsWith(month));
  const info = inMonth.find((d) => d.day === day);
  const net = inMonth.reduce((a, d) => a + d.pnl, 0);
  const step = "rounded-md p-1.5 ring-1 ring-border disabled:opacity-40";
  return (
    <section className="min-w-0 rounded-xl bg-card p-4 shadow-sm ring-1 ring-border">
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <button type="button" aria-label="Previous month" className={step} disabled={month <= firstMonth} onClick={() => setMonth(shiftMonth(month, -1))}><ChevronLeft className="h-4 w-4" /></button>
        <h2 className="text-[15px] font-semibold">{monthName(month)}</h2>
        <button type="button" aria-label="Next month" className={step} disabled={month >= lastMonth} onClick={() => setMonth(shiftMonth(month, 1))}><ChevronRight className="h-4 w-4" /></button>
        <span className="ml-auto text-xs text-muted-foreground"><b className={tone(net)}>{rupees(net)}</b> · {inMonth.length} days</span>
      </div>
      <MonthGrid big month={month} days={new Map(inMonth.map((d) => [d.day, d]))} max={Math.max(...inMonth.map((d) => Math.abs(d.pnl)), 1)} picked={day} onPick={setDay} />
      {info && <div className="mt-3 rounded-lg bg-muted px-3 py-2 text-xs"><DayLine d={info} /></div>}
    </section>
  );
}

// --- Detailed ----------------------------------------------------------------------------------

export function Detailed({ rows }: Props) {
  const [view, setView] = useState<"days" | "symbols" | "duration">("days");
  const weekdays = groupBy(rows, (t) => DAY_NAMES[weekday(dayOf(t))], ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]);
  const hours = groupBy(rows, entryHour).sort((a, b) => a.key.localeCompare(b.key));
  const symbols = byNet(groupBy(rows, (t) => t.symbol));
  const setups = byNet(groupBy(rows, setupOf));
  const held = groupBy(rows, holdBucket, HOLD_ORDER);
  const timed = rows.filter((t) => entryHour(t)).length;
  const winLoss = [{ name: "Avg win", cell: (g: Group) => <span className="text-profit">{rupees(stats(g.rows).avgWin ?? 0)}</span> },
                   { name: "Avg loss", cell: (g: Group) => <span className="text-loss">{rupees(stats(g.rows).avgLoss ?? 0)}</span> }];
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap gap-2">
        {([["days", "Days & times"], ["symbols", "Symbols & setups"], ["duration", "Duration"]] as const).map(([k, name]) => (
          <button key={k} type="button" aria-pressed={view === k} className={pill(view === k)} onClick={() => setView(k)}>{name}</button>
        ))}
      </div>
      {view === "days" && (
        <div className={two}>
          <Panel title="Net P&L by day of week" sub="The day each trade closed"><BarChart label="Net P&L by weekday" bars={netBars(weekdays)} /></Panel>
          <Panel title="Day of week summary"><GroupTable head="Day" groups={weekdays} extra={winLoss} /></Panel>
          <Panel title="Net P&L by entry time" sub={`${timed} of ${rows.length} trades have an entry time`}>
            {hours.length ? <BarChart label="Net P&L by entry hour" bars={netBars(hours, (k) => k.slice(0, 5))} /> : <Empty>These trades only have an entry date.</Empty>}
          </Panel>
          <Panel title="Entry time summary"><GroupTable head="Entry time" groups={hours} /></Panel>
        </div>
      )}
      {view === "symbols" && (
        <div className={two}>
          <Panel title="By symbol" chip={`${symbols.length}`}><div className="max-h-[32rem] overflow-y-auto"><GroupTable head="Symbol" groups={symbols} /></div></Panel>
          <Panel title="By setup" chip={`${setups.length}`}><GroupTable head="Setup" groups={setups} /></Panel>
        </div>
      )}
      {view === "duration" && (
        <div className={two}>
          <Panel title="Net P&L by time held" sub="From the fill to the exit"><BarChart label="Net P&L by time held" bars={netBars(held, (k) => k.replace(/ \(.*|, same day/, ""))} /></Panel>
          <Panel title="Time held summary"><GroupTable head="Held" groups={held} /></Panel>
        </div>
      )}
    </div>
  );
}

// --- Options -----------------------------------------------------------------------------------

export function Options({ rows }: Props) {
  const opts = rows.filter((t) => t.option);
  if (!opts.length) return <Panel title="Options"><Empty>No option trades closed in this selection. Option spreads are in the Live book, option buying in Shadow.</Empty></Panel>;
  const name = (t: Trade) => (t.option === "CE" ? "CALL (CE)" : t.option === "PE" ? "PUT (PE)" : t.setup.charAt(0).toUpperCase() + t.setup.slice(1).replace(/_/g, " "));
  const kinds = byNet(groupBy(opts, name));
  const dte = groupBy(opts, dteBucket, DTE_ORDER);
  const symbols = groupBy(opts, (t) => t.symbol);
  const colors = ["var(--brand)", "var(--put)", "var(--profit)", "#f59e0b", "#0ea5e9", "#a16207"];
  return (
    <div className="space-y-4">
      <div className={kinds.length === 3 ? "grid gap-4 lg:grid-cols-3" : two}>
        {kinds.map((k) => {
          const g = stats(k.rows);
          return (
            <section key={k.key} className="rounded-xl bg-card p-4 shadow-sm ring-1 ring-border">
              <div className="text-[13px] font-medium text-muted-foreground">{k.key} · {g.trades} trades · {((100 * g.trades) / opts.length).toFixed(1)}% of trades</div>
              <div className={`my-2 text-2xl font-bold ${tone(g.pnl)}`}>{rupees(g.pnl)}</div>
              <dl className="grid grid-cols-3 gap-3 border-t pt-3 text-[13px]">
                {([["Win rate", `${g.winRate?.toFixed(1)}%`], ["Avg win", rupees(g.avgWin ?? 0)], ["Avg loss", rupees(g.avgLoss ?? 0)],
                   ["Profit factor", num(g.profitFactor)], ["Avg R", num(g.avgR)]] as const).map(([n, v]) => (
                  <div key={n}><dt className="text-[11px] text-muted-foreground">{n}</dt><dd className="font-semibold">{v}</dd></div>
                ))}
              </dl>
            </section>
          );
        })}
      </div>
      <div className={two}>
        <Panel title="Net P&L by index" chip="Side by side">
          <BarChart label="Net P&L by index and option type" bars={symbols.map((g) => ({
            key: g.key, note: `${g.rows.length} trades`,
            values: kinds.map((k, i) => ({ name: k.key, color: kinds.length > 1 ? colors[i % colors.length] : undefined, value: stats(g.rows.filter((t) => name(t) === k.key)).pnl })),
          }))} />
          {kinds.length > 1 && (
            <div className="mb-3 flex flex-wrap gap-x-4 gap-y-1 text-xs">
              {kinds.map((k, i) => <span key={k.key} className="flex items-center gap-1.5"><span className="h-2.5 w-2.5 rounded-sm" style={{ background: colors[i % colors.length] }} />{k.key}</span>)}
            </div>
          )}
          <GroupTable head="Index" groups={symbols} />
        </Panel>
        <Panel title="Days to expiry (DTE)" sub="Calendar days from entry to the contract's expiry">
          <BarChart label="Net P&L by days to expiry" bars={netBars(dte)} />
          <GroupTable head="DTE at entry" groups={dte} />
        </Panel>
      </div>
    </div>
  );
}

// --- Risk --------------------------------------------------------------------------------------

export function Risk({ rows, s }: Props) {
  const at = (i: number) => (i >= 0 ? `trade #${i + 1} · ${longDay(dayOf(rows[i]))}` : "the start");
  const now = s.under[s.under.length - 1] ?? 0;
  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 md:grid-cols-3 2xl:grid-cols-6">
        <Stat name="Max drawdown" value={rupees(-s.drawdown)} color={tone(-s.drawdown)} note={s.trough >= 0 ? at(s.trough) : "none yet"} />
        <Stat name="Expectancy / trade" value={rupees(s.expectancy ?? 0)} color={tone(s.expectancy)} note={`${num(s.avgR)} R on average`} />
        <Stat name="Profit factor" value={num(s.profitFactor)} note="Total won ÷ total lost" />
        <Stat name="Avg win ÷ avg loss" value={num(s.payoff)} note={`${rupees(s.avgWin ?? 0)} / ${rupees(s.avgLoss ?? 0)}`} />
        <Stat name="Longest streaks" value={`${s.winRun} W / ${s.lossRun} L`} note={`Days: ${s.winDayRun} winning / ${s.lossDayRun} losing`} />
        <Stat name="Best 2 days' share" value={s.topTwoShare === null ? "–" : `${s.topTwoShare.toFixed(0)}%`}
              note={s.topTwoShare === null ? "needs a net profit and 3+ days" : "of the net profit came from two days"} />
      </div>
      <Panel title="Drawdown from peak" sub="Net, trade by trade in the order they closed" chip="Closed trades">
        <LineChart area height={320} label="Drawdown from the highest running total" labels={rows.map((t) => shortDay(dayOf(t)))}
                   series={[{ name: "drawdown", color: "var(--loss)", values: s.under }]}
                   tip={(i) => (
                     <div className="space-y-1">
                       <div className="font-semibold">#{i + 1} · {rows[i].symbol}</div>
                       <div className="text-muted-foreground">{longDay(dayOf(rows[i]))}</div>
                       <Line name="This trade" value={rows[i].pnl} />
                       <Line name="Below peak" value={s.under[i]} />
                     </div>
                   )} />
        <div className="mt-3 grid grid-cols-2 gap-3 border-t pt-3 text-xs md:grid-cols-4">
          {([["Peak before the drop", s.trough < 0 ? "–" : rupees(s.peakAt >= 0 ? s.curve[s.peakAt] : 0), s.trough < 0 ? "" : at(s.peakAt)],
             ["Lowest point", s.trough < 0 ? "–" : rupees(s.curve[s.trough]), s.trough < 0 ? "" : at(s.trough)],
             ["Recovered", s.trough < 0 ? "–" : s.recovered >= 0 ? `after ${s.recovered - s.trough} trades` : "not yet", s.recovered >= 0 ? at(s.recovered) : ""],
             ["Drawdown now", now < 0 ? rupees(now) : "₹0 · at the high", `after trade #${rows.length}`]] as const).map(([n, v, note]) => (
            <div key={n}><div className="text-muted-foreground">{n}</div><div className="my-0.5 text-sm font-semibold">{v}</div><div className="text-muted-foreground">{note}</div></div>
          ))}
        </div>
      </Panel>
    </div>
  );
}

// --- Wins vs losses ----------------------------------------------------------------------------

export function WinsLosses({ rows }: Props) {
  return (
    <div className={two}>
      {([["Wins", rows.filter((t) => t.pnl > 0), "var(--profit)"], ["Losses", rows.filter((t) => t.pnl < 0), "var(--loss)"]] as const).map(([name, part, color]) => {
        const s = stats([...part]);
        const big = [...part].sort((a, b) => Math.abs(b.pnl) - Math.abs(a.pnl))[0];
        const reasons = [...groupBy([...part], (t) => (t.reason ?? "not recorded").replace(/_/g, " "))].sort((a, b) => b.rows.length - a.rows.length)[0];
        return (
          <div key={name} className="min-w-0 space-y-4">
            <Panel title={name} chip={`${part.length} trades`}>
              {!big ? <Empty>None in this selection.</Empty> : (
                <dl className="text-[13px]">
                  {([["Total net P&L", rupees(s.pnl)], ["Average", rupees(s.expectancy ?? 0)], ["Average R", num(s.avgR)],
                     ["Largest", `${rupees(big.pnl)} · ${big.symbol} · ${longDay(dayOf(big))}`],
                     ["Average time held", duration(s.held)],
                     ["Long / short", `${part.filter((t) => t.direction === "long").length} / ${part.filter((t) => t.direction === "short").length}`],
                     ["Most common exit", `${reasons.key} (${reasons.rows.length})`],
                     ["Share of all trades", `${((100 * part.length) / rows.length).toFixed(1)}%`]] as const).map(([n, v]) => (
                    <div key={n} className="flex justify-between gap-4 border-b py-2.5 last:border-0"><dt className="font-medium">{n}</dt><dd className={`text-right tabular-nums ${/^[+−]₹/.test(v) ? tone(s.pnl) : ""}`}>{v}</dd></div>
                  ))}
                </dl>
              )}
            </Panel>
            {part.length > 1 && (
              <Panel title={`Cumulative ${name.toLowerCase()}`} chip="In time order">
                <LineChart area height={200} label={`Running total of ${name.toLowerCase()}`} labels={part.map((_, i) => `${i + 1}`)}
                           series={[{ name, color, values: s.curve }]}
                           tip={(i) => <div className="space-y-1"><div className="font-semibold">{part[i].symbol} · {longDay(dayOf(part[i]))}</div><Line name="Trade" value={part[i].pnl} /><Line name="Total" value={s.curve[i]} /></div>} />
              </Panel>
            )}
          </div>
        );
      })}
    </div>
  );
}

// --- Compare -----------------------------------------------------------------------------------

const COMPARE = { month: "Month", book: "Strategy", symbol: "Symbol", side: "Long / short" } as const;
type CompareBy = keyof typeof COMPARE;
const compareKey: Record<CompareBy, (t: Trade) => string | null> = {
  month: (t) => t.exit.slice(0, 7), book: (t) => t.book, symbol: (t) => t.symbol, side: (t) => t.direction || null,
};

export function Compare({ rows }: Props) {
  const [by, setBy] = useState<CompareBy>("month");
  const [a, setA] = useState(""), [b, setB] = useState("");
  const groups = groupBy(rows, compareKey[by]).sort((x, y) => (by === "month" ? x.key.localeCompare(y.key) : y.rows.length - x.rows.length));
  const label = (k: string) => (by === "month" ? monthName(k) : k);
  const latest = by === "month" ? groups.slice(-2) : groups.slice(0, 2);
  const A = groups.find((g) => g.key === a) ?? latest[0], B = groups.find((g) => g.key === b) ?? latest[1];
  const select = "rounded-full bg-card px-3 py-2 text-[13px] font-medium ring-1 ring-border";
  const sa = stats(A?.rows ?? []), sb = stats(B?.rows ?? []);
  const metrics: [string, (s: Stats) => string, ((s: Stats) => number | null)?][] = [
    ["Trades", (s) => `${s.trades}`], ["Net P&L", (s) => rupees(s.pnl), (s) => s.pnl], ["Trade win %", (s) => `${num(s.winRate, 1)}% · ${s.wins} W / ${s.losses} L`],
    ["Days", (s) => `${s.days.length}`], ["Day win %", (s) => `${num(s.dayWinRate, 1)}%`], ["Profit factor", (s) => num(s.profitFactor)],
    ["Expectancy / trade", (s) => rupees(s.expectancy ?? 0), (s) => s.expectancy], ["Average R", (s) => num(s.avgR), (s) => s.avgR],
    ["Avg win", (s) => rupees(s.avgWin ?? 0), (s) => s.avgWin], ["Avg loss", (s) => rupees(s.avgLoss ?? 0), (s) => s.avgLoss],
    ["Largest win", (s) => rupees(s.largestWin), (s) => s.largestWin], ["Largest loss", (s) => rupees(s.largestLoss), (s) => s.largestLoss],
    ["Max drawdown", (s) => rupees(-s.drawdown), (s) => -s.drawdown],
    ["Best day", (s) => (s.best ? `${rupees(s.best.pnl)} · ${shortDay(s.best.day)}` : "–"), (s) => s.best?.pnl ?? null],
    ["Worst day", (s) => (s.worst ? `${rupees(s.worst.pnl)} · ${shortDay(s.worst.day)}` : "–"), (s) => s.worst?.pnl ?? null],
  ];
  const long = Math.max(sa.trades, sb.trades);
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2 text-[13px] font-semibold">
        Compare by
        <select aria-label="Compare by" className={select} value={by} onChange={(e) => { setBy(e.target.value as CompareBy); setA(""); setB(""); }}>
          {Object.entries(COMPARE).map(([k, n]) => <option key={k} value={k}>{n}</option>)}
        </select>
        {A && B && (
          <>
            <span className="ml-2 h-2.5 w-2.5 rounded-full bg-brand" />
            <select aria-label="Group A" className={select} value={A.key} onChange={(e) => setA(e.target.value)}>{groups.map((g) => <option key={g.key} value={g.key}>{label(g.key)}</option>)}</select>
            <span className="text-muted-foreground">vs</span>
            <span className="h-2.5 w-2.5 rounded-full bg-amber-500" />
            <select aria-label="Group B" className={select} value={B.key} onChange={(e) => setB(e.target.value)}>{groups.map((g) => <option key={g.key} value={g.key}>{label(g.key)}</option>)}</select>
          </>
        )}
      </div>
      {!A || !B ? <Panel title="Compare"><Empty>There is only one group here. Pick another &ldquo;Compare by&rdquo;.</Empty></Panel> : (
        <div className={two}>
          <Panel title="Side by side">
            <table className="w-full text-[13px] tabular-nums">
              <thead><tr className="border-b text-[11px] text-muted-foreground"><th className="py-2 text-left font-semibold">Metric</th><th className="py-2 text-right font-semibold">{label(A.key)}</th><th className="py-2 pl-3 text-right font-semibold">{label(B.key)}</th></tr></thead>
              <tbody>
                {metrics.map(([name, show, sign]) => (
                  <tr key={name} className="border-b last:border-0"><td className="py-2.5 font-semibold">{name}</td>
                    {[sa, sb].map((s, i) => <td key={i} className={`pl-3 text-right ${sign ? tone(sign(s)) : ""}`}>{show(s)}</td>)}</tr>
                ))}
              </tbody>
            </table>
          </Panel>
          <Panel title="Cumulative net P&L, overlaid" sub="Each line starts at ₹0 on its first trade" chip="By trade number">
            <LineChart height={320} label="Running totals of both groups by trade number" labels={Array.from({ length: long + 1 }, (_, i) => `${i}`)}
                       series={[{ name: label(A.key), color: "var(--brand)", values: [0, ...sa.curve] }, { name: label(B.key), color: "#f59e0b", values: [0, ...sb.curve] }]}
                       tip={(i) => <div className="space-y-1"><div className="font-semibold">After trade {i}</div>{([[A.key, sa], [B.key, sb]] as const).map(([k, s], j) => i <= s.trades && <Line key={j} name={label(k)} value={i ? s.curve[i - 1] : 0} />)}</div>} />
            <div className="mt-2 flex flex-wrap gap-4 text-xs"><span className="flex items-center gap-1.5"><span className="h-2.5 w-2.5 rounded-sm bg-brand" />{label(A.key)} ({sa.trades})</span><span className="flex items-center gap-1.5"><span className="h-2.5 w-2.5 rounded-sm bg-amber-500" />{label(B.key)} ({sb.trades})</span></div>
          </Panel>
        </div>
      )}
    </div>
  );
}

// --- Market behaviour --------------------------------------------------------------------------

export function Market({ rows }: Props) {
  const sessions = groupBy(rows, sessionOf, SESSIONS);
  const nth = nthOfDay(rows);
  const sides = groupBy(rows, (t) => t.direction || null);
  const held = { name: "Avg held", cell: (g: Group) => duration(stats(g.rows.filter((t) => heldMinutes(t) !== null)).held) };
  const net = (side: string) => ({ name: `${side} net`, cell: (g: Group) => {
    const x = stats(g.rows.filter((t) => t.direction === side.toLowerCase())).pnl;
    return <span className={tone(x)}>{x ? rupees(x) : "–"}</span>;
  } });
  return (
    <div className="space-y-4">
      <Panel title="Session window (by entry time)" sub="Trades without an entry time are left out" chip="IST">
        {sessions.length ? <><BarChart height={280} label="Net P&L by session" bars={netBars(sessions, (k) => k.split(" · ")[0])} /><GroupTable head="Session" groups={sessions} extra={[held, net("Long"), net("Short")]} /></> : <Empty>These trades only have an entry date.</Empty>}
      </Panel>
      <div className={two}>
        <Panel title="First trade of the day vs later ones"><GroupTable head="Order" groups={nth} /></Panel>
        <Panel title="Direction"><GroupTable head="Direction" groups={sides} /></Panel>
      </div>
    </div>
  );
}

// --- Calendar ----------------------------------------------------------------------------------

export function Calendar({ rows, s }: Props) {
  const lastYear = Number(s.days[s.days.length - 1].day.slice(0, 4)), firstYear = Number(s.days[0].day.slice(0, 4));
  const [picked, setPicked] = useState(lastYear);
  const year = Math.min(lastYear, Math.max(firstYear, picked));
  const [day, setDay] = useState<string | null>(null);
  const days = byDay(rows).filter((d) => d.day.startsWith(`${year}`));
  const known = new Map(days.map((d) => [d.day, d]));
  const max = Math.max(...days.map((d) => Math.abs(d.pnl)), 1);
  const months = MONTHS.map((name, i) => {
    const key = `${year}-${String(i + 1).padStart(2, "0")}`, part = days.filter((d) => d.day.startsWith(key));
    return { name, key, days: part.length, net: part.reduce((a, d) => a + d.pnl, 0) };
  });
  const total = months.reduce((a, m) => a + m.net, 0);
  const info = day ? known.get(day) : undefined;
  const step = "rounded-md p-1 disabled:opacity-30";
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-xs">
        <span className="flex items-center gap-1">
          <button type="button" aria-label="Previous year" className={step} disabled={year <= firstYear} onClick={() => setPicked(year - 1)}><ChevronLeft className="h-4 w-4" /></button>
          <span className="font-display text-2xl">{year}</span>
          <button type="button" aria-label="Next year" className={step} disabled={year >= lastYear} onClick={() => setPicked(year + 1)}><ChevronRight className="h-4 w-4" /></button>
        </span>
        <span>Year net <b className={tone(total)}>{rupees(total)}</b> · {days.length} days</span>
        <span className="text-muted-foreground sm:ml-auto">Darker = larger P&L. Tap a day.</span>
      </div>
      <div className="grid grid-cols-3 gap-2 sm:grid-cols-6 2xl:grid-cols-12">
        {months.map((m) => (
          <div key={m.key} className="rounded-lg bg-card px-1 py-2 text-center ring-1 ring-border">
            <div className="text-[11px] font-semibold text-muted-foreground">{m.name}</div>
            <div className={`text-xs font-bold ${tone(m.net)}`}>{m.days ? rupees(m.net) : "—"}</div>
          </div>
        ))}
      </div>
      {info && <div className="sticky top-14 z-10 rounded-lg bg-popover px-3 py-2.5 text-xs shadow-lg ring-1 ring-border lg:top-2"><DayLine d={info} /></div>}
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4">
        {months.filter((m) => m.days).reverse().map((m) => (
          <Panel key={m.key} title={monthName(m.key)} chip={`${m.days} day${m.days === 1 ? "" : "s"}`}><MonthGrid month={m.key} days={known} max={max} picked={day} onPick={setDay} /></Panel>
        ))}
      </div>
    </div>
  );
}
