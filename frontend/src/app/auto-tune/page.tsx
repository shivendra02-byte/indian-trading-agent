"use client";

import { Fragment, useCallback, useEffect, useState } from "react";
import { CheckCircle2, ExternalLink, Loader2, RefreshCw, SlidersHorizontal, Square, XCircle } from "lucide-react";
import { toast } from "sonner";
import {
  approveAutoTuneShadow,
  cancelAutoTune,
  getAutoTune,
  getAutoTuneRun,
  makeAutoTuneLive,
  saveAutoTuneToken,
  startAutoTune,
  stopAutoTuneShadow,
  updateAutoTuneShadow,
} from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { errorMessage } from "@/lib/utils";

// Auto-Tune (17 Dec 2026). Backtests only: a live rule changes when you merge the pull request and update the server.

type Stats = {
  trades: number;
  win_rate?: number;
  avg_r?: number;
  total_r?: number;
  profit_factor?: number | null;
  max_drawdown_r?: number;
};
type Result = { all: Stats; train: Stats; test: Stats };
type Version = {
  key: string;
  label: string;
  source: "fixed" | "ai";
  part?: "entry" | "exit";
  reason?: string;
  error?: string;
  result?: Result;
};
type Verdict = {
  passed: boolean;
  text: string;
  version?: string;
  label?: string;
  checks?: { check: string; ok: boolean; detail: string }[];
  tried?: number;
  luck_r?: number | null;
  not_live_reason?: string | null;
};
type Walk = {
  enough: boolean;
  text: string;
  rounds: { from: string; to: string; label: string; tuned: Stats; live: Stats }[];
  tuned?: Stats;
  live?: Stats;
};
type Group = { name: string; train: Stats; test: Stats };
type Review = { earns: string; loses: string; weakest: string; ideas: { idea: string; why: string }[] };
type StrategyResult = {
  label: string;
  start: string;
  split: string;
  baseline: Result | null;
  versions: Version[];
  groups?: Record<string, Group[]>;
  walk?: Walk;
  error?: string;
  verdict?: Verdict;
};
type Run = {
  id: number;
  created_at: string;
  status: string;
  progress: string | null;
  finished_at: string | null;
  results?: Record<string, StrategyResult> | null;
  ai?: { status: string; model?: string; suggestions: unknown[]; refused?: unknown[]; reviews?: Record<string, Review> } | null;
};
type Challenger = {
  id: number;
  strategy_label: string;
  label: string;
  status: string;
  from_date: string;
  live_result: Stats | null;
  challenger_result: Stats | null;
  updated_at: string | null;
  error: string | null;
  pr_url: string | null;
  ready: boolean;
  why: string | null;
  needed: number;
};
type Overview = {
  runs: Run[];
  latest: Run | null;
  challengers: Challenger[];
  strategies: { key: string; label: string }[];
  github_ready: boolean;
  busy: string | null;
};

const STATUS: Record<string, string> = { shadow: "in shadow", pull_request: "pull request open", stopped: "stopped" };

const num = (v: number | null | undefined, digits = 2) => (v === null || v === undefined ? "–" : v.toFixed(digits));
const signed = (v: number | null | undefined, digits = 3) =>
  v === null || v === undefined ? "–" : `${v > 0 ? "+" : ""}${v.toFixed(digits)}`;
const tone = (v: number | null | undefined) =>
  !v ? "" : v > 0 ? "text-green-600 dark:text-green-400" : "text-red-600 dark:text-red-400";

function Cells({ s }: { s?: Stats }) {
  return (
    <>
      <td className="py-1 pr-3 text-right">{s?.trades ?? "–"}</td>
      <td className={`py-1 pr-3 text-right ${tone(s?.avg_r)}`}>{signed(s?.avg_r)}</td>
    </>
  );
}

function VersionRow({ name, note, r, error, strong }: { name: string; note?: string; r?: Result | null; error?: string; strong?: boolean }) {
  return (
    <tr className={`border-b last:border-0 ${strong ? "font-medium" : ""}`}>
      <td className="min-w-36 max-w-40 !whitespace-normal py-1 pr-3 sm:max-w-none">
        {name}
        {note && <div className="text-xs font-normal text-muted-foreground">{note}</div>}
        {error && <div className="text-xs font-normal text-red-600 dark:text-red-400">{error}</div>}
      </td>
      <Cells s={r?.train} />
      <Cells s={r?.test} />
      <td className="py-1 pr-3 text-right">{num(r?.all.win_rate, 0)}</td>
      <td className={`py-1 pr-3 text-right ${tone(r?.all.total_r)}`}>{signed(r?.all.total_r, 1)}</td>
      <td className="py-1 pr-3 text-right">{num(r?.all.profit_factor)}</td>
      <td className="py-1 text-right">{num(r?.all.max_drawdown_r, 1)}</td>
    </tr>
  );
}

