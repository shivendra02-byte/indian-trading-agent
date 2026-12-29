"use client";

// "Why no trade" card on the Trade Journal (asked 2 Dec 2026): for the chosen period, how far each
// scan's candidates got (checked → valid → shortlisted) and what stopped them, then for each live
// book what the AI panel did. Data: GET /api/journal/funnel (backend/journal/funnel.py).

import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";

type Reason = { reason: string; count: number };
export type FunnelScan = {
  segment: string;
  label: string;
  shadow: boolean;
  runs_ok: number;
  runs_other: Record<string, number>;
  last_run: string | null;
  checked: number;
  valid: number;
  valid_shadow: number;
  shortlisted: number;
  top_reasons: Reason[];
};
export type FunnelBook = {
  segment: string;
  label: string;
  candidates: number;
  shortlisted: number;
  sent_to_ai: number;
  approved: number;
  ai_rejected: number;
  ai_error: number;
  not_sent: number;
  alerted: number;
  not_sent_reasons: Reason[];
  ai_rejections: { symbol: string; at: string; setup: string; reason: string }[];
};
export type Funnel = { date_from: string; date_to: string; scans: FunnelScan[]; books: FunnelBook[] };

function Step({ label, n, warn }: { label: string; n: number; warn?: boolean }) {
  return (
    <span className="whitespace-nowrap">
      {label} <span className={`font-semibold ${warn ? "text-amber-600" : ""}`}>{n}</span>
    </span>
  );
}

function Reasons({ title, items }: { title: string; items: Reason[] }) {
  if (!items.length) return null;
  return (
    <details className="mt-1 text-[11px] leading-snug">
      <summary className="cursor-pointer select-none text-muted-foreground">{title}</summary>
      <ul className="mt-1 space-y-0.5">
        {items.map((r) => (
          <li key={r.reason} className="flex gap-2">
            <span className="w-10 shrink-0 text-right tabular-nums">{r.count}</span>
            <span>{r.reason}</span>
          </li>
        ))}
      </ul>
    </details>
  );
}

export function WhyNoTrade({ funnel, rangeLabel }: { funnel: Funnel | null; rangeLabel: string }) {
  if (!funnel) return null;
  const live = funnel.scans.filter((s) => !s.shadow);
  const shadow = funnel.scans.filter((s) => s.shadow);
  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="text-sm">Why no trade? <span className="font-normal text-muted-foreground">({rangeLabel})</span></CardTitle>
        <p className="text-xs text-muted-foreground">
          Each scan: setups checked → valid → shortlisted. Each live book: what the AI panel did with the shortlist.
          &quot;#&quot; in a reason stands for the numbers, so the same reason groups together.
        </p>
      </CardHeader>
      <CardContent className="space-y-3 text-xs">
        {live.length === 0 && <p className="text-muted-foreground">No live scan ran in this period.</p>}
        {live.map((s) => (
          <div key={s.segment} className="border-b pb-2 last:border-0">
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
              <span className="font-medium">{s.label}</span>
              <Step label="scans" n={s.runs_ok} />
              {Object.entries(s.runs_other).map(([k, v]) => (
                <Badge key={k} variant="outline" className="text-amber-600">{k} {v}</Badge>
              ))}
              <span className="text-muted-foreground">·</span>
              <Step label="checked" n={s.checked} />
              <span className="text-muted-foreground">→</span>
              <Step label="valid" n={s.valid} warn={s.checked > 0 && s.valid === 0} />
              <span className="text-muted-foreground">→</span>
              <Step label="shortlisted" n={s.shortlisted} warn={s.valid > 0 && s.shortlisted === 0} />
              {s.valid_shadow > 0 && <span className="text-muted-foreground">(+{s.valid_shadow} research)</span>}
            </div>
            <Reasons title="Top reasons setups were rejected" items={s.top_reasons} />
          </div>
        ))}
        {funnel.books.map((b) => (
          <div key={b.segment} className="border-b pb-2 last:border-0">
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
              <span className="font-medium">{b.label} book</span>
              <Step label="shortlisted" n={b.shortlisted} />
              <span className="text-muted-foreground">→</span>
              <Step label="sent to AI" n={b.sent_to_ai} warn={b.shortlisted > 0 && b.sent_to_ai === 0} />
              <span className="text-muted-foreground">→</span>
              <Step label="approved" n={b.approved} />
              <Step label="AI rejected" n={b.ai_rejected} />
              {b.ai_error > 0 && <Step label="AI errors" n={b.ai_error} warn />}
              <Step label="not sent" n={b.not_sent} warn={b.not_sent > 0} />
              <span className="text-muted-foreground">·</span>
              <Step label="alerted to you" n={b.alerted} />
            </div>
            <Reasons title="Why shortlisted trades weren't sent to the AI" items={b.not_sent_reasons} />
            {b.ai_rejections.length > 0 && (
              <details className="mt-1 text-[11px] leading-snug">
                <summary className="cursor-pointer select-none text-muted-foreground">Latest AI rejections</summary>
                <ul className="mt-1 space-y-1">
                  {b.ai_rejections.map((r) => (
                    <li key={`${r.symbol}-${r.at}`}>
                      <span className="font-medium">{r.symbol}</span>{" "}
                      <span className="text-muted-foreground">{r.at.replace("T", " ").slice(0, 16)} · {r.setup}</span>
                      <br />{r.reason}
                    </li>
                  ))}
                </ul>
              </details>
            )}
          </div>
        ))}
        {shadow.length > 0 && (
          <p className="text-muted-foreground">
            Research scans (tracked only, never alerted):{" "}
            {shadow.map((s) => `${s.label} ${s.valid + s.valid_shadow} valid of ${s.checked}`).join(" · ")}
          </p>
        )}
      </CardContent>
    </Card>
  );
}
