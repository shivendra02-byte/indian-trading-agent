"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Image from "next/image";
import { Check, Image as ImageIcon, Loader2, Play, Plus, RotateCcw, Trash2, Upload } from "lucide-react";
import { toast } from "sonner";
import {
  addChartMark, deleteChartMark, rereadChartMark, editChartMark, getChartLearningStatus, getChartMarkImage, getChartMarks,
  getChartStudies, getChartStudy, startChartStudy, uploadChartScreenshot, type ChartMarkFields,
} from "@/lib/api";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { errorMessage } from "@/lib/utils";

type Timeframe = "1h" | "4h" | "day" | "week";
type Mark = {
  id: number; created_at: string; status: "needs_check" | "confirmed" | "error";
  image_file: string | null; symbol: string | null; market: string | null; timeframe: Timeframe | null;
  direction: "long" | "short" | null; entry_date: string | null; entry_time: string | null;
  entry_price: number | null; stop_price: number | null; tag: string | null;
  bar_ts: string | null; bar_close: number | null; snap_note: string | null; error: string | null;
  ai_read: { confidence?: number | null; notes?: string; symbol?: string | null } | null;
};
const TAG_MAX = 40;     // the same limit as the upload route

type Group = { market: string; timeframe: Timeframe; direction: "long" | "short"; tag: string | null; confirmed: number };
type Status = {
  reads_today: number; reads_limit: number; counts: Record<string, number>; groups: Group[];
  min_marks: number; running_study: number | null;
};
type Stats = { n: number; win_pct?: number; avg_r?: number; total_r?: number; pf?: number | null; max_drawdown_r?: number };
type Band = { key: string; label: string; low: number; high: number; marks_inside_pct: number; bars_inside_pct: number | null };
type StudyResult = {
  marks_total: number; marks_used: number; too_few_marks: boolean; min_marks: number;
  marks_skipped: { id: number; reason: string }[];
  rule: { rules: Band[]; marks_covered_pct: number; bars_passing_pct: number | null };
  instruments: number; bars_checked: number;
  history: { from: string | null; to: string | null; split: string | null };
  outcome_model: { stop_atr: number; stop_from: string; target_r: number; hold_bars: number; cost_bps_per_side: number };
  your_marks: { note: string; stats: Stats };
  lookalikes: {
    all: Stats; before_split: Stats; after_split: Stats; before_costs: Stats;
    by_symbol: Record<string, Stats>; by_year: Record<string, Stats>; by_exit: Record<string, Stats>;
  };
  verdict: string;
};
type Study = {
  id: number; created_at: string; status: string; progress: string | null;
  params: { direction: string; timeframe: string; market: string; tag?: string | null };
  result?: StudyResult | null;
};

const fmt = (v: number | null | undefined, d = 2) => (v === null || v === undefined ? "—" : v.toFixed(d));
const tone = (v: number | null | undefined) =>
  v === null || v === undefined ? "" : v > 0 ? "text-emerald-600 dark:text-emerald-400" : v < 0 ? "text-red-600 dark:text-red-400" : "";

function StatsRow({ label, s, note }: { label: string; s: Stats; note?: string }) {
  return (
    <tr className="border-t">
      <td className="py-1 pr-3">{label}{note ? <span className="block text-[11px] text-muted-foreground">{note}</span> : null}</td>
      <td className="py-1 pr-3 text-right">{s.n}</td>
      <td className="py-1 pr-3 text-right">{s.n ? `${s.win_pct}%` : "—"}</td>
      <td className={`py-1 pr-3 text-right ${tone(s.avg_r)}`}>{s.n ? fmt(s.avg_r, 3) : "—"}</td>
      <td className={`py-1 pr-3 text-right ${tone(s.total_r)}`}>{s.n ? fmt(s.total_r) : "—"}</td>
      <td className="py-1 pr-3 text-right">{s.n ? fmt(s.pf ?? null) : "—"}</td>
      <td className="py-1 text-right">{s.n ? fmt(s.max_drawdown_r) : "—"}</td>
    </tr>
  );
}