function GroupTables({ groups }: { groups: Record<string, Group[]> }) {
  return (
    <details className="text-sm">
      <summary className="cursor-pointer font-medium">Where the live rules won and lost</summary>
      <div className="mt-2 grid gap-4 lg:grid-cols-2">
        {Object.entries(groups).map(([name, rows]) => (
          <div key={name} className="overflow-x-auto">
            <table className="w-full">
              <thead className="text-xs text-muted-foreground">
                <tr className="border-b text-right">
                  <th className="py-1 pr-3 text-left">{name}</th>
                  <th className="py-1 pr-3">Trades before</th>
                  <th className="py-1 pr-3">Avg R</th>
                  <th className="py-1 pr-3">Trades after</th>
                  <th className="py-1 pr-3">Avg R</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((g) => (
                  <tr key={g.name} className="border-b last:border-0">
                    <td className="!whitespace-normal py-1 pr-3">{g.name}</td>
                    <Cells s={g.train} />
                    <Cells s={g.test} />
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ))}
      </div>
    </details>
  );
}

function AiReview({ v }: { v: Review }) {
  const parts = [["What earns", v.earns], ["What loses", v.loses], ["Weakest part", v.weakest]].filter((p) => p[1]);
  return (
    <div className="space-y-2 rounded border p-3 text-sm">
      <p className="font-medium">AI review</p>
      {parts.map(([name, text]) => (
        <p key={name}>
          <span className="text-muted-foreground">{name}: </span>
          {text}
        </p>
      ))}
      {!!v.ideas.length && (
        <>
          <p className="font-medium">Ideas that need a new rule (not tested)</p>
          <ul className="list-disc space-y-1 pl-5">
            {v.ideas.map((i) => (
              <li key={i.idea}>
                {i.idea} <span className="text-muted-foreground">{i.why}</span>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

function WalkForward({ w }: { w: Walk }) {
  if (!w.enough) {
    return (
      <p className="text-sm">
        <span className="font-medium">Walk-forward:</span> <span className="text-muted-foreground">{w.text}</span>
      </p>
    );
  }
  return (
    <div className="space-y-2 rounded border p-3 text-sm">
      <p className="font-medium">Walk-forward</p>
      <p>{w.text}</p>
      <div className="overflow-x-auto">
        <table className="w-full">
          <thead className="text-xs text-muted-foreground">
            <tr className="border-b text-right">
              <th className="py-1 pr-3 text-left">Test period</th>
              <th className="py-1 pr-3 text-left">Chosen on earlier trades</th>
              <th className="py-1 pr-3">Trades</th>
              <th className="py-1 pr-3">Avg R</th>
              <th className="py-1 pr-3">Live trades</th>
              <th className="py-1 pr-3">Live avg R</th>
            </tr>
          </thead>
          <tbody>
            {w.rounds.map((x) => (
              <tr key={x.from} className="border-b">
                <td className="py-1 pr-3">{x.from.slice(0, 7)} to {x.to.slice(0, 7)}</td>
                <td className="min-w-40 !whitespace-normal py-1 pr-3">{x.label}</td>
                <Cells s={x.tuned} />
                <Cells s={x.live} />
              </tr>
            ))}
            <tr className="font-medium">
              <td className="py-1 pr-3">All test periods</td>
              <td />
              <Cells s={w.tuned} />
              <Cells s={w.live} />
            </tr>
          </tbody>
        </table>
      </div>
      <p className="text-xs text-muted-foreground">
        Each round chooses on closed trades from before its period, then counts only that period. AI suggestions are left out. For
        information only: it doesn&apos;t change the checks below.
      </p>
    </div>
  );
}

const PARTS = [
  { title: "Entry and setup changes", has: (x: Version) => x.source !== "ai" && x.part === "entry" },
  { title: "Stop and target changes", has: (x: Version) => x.source !== "ai" && x.part !== "entry" },
  { title: "AI suggestions", has: (x: Version) => x.source === "ai" },
];

function StrategyCard({ r, review, onShadow, busy }: { r: StrategyResult; review?: Review; onShadow: () => void; busy: boolean }) {
  const v = r.verdict;
  return (
    <Card>
      <CardHeader className="pb-2">
        <div className="flex flex-wrap items-center gap-2">
          <CardTitle className="text-base">{r.label}</CardTitle>
          {v && <Badge variant={v.passed ? "default" : "secondary"}>{v.passed ? "improvement found" : "keep live rules"}</Badge>}
        </div>
        <p className="text-xs text-muted-foreground">
          From {r.start}. The best version is chosen on trades before {r.split}, then judged on the trades after it.
        </p>
      </CardHeader>
      <CardContent className="space-y-3">
        {r.error && <p className="text-sm text-red-600 dark:text-red-400">{r.error}</p>}
        {r.baseline && (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="text-xs text-muted-foreground">
                <tr className="text-left">
                  <th />
                  <th colSpan={2} className="pr-3 text-right font-medium">Before split</th>
                  <th colSpan={2} className="pr-3 text-right font-medium">After split</th>
                  <th colSpan={4} className="text-right font-medium">All trades</th>
                </tr>
                <tr className="border-b text-right">
                  <th className="py-1 pr-3 text-left">Version</th>
                  <th className="py-1 pr-3">Trades</th>
                  <th className="py-1 pr-3">Avg R</th>
                  <th className="py-1 pr-3">Trades</th>
                  <th className="py-1 pr-3">Avg R</th>
                  <th className="py-1 pr-3">Win %</th>
                  <th className="py-1 pr-3">Total R</th>
                  <th className="py-1 pr-3">PF</th>
                  <th className="py-1">Max DD R</th>
                </tr>
              </thead>
              <tbody>
                <VersionRow name="Live rules (baseline)" r={r.baseline} strong />
                {PARTS.map((p) => ({ ...p, rows: r.versions.filter(p.has) }))
                  .filter((p) => p.rows.length)
                  .map((p) => (
                    <Fragment key={p.title}>
                      <tr>
                        <td colSpan={9} className="pb-1 pt-3 text-xs font-medium text-muted-foreground">{p.title}</td>
                      </tr>
                      {p.rows.map((x) => (
                        <VersionRow key={x.key} name={x.label} note={x.reason} r={x.result} error={x.error}
                                    strong={x.key === v?.version} />
                      ))}
                    </Fragment>
                  ))}
              </tbody>
            </table>
          </div>
        )}
        {!!Object.keys(r.groups ?? {}).length && <GroupTables groups={r.groups ?? {}} />}
        {r.walk && <WalkForward w={r.walk} />}
        {review && <AiReview v={review} />}
        {v && (
          <div className="space-y-2 rounded border p-3 text-sm">
            {v.label && <p className="font-medium">Best before the split: {v.label}</p>}
            <p>{v.text}</p>
            {v.checks && (
              <ul className="space-y-1">
                {v.checks.map((c) => (
                  <li key={c.check} className="flex items-start gap-2">
                    {c.ok ? (
                      <CheckCircle2 aria-label="passed" className="mt-0.5 h-4 w-4 shrink-0 text-green-600" />
                    ) : (
                      <XCircle aria-label="failed" className="mt-0.5 h-4 w-4 shrink-0 text-red-600" />
                    )}
                    <span>
                      {c.check} <span className="text-muted-foreground">({c.detail})</span>
                    </span>
                  </li>
                ))}
              </ul>
            )}
            {v.luck_r != null && (
              <p className="text-xs text-muted-foreground">
                {v.tried} versions of this strategy tried so far. With no edge at all, the best of them could still show about
                +{num(v.luck_r)}R a trade by luck.
              </p>
            )}
            {v.passed && (
              <div className="flex flex-wrap items-center gap-3">
                <Button size="sm" onClick={onShadow} disabled={busy}>Approve for shadow</Button>
                {v.not_live_reason && <span className="text-xs text-muted-foreground">Shadow only: {v.not_live_reason}.</span>}
              </div>
            )}
          </div>
        )}
      </CardContent>
    </Card>
  );
}

function ChallengerRow({ c, act, busy }: { c: Challenger; act: (what: "live" | "stop", c: Challenger) => void; busy: boolean }) {
  const side = (name: string, s: Stats | null) => (
    <div>
      <span className="text-muted-foreground">{name}: </span>
      {s?.trades ? (
        <>
          {s.trades} trades, <span className={tone(s.avg_r)}>{signed(s.avg_r)}R</span> each
        </>
      ) : (
        "no closed trades yet"
      )}
    </div>
  );
  return (
    <div className="space-y-2 border-b pb-3 text-sm last:border-0 last:pb-0">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium">{c.strategy_label}</span>
        <Badge variant="secondary">{STATUS[c.status] ?? c.status}</Badge>
      </div>
      <p>{c.label}</p>
      <div className="grid gap-1 sm:grid-cols-2">
        {side("New version", c.challenger_result)}
        {side("Live rules", c.live_result)}
      </div>
      <p className="text-xs text-muted-foreground">
        Since {c.from_date}
        {c.updated_at ? ` · updated ${c.updated_at.slice(0, 16)}` : " · not updated yet"}
      </p>
      {c.error && <p className="text-xs text-red-600 dark:text-red-400">{c.error}</p>}
      {c.pr_url && (
        <a href={c.pr_url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-primary underline">
          Review and merge on GitHub <ExternalLink className="h-3 w-3" />
        </a>
      )}
      {c.status === "shadow" && (
        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" onClick={() => act("live", c)} disabled={!c.ready || busy}>Make live</Button>
          <Button size="sm" variant="outline" onClick={() => act("stop", c)} disabled={busy}>Stop shadow</Button>
          {c.why && <span className="text-xs text-muted-foreground">Make live is off: {c.why}.</span>}
        </div>
      )}
    </div>
  );
}

export default function AutoTunePage() {
  const [data, setData] = useState<Overview | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [shown, setShown] = useState<Run | null>(null);      // an older run picked from the list
  const [off, setOff] = useState<string[]>([]);              // strategies left out
  const [useAi, setUseAi] = useState(true);
  const [busy, setBusy] = useState(false);
  const [token, setToken] = useState("");

  const load = useCallback(() => {
    getAutoTune()
      .then((r) => {
        setData(r as Overview);
        setFailed(null);
      })
      .catch((e) => setFailed(errorMessage(e, "Could not load Auto-Tune")));
  }, []);
  useEffect(() => {
    load();
  }, [load]);

  const running = data?.latest?.status === "running";
  const refreshing = !running && !!data?.busy;
  useEffect(() => {
    if (!running && !refreshing) return;
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, [running, refreshing, load]);

  const act = async (fn: () => Promise<unknown>, ok: string, bad: string) => {
    setBusy(true);
    try {
      const res = await fn();
      toast.success(ok);
      load();
      return res;
    } catch (e) {
      toast.error(errorMessage(e, bad));
    } finally {
      setBusy(false);
    }
  };

  const start = () => {
    setShown(null);
    const keys = (data?.strategies ?? []).map((s) => s.key).filter((k) => !off.includes(k));
    act(() => startAutoTune({ strategies: keys, use_ai: useAi }), "Auto-Tune started. You can leave this page; with Telegram set up, the results are sent there.",
        "Could not start Auto-Tune");
  };
  const challenger = (what: "live" | "stop", c: Challenger) =>
    what === "live"
      ? act(() => makeAutoTuneLive(c.id), "Pull request opened. Merge it, then run sudo ita-update.", "Could not open the pull request")
      : act(() => stopAutoTuneShadow(c.id), "Shadow stopped", "Could not stop it");
  const refresh = async () => {
    const res = (await act(updateAutoTuneShadow, "Updating the shadow results", "Could not update")) as
      | { status: string; reason?: string }
      | undefined;
    if (res?.status === "busy") toast.error(res.reason ?? "Another backtest is running");
  };

  const run = shown ?? data?.latest ?? null;
  return (
    <div className="space-y-6 p-4 sm:p-6">
      <div>
        <h1 className="text-2xl font-bold">Auto-Tune</h1>
        <p className="max-w-3xl text-sm text-muted-foreground">
          Backtests each strategy with its live rules, tries small changes to the entry, stop and target, and keeps only what still works on trades it was not
          tuned on. Your live rules change only when you merge a pull request.
        </p>
      </div>
      {failed && <p className="text-sm text-red-600 dark:text-red-400">{failed}</p>}

      <Card>
        <CardContent className="space-y-4 pt-6">
          <fieldset className="grid gap-x-6 gap-y-2 text-sm sm:grid-cols-2" disabled={running}>
            <legend className="sr-only">Strategies to test</legend>
            {(data?.strategies ?? []).map((s) => (
              <label key={s.key} className="flex items-center gap-2">
                <input type="checkbox" checked={!off.includes(s.key)}
                       onChange={(e) => setOff(e.target.checked ? off.filter((k) => k !== s.key) : [...off, s.key])} />
                {s.label}
              </label>
            ))}
          </fieldset>
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={useAi} onChange={(e) => setUseAi(e.target.checked)} disabled={running} />
            Let the AI review each setup and its results, and suggest changes to test (one AI call per strategy)
          </label>
          <div className="flex flex-wrap items-center gap-3">
            <Button onClick={start} disabled={busy || running || !data || off.length === data.strategies.length}>
              {running ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : <SlidersHorizontal className="mr-1 h-4 w-4" />}
              {running ? "Running…" : "Auto-Tune"}
            </Button>
            {running && (
              <Button variant="outline" onClick={() => act(cancelAutoTune, "Stopping", "Could not stop")} disabled={busy}>
                <Square className="mr-1 h-3 w-3" /> Stop
              </Button>
            )}
            <span className="text-xs text-muted-foreground" role="status">
              {running ? data?.latest?.progress : "A full run can take hours and uses the server heavily. Start it after the market closes."}
            </span>
          </div>
        </CardContent>
      </Card>

      {!!data?.challengers.length && (
        <Card>
          <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2 pb-2">
            <CardTitle className="text-base">Waiting for your decision</CardTitle>
            <Button size="sm" variant="outline" onClick={refresh} disabled={busy || !!data.busy}>
              <RefreshCw className={`mr-1 h-4 w-4 ${refreshing ? "animate-spin" : ""}`} /> Update shadow results
            </Button>
          </CardHeader>
          <CardContent className="space-y-3">
            {data.challengers.map((c) => <ChallengerRow key={c.id} c={c} act={challenger} busy={busy} />)}
            {!data.github_ready && (
              <form className="flex flex-wrap items-end gap-2 border-t pt-3 text-sm"
                    onSubmit={(e) => {
                      e.preventDefault();
                      act(() => saveAutoTuneToken(token), "GitHub token saved", "Could not save the token").then(() => setToken(""));
                    }}>
                <label className="flex flex-col gap-1">
                  <span className="text-xs text-muted-foreground">
                    GitHub token for Make live (this repo only; Contents and Pull requests: read and write)
                  </span>
                  <input type="password" autoComplete="off" className="w-full rounded border bg-background px-2 py-1 sm:w-80" value={token}
                         onChange={(e) => setToken(e.target.value)} />
                </label>
                <Button size="sm" type="submit" disabled={!token || busy}>Save token</Button>
              </form>
            )}
          </CardContent>
        </Card>
      )}

      {run && (
        <div className="flex flex-wrap items-center gap-3 text-sm">
          <label className="flex items-center gap-2">
            <span className="text-muted-foreground">Run</span>
            <select className="rounded border bg-background px-2 py-1" value={run.id}
                    onChange={(e) => {
                      const id = Number(e.target.value);
                      if (id === data?.latest?.id) setShown(null);
                      else getAutoTuneRun(id).then((r) => setShown(r as Run)).catch((x) => toast.error(errorMessage(x, "Could not load the run")));
                    }}>
              {(data?.runs ?? []).map((r) => (
                <option key={r.id} value={r.id}>#{r.id} · {r.created_at.slice(0, 16)} · {r.status}</option>
              ))}
            </select>
          </label>
          {run.ai && (
            <span className="text-xs text-muted-foreground">
              {run.ai.status === "ok"
                ? `AI (${run.ai.model}): ${run.ai.suggestions.length} suggestions tested, ${run.ai.refused?.length ?? 0} refused`
                : `AI review ${run.ai.status}`}
            </span>
          )}
          {["error", "cancelled", "interrupted"].includes(run.status) && <span className="text-xs">{run.progress}</span>}
        </div>
      )}
      {Object.entries(run?.results ?? {}).map(([key, r]) => (
        <StrategyCard key={key} r={r} review={run?.ai?.reviews?.[key]} busy={busy}
                      onShadow={() => run && act(() => approveAutoTuneShadow(run.id, key), "In shadow from today", "Could not start shadow")} />
      ))}
      {data && !run && <p className="text-sm text-muted-foreground">No runs yet. Press Auto-Tune to make the first baseline.</p>}
    </div>
  );
}
