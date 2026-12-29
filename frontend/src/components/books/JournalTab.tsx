"use client";

import { useCallback, useEffect, useState } from "react";
import { RefreshCw } from "lucide-react";
import { toast } from "sonner";
import { getBookTrades, runBooksNow } from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { errorMessage } from "@/lib/utils";
import { inr, money, r, reason, shortDay, StatRows, tone, type BookStrategy } from "@/components/books/shared";

type Leg = { side: "long" | "short"; type: string; strike: number; expiry: string; price: number };
type Trade = {
  id: number;
  strategy: string;
  symbol: string;
  status: "waiting" | "open" | "closed" | "not_entered" | "void";
  signal_date: string;
  entry_date: string | null;
  entry_price: number | null;
  stop: number | null;
  target: number | null;
  qty: number | null;
  exit_date: string | null;
  exit_price: number | null;
  exit_reason: string | null;
  pnl_r: number | null;
  pnl_rupees: number | null;
  regime: string | null;
  why: string | null;
  legs: Leg[] | null;
  extra: { last_price?: number; last_day?: string; at?: string };
};

const STATUS: Record<Trade["status"], string> = {
  waiting: "buy at next open", open: "open", closed: "closed", not_entered: "not entered", void: "left out",
};
const FILTERS = [
  { key: "live", label: "Open", has: (t: Trade) => t.status === "open" || t.status === "waiting" },
  { key: "closed", label: "Closed", has: (t: Trade) => t.status === "closed" },
  { key: "other", label: "Not entered", has: (t: Trade) => t.status === "not_entered" || t.status === "void" },
];
const PAGE = 50;

function TradeRow({ t, label }: { t: Trade; label: string }) {
  const at = (x: number | null | undefined) => (x === null || x === undefined ? "–" : inr(x));
  return (
    <li className="space-y-1 border-b py-3 text-sm last:border-0">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <p className="font-medium">
            {t.symbol} <Badge variant="secondary" className="ml-1 align-middle">{STATUS[t.status]}</Badge>
          </p>
          <p className="text-xs text-muted-foreground">{label} · signal {shortDay(t.signal_date)}</p>
        </div>
        {t.pnl_r !== null && (
          <p className={`shrink-0 text-right ${tone(t.pnl_r)}`}>
            {money(t.pnl_rupees)}
            <span className="block text-xs">{r(t.pnl_r, 2)}</span>
          </p>
        )}
      </div>
      {t.legs ? (
        <p className="text-xs">
          {t.legs.map((g) => `${g.side === "short" ? "Sell" : "Buy"} ${g.strike} ${g.type} ${shortDay(g.expiry)} @ ${inr(g.price)}`).join(" · ")}
          {t.qty ? ` · ${t.qty} lot${t.qty > 1 ? "s" : ""}` : ""}
          {t.status === "open" && t.extra.last_day ? ` · checked ${shortDay(t.extra.last_day)} ${t.extra.at ?? "at the close"}` : ""}
        </p>
      ) : t.entry_price !== null ? (
        <p className="text-xs">
          {t.qty} shares at {at(t.entry_price)} · stop {at(t.stop)} · target {at(t.target)}
          {t.status === "open" && t.extra.last_price ? ` · last ${at(t.extra.last_price)} (${shortDay(t.extra.last_day)})` : ""}
        </p>
      ) : null}
      {t.exit_reason && (
        <p className="text-xs text-muted-foreground">
          {t.status === "closed" ? `Out on ${shortDay(t.exit_date)}${t.legs ? (t.extra.at ? ` at ${t.extra.at}` : " at the close") : ` at ${at(t.exit_price)}`}: ` : ""}
          {reason(t.exit_reason)}
        </p>
      )}
      {t.why && <p className="text-xs text-muted-foreground">{t.why}</p>}
    </li>
  );
}

export function JournalTab({ strategies }: { strategies: BookStrategy[] }) {
  const [rows, setRows] = useState<Trade[] | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [only, setOnly] = useState("");
  const [filter, setFilter] = useState("live");
  const [shown, setShown] = useState(PAGE);

  const load = useCallback(() => {
    getBookTrades(only || undefined)
      .then((x) => {
        setRows((x as { trades: Trade[] }).trades);
        setFailed(null);
      })
      .catch((e) => setFailed(errorMessage(e, "Could not load the journal")));
  }, [only]);
  useEffect(() => {
    load();
  }, [load]);

  const checkNow = async () => {
    try {
      const res = (await runBooksNow()) as { status: string };
      toast.success(res.status === "busy" ? "Already checking" : "Checking the latest prices. Refresh in a minute.");
    } catch (e) {
      toast.error(errorMessage(e, "Could not start the check"));
    }
  };
  const label = (k: string) => strategies.find((s) => s.key === k)?.label ?? k;
  const pick = FILTERS.find((f) => f.key === filter) ?? FILTERS[0];
  const list = (rows ?? []).filter(pick.has);

  return (
    <div className="space-y-5">
      <Card>
        <CardHeader className="pb-2"><CardTitle className="text-base">Record so far</CardTitle></CardHeader>
        <CardContent className="space-y-2">
          {[["Live", strategies.filter((s) => s.live)], ["Research and switched off", strategies.filter((s) => !s.live)]].map(([name, list]) => (
            <div key={name as string}>
              <p className="text-xs font-semibold text-muted-foreground">{name as string}</p>
              <StatRows rows={(list as BookStrategy[]).map((s) => [s.label, s.record])} />
            </div>
          ))}
          <p className="text-xs text-muted-foreground">
            After costs. Under 30 closed trades a strategy is too early to judge. Each has its own ₹10 lakh paper account.
          </p>
        </CardContent>
      </Card>
      <Card>
        <CardHeader className="space-y-3 pb-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <CardTitle className="text-base">Trade journal</CardTitle>
            <div className="flex gap-2">
              <Button size="sm" variant="outline" onClick={checkNow}>Check now</Button>
              <Button size="sm" variant="outline" onClick={load} aria-label="Refresh"><RefreshCw className="h-4 w-4" /></Button>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {FILTERS.map((f) => (
              <Button key={f.key} size="sm" variant={f.key === filter ? "default" : "outline"}
                      onClick={() => { setFilter(f.key); setShown(PAGE); }}>
                {f.label} ({(rows ?? []).filter(f.has).length})
              </Button>
            ))}
            <select aria-label="Strategy" className="max-w-full rounded border bg-background px-2 py-1.5 text-sm" value={only}
                    onChange={(e) => setOnly(e.target.value)}>
              <option value="">All strategies</option>
              {strategies.map((s) => <option key={s.key} value={s.key}>{s.label}</option>)}
            </select>
          </div>
        </CardHeader>
        <CardContent>
          {failed && <p className="text-sm text-red-600 dark:text-red-400">{failed}</p>}
          {rows && !list.length && (
            <p className="text-sm text-muted-foreground">
              {rows.length ? "Nothing in this list." : "No paper trades yet. Stocks are checked after the NSE close, options after about 7 PM. Open option trades are checked every hour."}
            </p>
          )}
          <ul>{list.slice(0, shown).map((t) => <TradeRow key={t.id} t={t} label={label(t.strategy)} />)}</ul>
          {list.length > shown && <Button size="sm" variant="outline" className="mt-3" onClick={() => setShown(shown + PAGE)}>Show more</Button>}
        </CardContent>
      </Card>
    </div>
  );
}