function StatsTable({ rows }: { rows: { label: string; s: Stats; note?: string }[] }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-xs">
        <thead className="text-muted-foreground">
          <tr><th className="text-left font-normal">Group</th><th className="text-right font-normal">Trades</th>
            <th className="text-right font-normal">Win</th><th className="text-right font-normal">Avg R</th>
            <th className="text-right font-normal">Total R</th><th className="text-right font-normal">PF</th>
            <th className="text-right font-normal">Max drop R</th></tr>
        </thead>
        <tbody>{rows.map((r) => <StatsRow key={r.label} {...r} />)}</tbody>
      </table>
    </div>
  );
}

function MarkRow({ mark, onChange }: { mark: Mark; onChange: () => void }) {
  const [f, setF] = useState<ChartMarkFields>({
    symbol: mark.symbol, timeframe: mark.timeframe, direction: mark.direction, entry_date: mark.entry_date,
    entry_time: mark.entry_time, entry_price: mark.entry_price, stop_price: mark.stop_price, tag: mark.tag,
  });
  const [busy, setBusy] = useState(false);
  const [img, setImg] = useState<string | null>(null);
  const set = (k: keyof ChartMarkFields, v: string) =>
    setF((o) => ({ ...o, [k]: k === "entry_price" || k === "stop_price" ? (v === "" ? null : Number(v)) : (v || null) }));
  const save = async (confirm: boolean) => {
    setBusy(true);
    try {
      await editChartMark(mark.id, { ...f, confirm });
      toast.success(confirm ? "Confirmed" : "Saved and matched again");
      onChange();
    } catch (e) { toast.error(errorMessage(e, "Could not save")); } finally { setBusy(false); }
  };
  const remove = async () => {
    try { await deleteChartMark(mark.id); onChange(); } catch (e) { toast.error(errorMessage(e, "Could not delete")); }
  };
  const readAgain = async () => {
    setBusy(true);
    try {
      const m = (await rereadChartMark(mark.id)) as Mark;
      if (m.status === "error") toast.error(m.error ?? "Still could not read it");
      else toast.success("Read again: check the details");
      onChange();
    } catch (e) { toast.error(errorMessage(e, "Could not read it again")); } finally { setBusy(false); }
  };
  const showImage = async () => {
    try { setImg(((await getChartMarkImage(mark.id)) as { data_url: string }).data_url); }
    catch (e) { toast.error(errorMessage(e, "No image")); }
  };
  const cls = "h-7 text-xs px-1";
  return (
    <>
      <tr className="border-t align-top">
        <td className="py-1 pr-1 text-xs">
          #{mark.id}
          <div>{mark.status === "confirmed" ? <Badge className="text-[10px]">confirmed</Badge>
            : mark.status === "error" ? <Badge variant="destructive" className="text-[10px]">error</Badge>
              : <Badge variant="outline" className="text-[10px]">check</Badge>}</div>
        </td>
        <td className="py-1 pr-1"><Input className={`${cls} w-24`} value={f.symbol ?? ""} onChange={(e) => set("symbol", e.target.value)} /></td>
        <td className="py-1 pr-1">
          <select className={`${cls} rounded border bg-background`} value={f.timeframe ?? ""} onChange={(e) => set("timeframe", e.target.value)}>
            <option value="">?</option><option value="1h">1H</option><option value="4h">4H</option><option value="day">Day</option><option value="week">Week</option>
          </select>
        </td>
        <td className="py-1 pr-1">
          <select className={`${cls} rounded border bg-background`} value={f.direction ?? ""} onChange={(e) => set("direction", e.target.value)}>
            <option value="">?</option><option value="long">Long</option><option value="short">Short</option>
          </select>
        </td>
        <td className="py-1 pr-1"><Input type="date" className={`${cls} w-32`} value={f.entry_date ?? ""} onChange={(e) => set("entry_date", e.target.value)} /></td>
        <td className="py-1 pr-1"><Input className={`${cls} w-16`} placeholder="HH:MM" value={f.entry_time ?? ""} onChange={(e) => set("entry_time", e.target.value)} /></td>
        <td className="py-1 pr-1"><Input className={`${cls} w-20`} value={f.entry_price ?? ""} onChange={(e) => set("entry_price", e.target.value)} /></td>
        <td className="py-1 pr-1"><Input className={`${cls} w-20`} value={f.stop_price ?? ""} onChange={(e) => set("stop_price", e.target.value)} /></td>
        <td className="py-1 pr-1"><Input className={`${cls} w-20`} maxLength={TAG_MAX} value={f.tag ?? ""} onChange={(e) => set("tag", e.target.value)} /></td>
        <td className="py-1 pr-1 text-[11px] text-muted-foreground max-w-xs">
          {mark.error || mark.snap_note}
          {mark.ai_read?.confidence !== undefined && mark.ai_read?.confidence !== null
            ? <span className="block">AI read{mark.ai_read.symbol ? ` "${mark.ai_read.symbol}"` : ""}, sure {mark.ai_read.confidence}%{mark.ai_read.notes ? ` · ${mark.ai_read.notes}` : ""}</span> : null}
        </td>
        <td className="py-1 whitespace-nowrap">
          {mark.image_file ? <Button size="icon" variant="ghost" className="h-7 w-7" title="Show the chart" onClick={showImage}><ImageIcon className="h-3.5 w-3.5" /></Button> : null}
          <Button size="sm" variant="outline" className="h-7 text-xs" disabled={busy} onClick={() => save(false)}>Save</Button>
          <Button size="sm" className="h-7 text-xs ml-1" disabled={busy} onClick={() => save(true)}>
            <Check className="h-3 w-3 mr-1" />Confirm
          </Button>
          <Button size="icon" variant="ghost" className="h-7 w-7" title="Delete" onClick={remove}><Trash2 className="h-3.5 w-3.5" /></Button>
        </td>
      </tr>
      {mark.status === "error" ? (
        <tr><td colSpan={11} className="pb-2">
          <div className="flex flex-wrap items-center gap-2 rounded border border-red-200 bg-red-50 p-2 text-xs text-red-700 dark:border-red-900 dark:bg-red-950 dark:text-red-300">
            <span className="min-w-0 flex-1 break-words">{mark.error ?? "The AI could not read this chart."}</span>
            {mark.image_file ? (
              <Button size="sm" variant="outline" className="h-7 text-xs" disabled={busy} onClick={readAgain}>
                {busy ? <Loader2 className="h-3 w-3 mr-1 animate-spin" /> : <RotateCcw className="h-3 w-3 mr-1" />}Read again
              </Button>
            ) : null}
          </div>
        </td></tr>
      ) : null}
      {img ? (
        <tr><td colSpan={11} className="pb-2">
          <Image src={img} alt={`Chart for mark ${mark.id}`} width={1200} height={700} unoptimized
            className="h-auto max-h-96 w-auto rounded border" onClick={() => setImg(null)} />
        </td></tr>
      ) : null}
    </>
  );
}

