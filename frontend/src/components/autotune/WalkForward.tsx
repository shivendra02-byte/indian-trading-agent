// Walk-forward views on the Auto-Tune page (17 Dec 2026): fold visualizer, parameter shift table, illusion vs reality.

export type Stats = {
  trades: number;
  win_rate?: number;
  avg_r?: number;
  total_r?: number;
  profit_factor?: number | null;
  max_drawdown_r?: number;
};
type Round = { from: string; to: string; label: string; tuned: Stats; live: Stats; past?: Stats; live_past?: Stats };
type Fold = { from: string; to: string; status: "counted" | "few" | "coming"; trades: number };
type Shift = { setting: string; live: string; rounds: { value: string; changed: boolean }[] };
type Illusion = { before: number; after: number; live_before: number; live_after: number; promised: number; delivered: number };
export type Walk = {
  enough: boolean;
  text: string;
  min_trades?: number;
  rounds: Round[];
  tuned?: Stats;
  live?: Stats;
  began?: string;
  folds?: Fold[];
  shift?: Shift[];
  illusion?: Illusion | null;
};

export const signed = (v: number | null | undefined, digits = 3) =>
  v === null || v === undefined ? "–" : `${v > 0 ? "+" : ""}${v.toFixed(digits)}`;
export const tone = (v: number | null | undefined) =>
  !v ? "" : v > 0 ? "text-green-600 dark:text-green-400" : "text-red-600 dark:text-red-400";

export function Cells({ s }: { s?: Stats }) {
  return (
    <>
      <td className="py-1 pr-3 text-right">{s?.trades ?? "–"}</td>
      <td className={`py-1 pr-3 text-right ${tone(s?.avg_r)}`}>{signed(s?.avg_r)}</td>
    </>
  );
}

// Light blue = the trades a choice was made on, dark blue = the trades that came after. Same in both charts.
const BEFORE = "bg-[#84b9f3] dark:bg-[#1757ac]";
const AFTER = "bg-[#1b64be] dark:bg-[#6aabf1]";
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const month = (d: string) => `${MONTHS[Number(d.slice(5, 7)) - 1]} ${d.slice(0, 4)}`;
const span = (x: { from: string; to: string }) => `${month(x.from)} – ${month(x.to)}`;

function Key({ items }: { items: [string, string][] }) {
  return (
    <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
      {items.map(([swatch, name]) => (
        <span key={name} className="flex items-center gap-1.5">
          <span className={`h-2.5 w-2.5 rounded-sm ${swatch}`} />
          {name}
        </span>
      ))}
    </div>
  );
}

const FOLD_STYLE: Record<Fold["status"], string> = {
  counted: AFTER,
  few: "border border-muted-foreground bg-muted",
  coming: "border border-dashed border-muted-foreground",
};

function FoldVisualizer({ began, folds, least }: { began: string; folds: Fold[]; least?: number }) {
  const t0 = Date.parse(began);
  const t1 = Math.max(...folds.map((f) => Date.parse(f.to)));
  const at = (d: string) => (100 * (Date.parse(d) - t0)) / (t1 - t0);
  const has = (s: Fold["status"]) => folds.some((f) => f.status === s);
  const note = (f: Fold) =>
    f.status === "coming" ? "not finished" : `${f.trades} trades${f.status === "few" ? ", too few" : ""}`;
  return (
    <section className="space-y-2">
      <h4 className="font-medium">Fold visualizer</h4>
      <Key items={[
        [BEFORE, "Learns from"],
        ...(has("counted") ? [[FOLD_STYLE.counted, "Tested on"] as [string, string]] : []),
        ...(has("few") ? [[FOLD_STYLE.few, `Under ${least ?? 20} trades, not counted`] as [string, string]] : []),
        ...(has("coming") ? [[FOLD_STYLE.coming, "Still to come"] as [string, string]] : []),
      ]} />
      <ol className="space-y-2">
        {folds.map((f) => (
          <li key={f.from}>
            <div className="flex flex-wrap justify-between gap-x-3 text-xs">
              <span>{span(f)}</span>
              <span className="text-muted-foreground">{note(f)}</span>
            </div>
            <div className="relative mt-1 h-3" title={`Learns from ${month(began)} up to ${f.from}, tested ${f.from} to ${f.to}: ${note(f)}`}>
              <span className={`absolute inset-y-0 left-0 rounded-sm ${BEFORE}`} style={{ width: `calc(${at(f.from)}% - 2px)` }} />
              <span className={`absolute inset-y-0 rounded-sm ${FOLD_STYLE[f.status]}`}
                    style={{ left: `${at(f.from)}%`, width: `${at(f.to) - at(f.from)}%` }} />
            </div>
          </li>
        ))}
      </ol>
      <div className="flex justify-between text-xs text-muted-foreground">
        <span>{month(began)}</span>
        <span>{month(new Date(t1).toISOString())}</span>
      </div>
    </section>
  );
}

