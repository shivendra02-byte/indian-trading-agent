"use client";

import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { setupName } from "@/lib/utils";

type Ended = { label: string; n: number; share_pct: number; total_r: number };
type Finding = { label: string; value: string; n: number; avg_r: number; rest_n: number; rest_avg_r: number; clear: boolean; same_in_both_halves: boolean | null };
type Group = {
  n: number;
  days: number;
  enough: boolean;
  bunched?: boolean;
  this_week: number;
  from?: string;
  weeks?: number;
  win_rate?: number;
  avg_r?: number;
  won?: Ended[];
  lost?: Ended[];
  findings?: Finding[];
  target_hit_soon_after_stop?: { n: number; of_stopped: number };
  backtest?: Omit<Group, "backtest" | "this_week"> & { run_id: number };
};
export type Reasons = {
  error?: string;
  min_trades?: number;
  setups?: Record<string, Group>;
  combined?: Record<string, Group>;
  ledger?: {
    since?: string;
    trades: number;
    causes: { cause: string; label: string; n: number; total_r: number; weeks_seen: number; this_week: number; share_last_4_weeks_pct: number | null; share_before_pct: number | null }[];
  };
  odd_data?: { what: string; n: number; examples: string[] }[];
};

const r = (v: number | undefined) => (v === undefined ? "—" : `${v > 0 ? "+" : ""}${v.toFixed(2)}R`);
const colour = (v: number | undefined) => ((v ?? 0) < 0 ? "text-red-600" : "text-emerald-600");
const BOOKS: Record<string, string> = { option_spreads: "option spreads", momentum: "momentum book", stock_futures: "stock futures", index_futures: "index futures", mcx: "MCX", nifty_options: "NIFTY options" };

/** "stock_futures · sweep_range" → "liquidity sweep (range), stock futures". */
function title(key: string, names?: Record<string, string>): string {
  if (names?.[key]) return names[key];
  const [book, setup] = key.split(" · ");
  if (!setup) return BOOKS[key] ?? key;
  const name = setupName(setup) || setup;
  return book in BOOKS ? `${name}, ${BOOKS[book]}` : name;
}

function EndedList({ heading, rows }: { heading: string; rows?: Ended[] }) {
  if (!rows?.length) return null;
  return (
    <div>
      <p className="font-medium">{heading}</p>
      <ul className="list-disc pl-5">
        {rows.map((x) => (
          <li key={x.label}>
            {x.label}: {x.n} ({x.share_pct}%), <span className={colour(x.total_r)}>{r(x.total_r)}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

function Detail({ g }: { g: Omit<Group, "this_week" | "backtest"> }) {
  const clear = (g.findings ?? []).filter((f) => f.clear);
  return (
    <div className="mt-2 space-y-2">
      <EndedList heading="How the winners ended" rows={g.won} />
      <EndedList heading="How the losers ended" rows={g.lost} />
      <div>
        <p className="font-medium">What made a difference</p>
        {clear.length === 0 ? (
          <p className="text-muted-foreground">Nothing beyond luck.</p>
        ) : (
          <ul className="list-disc pl-5">
            {clear.map((f) => (
              <li key={`${f.label}${f.value}`}>
                {f.label} {f.value}: <span className={colour(f.avg_r)}>{r(f.avg_r)}</span> a trade over {f.n}, the rest{" "}
                <span className={colour(f.rest_avg_r)}>{r(f.rest_avg_r)}</span> over {f.rest_n}
                {f.same_in_both_halves === false && " (did not hold over time)"}
              </li>
            ))}
          </ul>
        )}
      </div>
      {g.target_hit_soon_after_stop && (
        <p>
          {g.target_hit_soon_after_stop.n} of {g.target_hit_soon_after_stop.of_stopped} stopped trades reached the target soon after the stop.
        </p>
      )}
      {g.bunched && <p className="text-amber-600">These trades fell on only {g.days} days, so this is weaker evidence.</p>}
    </div>
  );
}

/** Why trades won and lost (29 Dec 2026): each setup's trades, weeks combined until there are 30. */
export function ReasonsCard({ reasons, names }: { reasons?: Reasons; names?: Record<string, string> }) {
  if (!reasons) return null;
  if (reasons.error) return <p className="text-xs text-red-600">Reasons for wins and losses not available: {reasons.error}</p>;
  const min = reasons.min_trades ?? 30;
  const all = [...Object.entries(reasons.setups ?? {}), ...Object.entries(reasons.combined ?? {})];
  const ready = all.filter(([, g]) => g.enough || g.backtest);
  const small = all.filter(([, g]) => !g.enough && !g.backtest);
  return (
    <Card>
      <CardHeader className="pb-2"><CardTitle className="text-sm">Why trades won and lost</CardTitle></CardHeader>
      <CardContent className="space-y-3 text-xs">
        <p className="text-muted-foreground">
          After costs (option spreads and the momentum book: before costs). With fewer than {min} trades in a week, earlier weeks are added until there are {min}. The differences are ideas to
          backtest, not proof.
        </p>
        {ready.map(([key, g]) => (
          <details key={key} className="rounded border p-2">
            <summary className="cursor-pointer">
              <span className="font-medium">{title(key, names)}</span>
              {g.enough ? (
                <span>
                  {" "}· {g.n} trades{(g.weeks ?? 1) > 1 ? ` over ${g.weeks} weeks (${g.this_week} this week)` : " this week"} · {g.win_rate}% won ·{" "}
                  <span className={colour(g.avg_r)}>{r(g.avg_r)}</span> each
                </span>
              ) : (
                <span> · {g.n} live trades, so its backtest #{g.backtest?.run_id} ({g.backtest?.n} trades) is shown</span>
              )}
            </summary>
            <Detail g={g.enough || !g.backtest ? g : g.backtest} />
          </details>
        ))}
        {small.length > 0 && (
          <p className="text-muted-foreground">
            Too few trades so far: {small.map(([k, g]) => `${title(k, names)} (${g.n})`).join(", ")}.
          </p>
        )}
        {!!reasons.ledger?.causes.length && (
          <div>
            <p className="font-medium">Loss reasons since {reasons.ledger.since} ({reasons.ledger.trades} trades)</p>
            <ul className="list-disc pl-5">
              {reasons.ledger.causes.map((c) => (
                <li key={c.cause}>
                  {c.label}: {c.n}, <span className={colour(c.total_r)}>{r(c.total_r)}</span>, in {c.weeks_seen} week{c.weeks_seen === 1 ? "" : "s"}
                  {c.share_before_pct !== null && c.share_last_4_weeks_pct !== null &&
                    ` · ${c.share_last_4_weeks_pct}% of losses in the last 4 weeks, ${c.share_before_pct}% before`}
                </li>
              ))}
            </ul>
          </div>
        )}
        <div>
          <p className="font-medium">Possible bugs</p>
          {reasons.odd_data?.length ? (
            <ul className="list-disc pl-5 text-amber-600">
              {reasons.odd_data.map((o) => <li key={o.what}>{o.what}: {o.examples.join(", ")}</li>)}
            </ul>
          ) : (
            <p className="text-emerald-600">None found.</p>
          )}
        </div>
      </CardContent>
    </Card>
  );
}