function StudyView({ r }: { r: StudyResult }) {
  const L = r.lookalikes;
  const om = r.outcome_model;
  return (
    <div className="space-y-4 text-sm">
      <p className="font-medium">{r.verdict}</p>
      <div>
        <h3 className="font-medium mb-1">The rule your charts share</h3>
        {r.rule.rules.length ? (
          <ul className="list-disc pl-5 space-y-0.5 text-xs">
            {r.rule.rules.map((b) => (
              <li key={b.key}>{b.label}: <b>{fmt(b.low)} to {fmt(b.high)}</b>
                <span className="text-muted-foreground"> · {b.marks_inside_pct}% of your charts, {b.bars_inside_pct ?? "—"}% of all bars</span></li>
            ))}
          </ul>
        ) : <p className="text-xs text-muted-foreground">Nothing separated your charts from ordinary bars.</p>}
        <p className="text-xs text-muted-foreground mt-1">
          Together: {r.rule.marks_covered_pct}% of your charts, {r.rule.bars_passing_pct ?? "—"}% of the {r.bars_checked.toLocaleString()} bars
          checked on {r.instruments} instruments ({r.history.from} → {r.history.to}).
        </p>
      </div>
      <div>
        <h3 className="font-medium mb-1">Results after costs</h3>
        <StatsTable rows={[
          { label: "All lookalikes", s: L.all },
          { label: `Before ${r.history.split}`, s: L.before_split },
          { label: `From ${r.history.split}`, s: L.after_split, note: "the part to judge on" },
          { label: "All lookalikes, before costs", s: L.before_costs },
          { label: "Your charts", s: r.your_marks.stats, note: r.your_marks.note },
        ]} />
        <p className="text-xs text-muted-foreground mt-1">
          Entry at the bar&apos;s close, stop {om.stop_atr} ATR ({om.stop_from}), target {om.target_r}R, out after {om.hold_bars} bars;
          costs {om.cost_bps_per_side} bps a side. Your own charts are kept out of the lookalikes.
        </p>
      </div>
      <div className="grid md:grid-cols-2 gap-4">
        <div><h3 className="font-medium mb-1">By year</h3>
          <StatsTable rows={Object.entries(L.by_year).map(([k, s]) => ({ label: k, s }))} /></div>
        <div><h3 className="font-medium mb-1">By exit</h3>
          <StatsTable rows={Object.entries(L.by_exit).map(([k, s]) => ({ label: k, s }))} /></div>
      </div>
      <details><summary className="cursor-pointer text-xs">By instrument</summary>
        <StatsTable rows={Object.entries(L.by_symbol).sort((a, b) => b[1].n - a[1].n).map(([k, s]) => ({ label: k, s }))} />
      </details>
      {r.marks_skipped.length ? (
        <p className="text-xs text-muted-foreground">Charts left out: {r.marks_skipped.map((s) => `#${s.id} (${s.reason})`).join(", ")}</p>
      ) : null}
    </div>
  );
}

