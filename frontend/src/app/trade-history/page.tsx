"use client";

import { useEffect, useMemo, useState } from "react";
import { Download } from "lucide-react";
import { getClosedTrades } from "@/lib/api";
import { useStoredValue } from "@/lib/stored";
import { errorMessage } from "@/lib/utils";
import { EARLY, dayOf, groupBy, longDay, stats, toCsv, type Trade } from "@/lib/tradeStats";
import { Calendar, Compare, Detailed, Market, Options, Overview, Risk, WinsLosses } from "@/components/history/tabs";

// Trade History (asked 27 Dec 2026): closed trades of one book, cut every way. GET /api/pnl/trades (backend/trade_history.py)
type Book = "live" | "shadow" | "mine";
type Data = { book: Book; trades: Trade[]; before_costs: number };

const BOOKS: { key: Book; name: string; about: string }[] = [
  { key: "live", name: "Live paper", about: "Paper trades you were alerted on, at the system's prices" },
  { key: "shadow", name: "Shadow", about: "Tracked only: never alerted, at the system's prices" },
  { key: "mine", name: "My trades", about: "My futures trades and trades you marked Taken, at your prices" },
];
const TABS = { overview: Overview, detailed: Detailed, options: Options, risk: Risk, wins: WinsLosses, compare: Compare, market: Market, calendar: Calendar };
type Tab = keyof typeof TABS;
const TAB_NAMES: Record<Tab, string> = {
  overview: "Overview", detailed: "Detailed", options: "Options", risk: "Risk", wins: "Wins vs losses", compare: "Compare",
  market: "Market behaviour", calendar: "Calendar",
};
const PERIODS = [["30", "Last 30 days"], ["90", "Last 90 days"], ["365", "Last year"], ["all", "All dates"]];

const daysAgo = (n: number) => {
  const d = new Date();
  d.setDate(d.getDate() - n);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
};

export default function TradeHistoryPage() {
  const [storedBook, setBook] = useStoredValue("history.book", "live");
  const [storedTab, setTab] = useStoredValue("history.tab", "overview");
  const book = BOOKS.find((b) => b.key === storedBook) ?? BOOKS[0];
  const tab: Tab = storedTab in TABS ? (storedTab as Tab) : "overview";
  const [data, setData] = useState<Data | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [strategy, setStrategy] = useState("");
  const [period, setPeriod] = useState("all");

  useEffect(() => {
    let alive = true;
    getClosedTrades(book.key)
      .then((r) => {
        if (!alive) return;
        setData(r as Data);
        setFailed(null);
      })
      .catch((e) => alive && setFailed(errorMessage(e, "Could not load the trades")));
    return () => {
      alive = false;
    };
  }, [book.key]);

  const loaded = data?.book === book.key ? data : null;
  const strategies = useMemo(() => groupBy(loaded?.trades ?? [], (t) => t.book).map((g) => g.key).sort(), [loaded]);
  const chosen = strategies.includes(strategy) ? strategy : "";
  const rows = useMemo(() => {
    const from = period === "all" ? "" : daysAgo(Number(period));
    return (loaded?.trades ?? []).filter((t) => (!chosen || t.book === chosen) && dayOf(t) >= from);
  }, [loaded, chosen, period]);
  const s = useMemo(() => stats(rows), [rows]);
  const beforeCosts = rows.filter((t) => !t.after_costs).length;
  const View = TABS[tab];

  const download = () => {
    const url = URL.createObjectURL(new Blob([toCsv(rows)], { type: "text/csv" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = `trade-history-${book.key}.csv`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const select = "max-w-full rounded-lg bg-card px-3 py-2 text-[13px] font-medium ring-1 ring-border";
  return (
    <div className="space-y-4 p-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1>Trade History</h1>
          <p className="text-[13px] text-muted-foreground">{book.about}</p>
        </div>
        <div className="flex flex-wrap gap-2">
          <select aria-label="Strategy" className={select} value={chosen} onChange={(e) => setStrategy(e.target.value)}>
            <option value="">All strategies</option>
            {strategies.map((b) => <option key={b} value={b}>{b}</option>)}
          </select>
          <select aria-label="Period" className={select} value={period} onChange={(e) => setPeriod(e.target.value)}>
            {PERIODS.map(([k, n]) => <option key={k} value={k}>{n}</option>)}
          </select>
          <button type="button" className={`${select} flex items-center gap-1.5 disabled:opacity-50`} onClick={download} disabled={!rows.length}>
            <Download className="h-3.5 w-3.5" /> Export CSV
          </button>
        </div>
      </div>
      <nav aria-label="Views" className="flex gap-5 overflow-x-auto border-b">
        {(Object.keys(TABS) as Tab[]).map((k) => (
          <button key={k} type="button" aria-current={k === tab ? "page" : undefined} onClick={() => setTab(k)}
                  className={`-mb-px whitespace-nowrap border-b-2 py-2.5 text-xs font-semibold uppercase tracking-wider ${k === tab ? "border-foreground" : "border-transparent text-muted-foreground hover:text-foreground"}`}>
            {TAB_NAMES[k]}
          </button>
        ))}
      </nav>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex rounded-lg bg-card p-1 ring-1 ring-border" role="group" aria-label="Book">
          {BOOKS.map((b) => (
            <button key={b.key} type="button" aria-pressed={b.key === book.key} onClick={() => setBook(b.key)}
                    className={`rounded-md px-3 py-1.5 text-xs font-semibold ${b.key === book.key ? "bg-primary text-primary-foreground" : ""}`}>{b.name}</button>
          ))}
        </div>
        {rows.length > 0 && (
          <p className="text-xs text-muted-foreground">
            {rows.length} closed trades · {longDay(dayOf(rows[0]))} – {longDay(dayOf(rows[rows.length - 1]))}
            {beforeCosts ? ` · ${beforeCosts} of them before costs` : " · after charges"}
            {rows.length < EARLY && <b className="text-foreground"> · under {EARLY} trades: too early to judge</b>}
          </p>
        )}
      </div>
      {failed ? <p className="rounded-xl bg-card p-8 text-center text-sm text-loss ring-1 ring-border">{failed}</p>
        : !loaded ? <p className="p-8 text-center text-sm text-muted-foreground">Loading…</p>
        : !rows.length ? <p className="rounded-xl bg-card p-8 text-center text-sm text-muted-foreground ring-1 ring-border">No closed trades in this selection.</p>
        : <View rows={rows} s={s} />}
    </div>
  );
}
