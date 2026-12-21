"use client";

import { useState } from "react";

// NIFTY option buying v2 (21 Dec 2026): the pullback books' premium R after costs, from
// summary.option_buying_v2 of a nifty_options_proxy run (backend/backtest/option_pullback.py).

export type V2Stats = {
  trades: number;
  days?: number;
  win_rate?: number;
  avg_net_r?: number;
  avg_gross_r?: number;
  avg_cost_r?: number;
  avg_index_r?: number;
  profit_factor?: number | null;
  total_r?: number;
  max_drawdown_r?: number;
  longest_losing_streak?: number;
  trades_per_month?: number | null;
  rupees?: number;
  evidence?: boolean;
};

type V2Book = {
  all: V2Stats;
  index_won_option_lost: { trades: number; pct: number };
  by_side: Record<string, V2Stats>;
  by_dte: Record<string, V2Stats>;
  by_entry_time: Record<string, V2Stats>;
  by_regime: Record<string, V2Stats>;
  by_vix: Record<string, V2Stats>;
  by_exit: Record<string, V2Stats>;
  by_period?: Record<string, V2Stats>;
};

export type OptionBuyingV2Summary = {
  signals: number;
  priced: number;
  not_priced: Record<string, number>;
  vix_terciles: number[] | null;
  books: Record<string, V2Book>;
  index_only: Record<string, { trades: number; avg_index_r: number }>;
  note: string;
};

const SPLITS: [keyof V2Book, string][] = [
  ["by_side", "Call vs put"],
  ["by_dte", "Days to expiry"],
  ["by_entry_time", "Entry time"],
  ["by_regime", "NIFTY daily regime"],
  ["by_vix", "India VIX tercile"],
  ["by_exit", "Exit"],
  ["by_period", "Train / test"],
];

const BOOK_LABEL: Record<string, string> = {
  opt_pb_a: "A · VWAP pullback",
  opt_pb_b: "B · EMA20 pullback",
  opt_pb_c: "C · VWAP + volume, no 15m regime",
  opt_pb_d: "D · VWAP + volume + 15m regime",
};

function bookLabel(name: string): string {
  const timed = name.endsWith("_ts");
  const base = BOOK_LABEL[timed ? name.slice(0, -3) : name] ?? name;
  return timed ? `${base} + time stop` : base;
}

const sign = (x: number | null | undefined) => (x == null ? "—" : `${x > 0 ? "+" : ""}${x}`);

function Row({ name, s, after }: { name: string; s: V2Stats; after?: string }) {
  if (!s.trades) {
    return (
      <tr className="border-t">
        <td className="py-1 pr-3">{name}</td>
        <td className="py-1 pr-3">0</td>
        <td className="py-1 pr-3 text-muted-foreground" colSpan={after === undefined ? 10 : 11}>no priced trades</td>
      </tr>
    );
  }
  return (
    <tr className="border-t">
      <td className="py-1 pr-3">{name}</td>
      <td className="py-1 pr-3">{s.trades}</td>
      <td className="py-1 pr-3">{s.days ?? "—"}</td>
      <td className="py-1 pr-3">{s.win_rate == null ? "—" : `${s.win_rate}%`}</td>
      <td className={`py-1 pr-3 font-medium ${(s.avg_net_r ?? 0) > 0 ? "text-emerald-600" : "text-red-600"}`}>
        {sign(s.avg_net_r)}
      </td>
      <td className="py-1 pr-3">{sign(s.avg_gross_r)}</td>
      <td className="py-1 pr-3">{s.avg_cost_r == null ? "—" : `${s.avg_cost_r}R`}</td>
      <td className="py-1 pr-3">{sign(s.avg_index_r)}</td>
      <td className="py-1 pr-3">{s.profit_factor ?? "—"}</td>
      <td className="py-1 pr-3">{s.max_drawdown_r ?? "—"}</td>
      <td className="py-1 pr-3">{s.longest_losing_streak ?? "—"}</td>
      <td className="py-1 pr-3">{s.evidence ? "yes" : "not yet"}</td>
      {after !== undefined && <td className="py-1 pr-3">{after}</td>}
    </tr>
  );
}

const HEAD = ["Book", "Trades", "Days", "Win rate", "Avg net R", "Avg gross R", "Costs", "Index R",
  "PF (net)", "Max DD R", "Losing streak", "Evidence"];

export function OptionBuyingV2({ v }: { v: OptionBuyingV2Summary }) {
  const [split, setSplit] = useState<keyof V2Book>("by_side");
  const books = Object.entries(v.books);
  return (
    <div className="space-y-2">
      <p className="text-xs font-medium">Option buying v2: premium R after costs on the recorded option</p>
      <p className="text-xs text-muted-foreground">
        {v.signals} signals, {v.priced} priced on real premiums
        {Object.entries(v.not_priced).filter(([, n]) => n > 0).map(([k, n]) => ` · ${n} ${k}`).join("")}.
        A book needs 30 priced trades on 15 days (evidence) before its numbers mean anything.
      </p>
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead>
            <tr className="text-left text-muted-foreground">
              {[...HEAD, "Index won, option lost"].map((h) => (
                <th key={h} className="whitespace-nowrap py-1 pr-3 font-medium">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {books.map(([name, b]) => (
              <Row key={name} name={bookLabel(name)} s={b.all}
                after={`${b.index_won_option_lost.trades} (${b.index_won_option_lost.pct}%)`} />
            ))}
          </tbody>
        </table>
      </div>
      {books.length > 0 && (
        <div className="space-y-1">
          <div className="flex flex-wrap gap-1">
            {SPLITS.filter(([k]) => books.some(([, b]) => b[k])).map(([k, label]) => (
              <button
                key={k}
                type="button"
                onClick={() => setSplit(k)}
                className={`rounded border px-2 py-0.5 text-xs ${split === k ? "bg-muted font-medium" : ""}`}
              >
                {label}
              </button>
            ))}
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead>
                <tr className="text-left text-muted-foreground">
                  {HEAD.map((h, i) => (
                    <th key={h} className="whitespace-nowrap py-1 pr-3 font-medium">{i === 0 ? "Book · group" : h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {books.flatMap(([name, b]) =>
                  Object.entries((b[split] as Record<string, V2Stats> | undefined) ?? {}).map(([g, s]) => (
                    <Row key={`${name}-${g}`} name={`${bookLabel(name)} · ${g}`} s={s} />
                  )),
                )}
              </tbody>
            </table>
          </div>
          <p className="text-xs text-muted-foreground">
            “Index won, option lost” counts trades where the index trade made money and the option still lost
            (decay, IV, the bid-ask spread).
          </p>
        </div>
      )}
      <p className="text-xs text-muted-foreground">{v.note}</p>
    </div>
  );
}
