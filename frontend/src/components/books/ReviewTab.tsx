"use client";

import { useCallback, useEffect, useState } from "react";
import ReactMarkdown from "react-markdown";
import { Loader2 } from "lucide-react";
import { toast } from "sonner";
import { getBookReviews, runBookReview } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { errorMessage } from "@/lib/utils";
import { shortDay } from "@/components/books/shared";

type Review = { week_start: string; week_end: string; created_at: string; ai_status: string | null; ai_model: string | null; ai_review: string | null };

export function ReviewTab() {
  const [rows, setRows] = useState<Review[] | null>(null);
  const [week, setWeek] = useState("");
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => {
    getBookReviews()
      .then((x) => setRows((x as { reviews: Review[] }).reviews))
      .catch((e) => toast.error(errorMessage(e, "Could not load the reviews")));
  }, []);
  useEffect(() => {
    load();
  }, [load]);
  const now = async () => {
    setBusy(true);
    try {
      const res = (await runBookReview()) as { week_start: string; ai_status: string };
      if (res.ai_status === "ok") toast.success("Review ready");
      else toast.error(`AI review ${res.ai_status}`);
      setWeek(res.week_start);
      load();
    } catch (e) {
      toast.error(errorMessage(e, "Could not write the review"));
    } finally {
      setBusy(false);
    }
  };
  const shown = rows?.find((x) => x.week_start === week) ?? rows?.[0];
  return (
    <div className="space-y-4">
      <p className="text-sm text-muted-foreground">
        Written every Saturday from 08:45 with one AI call. It reads the paper trades, backtests and Auto-Tune results, and never changes a rule.
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" onClick={now} disabled={busy}>{busy && <Loader2 className="mr-1 h-4 w-4 animate-spin" />} Review this week now</Button>
        {!!rows?.length && (
          <select aria-label="Week" className="rounded border bg-background px-2 py-1.5 text-sm" value={shown?.week_start} onChange={(e) => setWeek(e.target.value)}>
            {rows.map((x) => <option key={x.week_start} value={x.week_start}>{shortDay(x.week_start)} to {shortDay(x.week_end)}</option>)}
          </select>
        )}
      </div>
      {rows && !rows.length && <p className="text-sm text-muted-foreground">No reviews yet.</p>}
      {shown && (
        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-base">Week of {shortDay(shown.week_start)}</CardTitle>
            <p className="text-xs text-muted-foreground">Written {shown.created_at.slice(0, 16)}{shown.ai_model ? ` · ${shown.ai_model}` : ""}</p>
          </CardHeader>
          <CardContent className="prose prose-sm max-w-none text-sm dark:prose-invert [&_h2]:mt-4 [&_h2]:font-semibold [&_p]:my-1 [&_ul]:list-disc [&_ul]:pl-5">
            {shown.ai_review ? <ReactMarkdown>{shown.ai_review}</ReactMarkdown> : <p>No AI text: {shown.ai_status}.</p>}
          </CardContent>
        </Card>
      )}
    </div>
  );
}
