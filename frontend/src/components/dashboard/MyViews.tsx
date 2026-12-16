"use client";

import { useEffect, useState } from "react";
import { deleteMyView, getMyViews, saveMyView } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { statusColors } from "@/lib/status-colors";
import { errorMessage } from "@/lib/utils";
import { ArrowDown, ArrowLeftRight, ArrowUp, Pencil, Plus, X } from "lucide-react";
import { toast } from "sonner";

type Direction = "up" | "down" | "sideways";

interface MyView {
  symbol: string;
  direction: Direction;
  note: string;
  since: string;
}

const DIRECTIONS = {
  up: { label: "Up", Icon: ArrowUp, color: statusColors.bullish },
  down: { label: "Down", Icon: ArrowDown, color: statusColors.bearish },
  sideways: { label: "Sideways", Icon: ArrowLeftRight, color: statusColors.amber },
} as const;
const ORDER: Direction[] = ["up", "down", "sideways"];
const QUICK = ["NIFTY", "BANKNIFTY", "SENSEX", "GOLD", "SILVER"];

function sinceLabel(since: string) {
  return new Date(since).toLocaleDateString("en-IN", { day: "numeric", month: "short" });
}

// Your own market / stock direction, kept until you change it. A reminder only: nothing trades on it.
export function MyViews() {
  const [views, setViews] = useState<MyView[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [open, setOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [symbol, setSymbol] = useState("");
  const [direction, setDirection] = useState<Direction | null>(null);
  const [note, setNote] = useState("");

  const fetchViews = () =>
    getMyViews()
      .then((data) => {
        setViews(data as MyView[]);
        setFailed(false);
      })
      .catch(() => setFailed(true));

  useEffect(() => {
    fetchViews();
  }, []);

  const startEdit = (view?: MyView) => {
    setSymbol(view?.symbol ?? "");
    setDirection(view?.direction ?? null);
    setNote(view?.note ?? "");
    setOpen(true);
  };

  const handleSave = async () => {
    if (!symbol.trim() || !direction) return;
    setSaving(true);
    try {
      await saveMyView({ symbol, direction, note });
      setOpen(false);
      await fetchViews();
    } catch (e) {
      toast.error(errorMessage(e, "Could not save your view"));
    } finally {
      setSaving(false);
    }
  };

  const handleRemove = async (name: string) => {
    try {
      await deleteMyView(name);
      await fetchViews();
    } catch (e) {
      toast.error(errorMessage(e, "Could not remove the view"));
    }
  };

  return (
    <Card>
      <CardHeader className="pb-2">
        <div className="flex items-center justify-between gap-2">
          <CardTitle className="text-lg">My view</CardTitle>
          {!open && (
            <Button size="sm" variant="outline" onClick={() => startEdit()}>
              <Plus className="h-3.5 w-3.5" /> Add view
            </Button>
          )}
        </div>
      </CardHeader>
      <CardContent className="space-y-3">
        {failed && (
          <p className="text-sm text-red-700 dark:text-red-300">
            Could not load your views.{" "}
            <button type="button" className="underline" onClick={fetchViews}>Retry</button>
          </p>
        )}

        {views && views.length > 0 && (
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
            {views.map((v) => {
              const { label, Icon, color } = DIRECTIONS[v.direction];
              return (
                <div key={v.symbol} className={`rounded-lg border-2 p-3 ${color}`}>
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex items-center gap-2 min-w-0">
                      <Icon className="h-6 w-6 flex-none" aria-hidden />
                      <div className="min-w-0">
                        <div className="text-base font-bold break-words">{v.symbol}: {label}</div>
                        <div className="text-xs opacity-80">since {sinceLabel(v.since)}</div>
                      </div>
                    </div>
                    <div className="flex flex-none">
                      <Button variant="ghost" size="icon" aria-label={`Change ${v.symbol}`} onClick={() => startEdit(v)}>
                        <Pencil className="h-4 w-4" />
                      </Button>
                      <Button variant="ghost" size="icon" aria-label={`Remove ${v.symbol}`} onClick={() => handleRemove(v.symbol)}>
                        <X className="h-4 w-4" />
                      </Button>
                    </div>
                  </div>
                  {v.note && <p className="mt-2 text-sm whitespace-pre-wrap break-words">{v.note}</p>}
                </div>
              );
            })}
          </div>
        )}

        {views && views.length === 0 && !open && (
          <p className="text-sm text-muted-foreground">
            Write down where you think the market or a stock is going. It stays here until you change it.
          </p>
        )}

        {open && (
          <form
            className="space-y-3 rounded-lg border border-border p-3"
            onSubmit={(e) => {
              e.preventDefault();
              handleSave();
            }}
          >
            <Input
              aria-label="Market or stock"
              placeholder="Market or stock (e.g. NIFTY, RELIANCE)"
              value={symbol}
              maxLength={30}
              onChange={(e) => setSymbol(e.target.value.toUpperCase())}
            />
            <div className="flex flex-wrap gap-2">
              {QUICK.map((q) => (
                <Button key={q} type="button" size="sm" variant={symbol === q ? "default" : "outline"} onClick={() => setSymbol(q)}>
                  {q}
                </Button>
              ))}
            </div>
            <div className="grid grid-cols-3 gap-2">
              {ORDER.map((d) => {
                const { label, Icon, color } = DIRECTIONS[d];
                return (
                  <button
                    key={d}
                    type="button"
                    aria-pressed={direction === d}
                    onClick={() => setDirection(d)}
                    className={`flex items-center justify-center gap-1 rounded-lg border-2 px-2 py-2 text-sm font-semibold ${
                      direction === d ? color : "border-border text-muted-foreground hover:bg-muted"
                    }`}
                  >
                    <Icon className="h-4 w-4" aria-hidden /> {label}
                  </button>
                );
              })}
            </div>
            <textarea
              aria-label="Why"
              placeholder="Why, and what would change your mind (optional)"
              value={note}
              maxLength={300}
              rows={2}
              onChange={(e) => setNote(e.target.value)}
              className="w-full rounded-lg border border-input bg-transparent px-2.5 py-2 text-base md:text-sm outline-none focus-visible:border-ring"
            />
            <div className="flex gap-2">
              <Button type="submit" disabled={saving || !symbol.trim() || !direction}>
                {saving ? "Saving…" : "Save view"}
              </Button>
              <Button type="button" variant="ghost" onClick={() => setOpen(false)}>Cancel</Button>
            </div>
          </form>
        )}

        <p className="text-xs text-muted-foreground">A reminder for you only. The system does not trade on it.</p>
      </CardContent>
    </Card>
  );
}
