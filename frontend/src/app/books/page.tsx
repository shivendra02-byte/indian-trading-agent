"use client";

import { useCallback, useEffect, useState } from "react";
import { getBooks } from "@/lib/api";
import { useStoredValue } from "@/lib/stored";
import { errorMessage } from "@/lib/utils";
import { AutoTunePanel } from "@/components/autotune/AutoTunePanel";
import { BacktestTab, type Prices } from "@/components/books/BacktestTab";
import { JournalTab } from "@/components/books/JournalTab";
import { ReviewTab } from "@/components/books/ReviewTab";
import { shortDay, type BookStrategy } from "@/components/books/shared";

// Strategy from Books (asked 28 Dec 2026): paper strategies with their own journal, backtests, Auto-Tune and weekly AI review.
type Overview = {
  strategies: BookStrategy[];
  universe: { symbols: number; refreshed_on: string | null; from_list: boolean };
  older_prices: number;
  older_missing: number;
  download: Prices["download"];
};
const TABS = [["journal", "Journal"], ["backtest", "Backtest"], ["tune", "Auto-Tune"], ["review", "Weekly review"], ["rules", "Rules"]] as const;

function Rules({ data }: { data: Overview }) {
  return (
    <div className="space-y-4 text-sm">
      {data.strategies.map((s) => {
        const why = Object.entries(s.state.result?.why ?? {});
        return (
          <div key={s.key} className="space-y-1 border-b pb-3 last:border-0">
            <p className="font-medium">
              {s.label}
              {s.enabled && <span className="font-normal text-muted-foreground"> · {s.live ? "live" : "research"}</span>}
              {!s.enabled && <span className="font-normal text-muted-foreground"> · switched off{s.off_since ? ` on ${s.off_since}` : ""}, no new trades</span>}
            </p>
            <p className="text-xs text-muted-foreground">From: {s.book}</p>
            <p>{s.rules}</p>
            <p className="text-xs text-muted-foreground">
              {s.state.last_run ? `Last checked ${s.state.last_run.slice(0, 16)}, prices up to ${shortDay(s.state.last_day)}` : "Not checked yet"}
              {s.state.result?.status === "error" && ` · error: ${s.state.result.reason}`}
              {!!why.length && ` · ${why.map(([k, v]) => `${k}: ${v.replaceAll("_", " ")}`).join("; ")}`}
            </p>
          </div>
        );
      })}
      <p className="text-xs text-muted-foreground">
        Stocks: {data.universe.from_list ? `NSE's NIFTY 200 list of ${shortDay(data.universe.refreshed_on)} (${data.universe.symbols} stocks)`
          : "NSE's NIFTY 200 list has not been downloaded yet; until then the 200 most traded stocks are used"}.
      </p>
    </div>
  );
}

export default function BooksPage() {
  const [data, setData] = useState<Overview | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [stored, setTab] = useStoredValue("books.tab", "journal");
  const tab = TABS.some(([k]) => k === stored) ? stored : "journal";
  const load = useCallback(() => {
    getBooks()
      .then((x) => {
        setData(x as Overview);
        setFailed(null);
      })
      .catch((e) => setFailed(errorMessage(e, "Could not load this page")));
  }, []);
  useEffect(() => {
    load();
  }, [load]);

  return (
    <div className="max-w-6xl space-y-5 p-4 sm:p-6">
      <div>
        <h1 className="text-2xl font-bold">Strategy from Books</h1>
        <p className="max-w-3xl text-sm text-muted-foreground">
          Strategies from your books, traded on paper: options on NIFTY and SENSEX, buys in NIFTY 200 stocks. Live ones send Telegram
          alerts and count in Today&apos;s P&amp;L; research ones are only tracked. No real orders.
        </p>
      </div>
      <div role="tablist" className="flex flex-wrap gap-1 border-b">
        {TABS.map(([key, name]) => (
          <button key={key} type="button" role="tab" aria-selected={tab === key} onClick={() => setTab(key)}
                  className={`-mb-px border-b-2 px-3 py-2 text-sm ${tab === key ? "border-primary font-medium" : "border-transparent text-muted-foreground hover:text-foreground"}`}>
            {name}
          </button>
        ))}
      </div>
      {failed && <p className="text-sm text-red-600 dark:text-red-400">{failed}</p>}
      {data && tab === "journal" && <JournalTab strategies={data.strategies} />}
      {data && tab === "backtest" && (
        <BacktestTab strategies={data.strategies} reload={load}
                     prices={{ older: data.older_prices, missing: data.older_missing, from_list: data.universe.from_list, download: data.download }} />
      )}
      {tab === "tune" && <AutoTunePanel group="books" />}
      {tab === "review" && <ReviewTab />}
      {data && tab === "rules" && <Rules data={data} />}
    </div>
  );
}