export default function ChartLearningPage() {
  const [status, setStatus] = useState<Status | null>(null);
  const [marks, setMarks] = useState<Mark[]>([]);
  const [studies, setStudies] = useState<Study[]>([]);
  const [open, setOpen] = useState<Study | null>(null);
  const [tag, setTag] = useState("");
  const [uploading, setUploading] = useState<string | null>(null);
  const [filter, setFilter] = useState<"" | "needs_check" | "confirmed" | "error">("");
  const [form, setForm] = useState<{ direction: string; timeframe: string; market: string; tag: string }>(
    { direction: "long", timeframe: "1h", market: "mcx", tag: "" });
  const fileRef = useRef<HTMLInputElement>(null);

  const fetchData = useCallback(() => {
    Promise.all([getChartLearningStatus(), getChartMarks(filter || undefined), getChartStudies()])
      .then((res) => {
        const [s, m, st] = res as [Status, { marks: Mark[] }, { studies: Study[] }];
        setStatus(s); setMarks(m.marks); setStudies(st.studies);
      })
      .catch((e) => toast.error(errorMessage(e, "Could not load")));
  }, [filter]);

  useEffect(() => { fetchData(); }, [fetchData]);

  useEffect(() => {
    if (!status?.running_study) return;
    const t = setInterval(fetchData, 4000);
    return () => clearInterval(t);
  }, [status?.running_study, fetchData]);

  const upload = async (files: FileList | null) => {
    if (tag.trim().length > TAG_MAX) { toast.error(`Tag is too long (${TAG_MAX} characters maximum)`); return; }
    if (!files?.length) return;
    const list = Array.from(files);
    for (let k = 0; k < list.length; k++) {
      setUploading(`Reading ${k + 1} of ${list.length}: ${list[k].name}`);
      try { await uploadChartScreenshot(list[k], tag.trim() || undefined); }
      catch (e) { toast.error(`${list[k].name}: ${errorMessage(e, "could not read")}`); if (errorMessage(e, "").includes("used up")) break; }
    }
    setUploading(null);
    if (fileRef.current) fileRef.current.value = "";
    fetchData();
  };

  const addBlank = async () => {
    try { await addChartMark({ tag: tag.trim() || null }); fetchData(); }
    catch (e) { toast.error(errorMessage(e, "Could not add")); }
  };

  const runStudy = async (p: { direction: string; timeframe: string; market: string; tag?: string | null }) => {
    try {
      const { id } = (await startChartStudy({ ...p, tag: p.tag || null })) as { id: number };
      toast.success(`Study #${id} started`);
      fetchData();
    } catch (e) { toast.error(errorMessage(e, "Could not start")); }
  };

  const openStudy = async (id: number) => {
    try { setOpen((await getChartStudy(id)) as Study); } catch (e) { toast.error(errorMessage(e, "Could not open")); }
  };

  return (
    <div className="space-y-4 p-4 max-w-7xl">
      <div>
        <h1 className="text-xl font-semibold">Chart Learning</h1>
        <p className="text-sm text-muted-foreground">
          Upload charts with a trade marked on them (before and after the move is fine). The system learns only from what
          the chart showed at your entry bar, then tests every time that pattern appeared in stored history. Research only:
          nothing here changes a live rule or sends an alert.
        </p>
      </div>

      <Card>
        <CardHeader>
          <CardTitle className="text-base">1. Add charts</CardTitle>
          <CardDescription>
            Show the symbol, timeframe, dates on the time axis, and mark your entry (and stop if you used one). The AI reads
            each picture once (~₹1–2; {status ? `${status.reads_today} of ${status.reads_limit}` : "…"} used today, its own
            allowance). Use one short tag per kind of trade (up to {TAG_MAX} characters), e.g. &quot;pullback&quot;.
          </CardDescription>
        </CardHeader>
        <CardContent className="flex flex-wrap items-center gap-2">
          <Input className="w-40" maxLength={TAG_MAX} placeholder="tag, e.g. pullback" value={tag} onChange={(e) => setTag(e.target.value)} />
          <input ref={fileRef} type="file" accept="image/png,image/jpeg,image/webp,image/gif" multiple className="hidden"
            onChange={(e) => upload(e.target.files)} />
          <Button onClick={() => fileRef.current?.click()} disabled={!!uploading}>
            {uploading ? <Loader2 className="h-4 w-4 mr-1 animate-spin" /> : <Upload className="h-4 w-4 mr-1" />}Upload screenshots
          </Button>
          <Button variant="outline" onClick={addBlank}><Plus className="h-4 w-4 mr-1" />Type one in</Button>
          {uploading ? <span className="text-xs text-muted-foreground">{uploading}</span> : null}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle className="text-base">2. Check each chart</CardTitle>
          <CardDescription>
            Each chart is matched to a stored bar. Check the details, fix anything the AI misread, then Confirm. Only
            confirmed charts are learned from.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <div className="flex gap-1 mb-2 text-xs">
            {(["", "needs_check", "confirmed", "error"] as const).map((s) => (
              <Button key={s || "all"} size="sm" variant={filter === s ? "default" : "outline"} className="h-7 text-xs"
                onClick={() => setFilter(s)}>
                {s === "" ? "All" : s === "needs_check" ? "To check" : s === "confirmed" ? "Confirmed" : "Errors"}
                {s && status ? ` (${status.counts[s] ?? 0})` : ""}
              </Button>
            ))}
          </div>
          {marks.length ? (
            <div className="overflow-x-auto">
              <table className="w-full">
                <thead className="text-xs text-muted-foreground">
                  <tr><th className="text-left font-normal">#</th><th className="text-left font-normal">Symbol</th>
                    <th className="text-left font-normal">TF</th><th className="text-left font-normal">Side</th>
                    <th className="text-left font-normal">Entry date</th><th className="text-left font-normal">Time</th>
                    <th className="text-left font-normal">Entry</th><th className="text-left font-normal">Stop</th>
                    <th className="text-left font-normal">Tag</th><th className="text-left font-normal">Matched bar</th><th /></tr>
                </thead>
                <tbody>{marks.map((m) => <MarkRow key={`${m.id}-${m.status}-${m.bar_ts}`} mark={m} onChange={fetchData} />)}</tbody>
              </table>
            </div>
          ) : <p className="text-sm text-muted-foreground">No charts yet.</p>}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle className="text-base">3. Learn and test</CardTitle>
          <CardDescription>
            One study per market, timeframe and side (and tag). Under {status?.min_marks ?? 30} charts the result is only a
            first look. Judge it on the lookalikes from the split date on, never on your own charts.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-3">
          {status?.groups.length ? (
            <div className="flex flex-wrap gap-2">
              {status.groups.map((g) => (
                <Button key={`${g.market}-${g.timeframe}-${g.direction}-${g.tag}`} size="sm" variant="outline"
                  disabled={!!status.running_study} onClick={() => runStudy(g)}>
                  <Play className="h-3 w-3 mr-1" />{g.market.toUpperCase()} {g.timeframe} {g.direction}{g.tag ? ` · ${g.tag}` : ""}
                  <span className="ml-1 text-muted-foreground">({g.confirmed} charts)</span>
                </Button>
              ))}
            </div>
          ) : <p className="text-sm text-muted-foreground">Confirm some charts first.</p>}
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span className="text-muted-foreground">Or choose:</span>
            <select className="h-8 rounded border bg-background px-1" value={form.market} onChange={(e) => setForm({ ...form, market: e.target.value })}>
              <option value="mcx">MCX</option><option value="nse">NSE</option>
            </select>
            <select className="h-8 rounded border bg-background px-1" value={form.timeframe} onChange={(e) => setForm({ ...form, timeframe: e.target.value })}>
              <option value="1h">1H</option><option value="4h">4H</option><option value="day">Day</option><option value="week">Week</option>
            </select>
            <select className="h-8 rounded border bg-background px-1" value={form.direction} onChange={(e) => setForm({ ...form, direction: e.target.value })}>
              <option value="long">Long</option><option value="short">Short</option>
            </select>
            <Input className="h-8 w-32 text-xs" placeholder="tag (optional)" maxLength={TAG_MAX} value={form.tag} onChange={(e) => setForm({ ...form, tag: e.target.value })} />
            <Button size="sm" disabled={!!status?.running_study} onClick={() => runStudy(form)}>Run study</Button>
          </div>
          {studies.length ? (
            <div className="text-xs space-y-1">
              {studies.map((s) => (
                <div key={s.id} className="flex items-center gap-2">
                  <button className="underline" onClick={() => openStudy(s.id)}>#{s.id}</button>
                  <span>{s.params.market?.toUpperCase()} {s.params.timeframe} {s.params.direction}{s.params.tag ? ` · ${s.params.tag}` : ""}</span>
                  <Badge variant={s.status === "done" ? "default" : s.status === "error" ? "destructive" : "outline"} className="text-[10px]">{s.status}</Badge>
                  <span className="text-muted-foreground">{s.status === "running" ? s.progress : s.created_at}</span>
                  {s.status === "error" ? <span className="text-red-600">{s.progress}</span> : null}
                </div>
              ))}
            </div>
          ) : null}
        </CardContent>
      </Card>

      {open?.result ? (
        <Card>
          <CardHeader>
            <CardTitle className="text-base">Study #{open.id}: {open.params.market.toUpperCase()} {open.params.timeframe} {open.params.direction}
              {open.params.tag ? ` · ${open.params.tag}` : ""}</CardTitle>
            <CardDescription>{open.result.marks_used} of {open.result.marks_total} charts used</CardDescription>
          </CardHeader>
          <CardContent><StudyView r={open.result} /></CardContent>
        </Card>
      ) : null}
    </div>
  );
}
