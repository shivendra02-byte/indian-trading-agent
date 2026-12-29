"use client";

import Link from "next/link";
import { useState } from "react";
import { ChevronDown, ChevronRight } from "lucide-react";
import { getStrategyTrades } from "@/lib/api";
import { GROUP_ABOUT, GROUP_NAME, useStrategyGroups, type GroupName, type StrategyInfo } from "@/lib/strategyGroups";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { errorMessage } from "@/lib/utils";

type Trade = {
  symbol: string; side: string; status: string; entry_date: string; entry: number | null; stop: number | null; target: number | null;
  exit_date: string | null; exit: number | null; reason: string | null; r: number | null; pnl: number | null; now: number | null;
};

const PAGE = 20;
const tone = (v: number | null | undefined) => (v == null || v === 0 ? "" : v > 0 ? "text-profit" : "text-loss");
const signed = (v: number, d: number) => `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toFixed(d)}`;
const money = (v: number) => `${v < 0 ? "−" : v > 0 ? "+" : ""}₹${Math.abs(Math.round(v)).toLocaleString("en-IN")}`;
const price = (v: number | null) => (v == null ? "–" : v.toLocaleString("en-IN", { maximumFractionDigits: 2 }));

function Trades({ rows }: { rows: Trade[] }) {
  const [shown, setShown] = useState(PAGE);
  if (!rows.length) return <p className="py-2 text-xs text-muted-foreground">No trades yet.</p>;
  return (
    <>
      <ul className="divide-y text-xs">
        {rows.slice(0, shown).map((t, i) => (
          <li key={`${t.symbol}-${t.entry_date}-${i}`} className="flex items-start justify-between gap-3 py-2">
            <div className="min-w-0">
              <p><b>{t.symbol}</b> {t.side} · {t.status}{t.reason ? `, ${t.reason.replaceAll("_", " ")}` : ""}</p>
              <p className="text-muted-foreground">
                {t.entry_date} at {price(t.entry)}
                {t.exit_date ? ` → ${t.exit_date} at ${price(t.exit)}`
                  : `${t.stop != null ? ` · stop ${price(t.stop)}` : ""}${t.target != null ? ` · target ${price(t.target)}` : ""}${t.now != null ? ` · last ${price(t.now)}` : ""}`}
              </p>
            </div>
            {t.r != null && (
              <p className={`shrink-0 text-right ${tone(t.r)}`}>
                {signed(t.r, 2)}R{t.pnl != null && <span className="block">{money(t.pnl)}</span>}
              </p>
            )}
          </li>
        ))}
      </ul>
      {rows.length > shown && (
        <button type="button" className="py-1 text-xs font-medium underline" onClick={() => setShown(shown + PAGE)}>
          Show more ({rows.length - shown} left)
        </button>
      )}
    </>
  );
}

function Row({ s }: { s: StrategyInfo }) {
  const [open, setOpen] = useState(false);
  const [rows, setRows] = useState<Trade[] | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const toggle = () => {
    setOpen(!open);
    if (open || rows) return;
    getStrategyTrades(s.key)
      .then((r) => setRows((r as { trades: Trade[] }).trades))
      .catch((e) => setFailed(errorMessage(e, "Could not load the trades")));
  };
  const rec = s.record;
  return (
    <li>
      <button type="button" onClick={toggle} aria-expanded={open} className="flex w-full items-start justify-between gap-3 py-2.5 text-left text-sm">
        <span className="flex min-w-0 items-start gap-1.5">
          {open ? <ChevronDown className="mt-0.5 h-4 w-4 shrink-0" /> : <ChevronRight className="mt-0.5 h-4 w-4 shrink-0" />}
          <span>
            {s.name}
            <span className="block text-xs text-muted-foreground">
              {s.error ? s.error : rec
                ? `${rec.closed} closed${rec.win_rate != null ? `, ${rec.win_rate}% won` : ""} · ${rec.open} open${rec.waiting ? ` · ${rec.waiting} waiting` : ""}`
                : ""}
            </span>
          </span>
        </span>
        {rec?.total_r != null && (
          <span className={`shrink-0 text-right ${tone(rec.total_r)}`}>
            {signed(rec.total_r, 1)}R
            <span className="block text-xs text-muted-foreground">{rec.enough ? `${signed(rec.avg_r ?? 0, 2)}R a trade` : "too few to judge"}</span>
          </span>
        )}
      </button>
      {open && (
        <div className="pb-3 pl-5">
          {failed ? <p className="text-xs text-loss">{failed}</p> : rows ? <Trades rows={rows} /> : <p className="text-xs text-muted-foreground">Loading…</p>}
          <Link href={s.page} className="text-xs font-medium underline">Open its page</Link>
        </div>
      )}
    </li>
  );
}

/** The strategies of one group with their record; a tap shows the trades (29 Dec 2026). */
export function StrategyRecords({ show }: { show: GroupName[] }) {
  const { groups, failed } = useStrategyGroups();
  if (failed) return <p className="text-sm text-loss">{failed}</p>;
  if (!groups) return <p className="text-sm text-muted-foreground">Loading the strategies…</p>;
  return (
    <div className="space-y-4">
      {show.map((g) => (
        <Card key={g}>
          <CardHeader className="pb-1">
            <CardTitle className="text-base">{GROUP_NAME[g]} strategies ({groups[g].length})</CardTitle>
            <p className="text-xs text-muted-foreground">
              {GROUP_ABOUT[g]} Every trade since each journal began, also from before a strategy went live. Tap one to see its trades.
            </p>
          </CardHeader>
          <CardContent><ul className="divide-y">{groups[g].map((s) => <Row key={s.key} s={s} />)}</ul></CardContent>
        </Card>
      ))}
    </div>
  );
}