function ShiftTable({ rounds, shift }: { rounds: Round[]; shift: Shift[] }) {
  const moves = rounds.slice(1).filter((r, i) => r.label !== rounds[i].label).length;
  return (
    <section className="space-y-2">
      <h4 className="font-medium">Parameter shift</h4>
      {shift.length ? (
        <>
          <p className="text-muted-foreground">
            The choice changed {moves} of {rounds.length - 1} times. A setting that keeps moving is a sign of chasing noise.
          </p>
          <div className="overflow-x-auto">
            <table className="w-full">
              <thead className="text-xs text-muted-foreground">
                <tr className="border-b text-left">
                  <th className="py-1 pr-3">Setting</th>
                  <th className="py-1 pr-3">Live now</th>
                  {rounds.map((r) => <th key={r.from} className="py-1 pr-3">{span(r)}</th>)}
                </tr>
              </thead>
              <tbody>
                {shift.map((s) => (
                  <tr key={s.setting} className="border-b last:border-0">
                    <td className="min-w-28 !whitespace-normal py-1 pr-3">{s.setting}</td>
                    <td className="min-w-24 !whitespace-normal py-1 pr-3">{s.live}</td>
                    {s.rounds.map((c, i) => (
                      <td key={rounds[i].from} className="min-w-28 !whitespace-normal py-1 pr-3">
                        {c.changed ? (
                          <span className="rounded bg-amber-100 px-1.5 py-0.5 font-medium text-amber-900 dark:bg-amber-950 dark:text-amber-200">
                            {c.value}
                          </span>
                        ) : (
                          <span className="text-muted-foreground">same</span>
                        )}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      ) : (
        <p className="text-muted-foreground">No setting moved: the live rules were the choice in every round.</p>
      )}
    </section>
  );
}

function Bar({ v, lo, hi, color, name }: { v: number; lo: number; hi: number; color: string; name: string }) {
  const at = (x: number) => (100 * (x - lo)) / (hi - lo);
  return (
    <div className="flex items-center gap-2" title={`${name}: ${signed(v)}R a trade`}>
      <div className="relative h-3 flex-1">
        <span className="absolute -inset-y-0.5 w-px bg-muted-foreground" style={{ left: `${at(0)}%` }} />
        <span className={`absolute inset-y-0 rounded-sm ${color}`}
              style={{ left: `${at(Math.min(v, 0))}%`, width: `max(2px, ${Math.abs(at(v) - at(0))}%)` }} />
      </div>
      <span className="w-14 text-right text-xs tabular-nums">{signed(v, 2)}R</span>
    </div>
  );
}

function IllusionVsReality({ rounds, x }: { rounds: Round[]; x: Illusion }) {
  const rows = [
    ...rounds.map((r) => ({ key: r.from, name: span(r), note: r.label, before: r.past?.avg_r, after: r.tuned.avg_r })),
    { key: "all", name: "All periods, re-tuned", note: "", before: x.before, after: x.after },
    { key: "live", name: "All periods, live rules", note: "", before: x.live_before, after: x.live_after },
  ];
  const values = rows.flatMap((r) => [r.before ?? 0, r.after ?? 0]);
  const lo = Math.min(0, ...values);
  const hi = Math.max(0, ...values, lo + 0.01);
  return (
    <section className="space-y-2">
      <h4 className="font-medium">Illusion vs reality</h4>
      <Key items={[[BEFORE, "While tuning"], [AFTER, "Afterwards"]]} />
      <div className="space-y-2">
        {rows.map((r) => (
          <div key={r.key} className={r.key === "all" ? "border-t pt-2" : ""}>
            <div className="text-xs">
              {r.name} {r.note && <span className="text-muted-foreground">· {r.note}</span>}
            </div>
            {r.before !== undefined && <Bar v={r.before} lo={lo} hi={hi} color={BEFORE} name="While tuning" />}
            {r.after !== undefined && <Bar v={r.after} lo={lo} hi={hi} color={AFTER} name="Afterwards" />}
          </div>
        ))}
      </div>
      <p>
        Advantage over your live rules: <span className="font-medium">{signed(x.promised, 2)}R</span> a trade while tuning,{" "}
        <span className="font-medium">{signed(x.delivered, 2)}R</span> afterwards.
      </p>
    </section>
  );
}

export function WalkForward({ w }: { w: Walk }) {
  const folds = !!w.began && !!w.folds?.length && <FoldVisualizer began={w.began} folds={w.folds} least={w.min_trades} />;
  return (
    <div className="space-y-5 rounded border p-3 text-sm">
      <div className="space-y-1">
        <h3 className="font-medium">Walk-forward</h3>
        <p>{w.text}</p>
      </div>
      {w.enough ? (
        <>
          <div className="grid gap-6 lg:grid-cols-2">
            {folds}
            {w.illusion && <IllusionVsReality rounds={w.rounds} x={w.illusion} />}
          </div>
          {w.shift && <ShiftTable rounds={w.rounds} shift={w.shift} />}
          <details>
            <summary className="cursor-pointer font-medium">All numbers</summary>
            <div className="mt-2 overflow-x-auto">
              <table className="w-full">
                <thead className="text-xs text-muted-foreground">
                  <tr className="border-b text-right">
                    <th className="py-1 pr-3 text-left">Test period</th>
                    <th className="py-1 pr-3 text-left">Chosen on earlier trades</th>
                    <th className="py-1 pr-3">Earlier trades</th>
                    <th className="py-1 pr-3">Avg R</th>
                    <th className="py-1 pr-3">Trades after</th>
                    <th className="py-1 pr-3">Avg R</th>
                    <th className="py-1 pr-3">Live trades after</th>
                    <th className="py-1 pr-3">Avg R</th>
                  </tr>
                </thead>
                <tbody>
                  {w.rounds.map((x) => (
                    <tr key={x.from} className="border-b">
                      <td className="py-1 pr-3">{span(x)}</td>
                      <td className="min-w-40 !whitespace-normal py-1 pr-3">{x.label}</td>
                      <Cells s={x.past} />
                      <Cells s={x.tuned} />
                      <Cells s={x.live} />
                    </tr>
                  ))}
                  <tr className="font-medium">
                    <td className="py-1 pr-3">All test periods</td>
                    <td colSpan={3} />
                    <Cells s={w.tuned} />
                    <Cells s={w.live} />
                  </tr>
                </tbody>
              </table>
            </div>
          </details>
          <p className="text-xs text-muted-foreground">
            Each round chooses on closed trades from before its period, then counts only that period. AI suggestions are left out. For
            information only: it doesn&apos;t change the checks below.
          </p>
        </>
      ) : (
        folds
      )}
    </div>
  );
}
