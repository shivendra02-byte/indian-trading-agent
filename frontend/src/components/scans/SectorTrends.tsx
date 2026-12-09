"use client";

import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { fetchSectorIndexData, getSectorLeadersScan, getSectorsStatus, refreshSizeLists } from "@/lib/api";
import { errorMessage } from "@/lib/utils";

type SectorRow = {
  index: string;
  regime: string | null;
  trending: boolean;
  stocks_ranked: number;
  size_gate: boolean;
  leaders: { symbol: string; rs_sector_pct: number }[];
};
type ScanResponse = { signal_date?: string; detail?: { sectors?: SectorRow[] } };
type StatusResponse = {
  missing: string[];
  size_lists: { index: string; symbols: number; refreshed_on: string | null }[];
  available_indices: string[];
};

function regimeClass(regime: string | null) {
  if (regime === "STRONG_UP") return "bg-emerald-600 text-white";
  if (regime === "MODERATE_UP") return "bg-emerald-100 text-emerald-800 dark:bg-emerald-900 dark:text-emerald-100";
  if (regime === "STRONG_DOWN" || regime === "MODERATE_DOWN") return "bg-red-100 text-red-800 dark:bg-red-900 dark:text-red-100";
  return "bg-muted text-muted-foreground";
}

export function SectorTrends() {
  const [rows, setRows] = useState<SectorRow[]>([]);
  const [day, setDay] = useState<string | undefined>();
  const [status, setStatus] = useState<StatusResponse | null>(null);
  const [busy, setBusy] = useState(false);

  const fetchData = useCallback(() => {
    Promise.all([getSectorLeadersScan(), getSectorsStatus()])
      .then((res) => {
        const [scan, st] = res as [ScanResponse, StatusResponse];
        setRows(scan.detail?.sectors ?? []);
        setDay(scan.signal_date);
        setStatus(st);
      })
      .catch((e) => toast.error(errorMessage(e, "Could not load the sector trends")));
  }, []);

  useEffect(() => {
    fetchData();
  }, [fetchData]);

  const refreshLists = async () => {
    setBusy(true);
    try {
      await refreshSizeLists();
      toast.success("Member lists refreshed");
      fetchData();
    } catch (e) {
      toast.error(errorMessage(e, "Could not refresh the lists"));
    } finally {
      setBusy(false);
    }
  };

  const fetchIndexData = async () => {
    setBusy(true);
    try {
      const r = (await fetchSectorIndexData()) as { status: string; reason?: string; missing?: string[]; short?: string[] };
      if (r.status !== "ok") toast.warning(`Index data ${r.status}${r.reason ? `: ${r.reason}` : ""}`);
      else if (r.missing?.length) toast.warning(`Still not in the Kite list: ${r.missing.join(", ")}`);
      else if (r.short?.length) toast.warning(`Not enough daily history yet: ${r.short.join(", ")}`);
      else toast.success("Sector index data ready. Run the scan to see the sector trends.");
      fetchData();
    } catch (e) {
      toast.error(errorMessage(e, "Could not fetch the index data"));
    } finally {
      setBusy(false);
    }
  };

  const sectorsOnly = rows.filter((r) => !r.size_gate);
  const gates = rows.filter((r) => r.size_gate);

  return (
    <Card>
      <CardHeader className="flex flex-row items-center justify-between gap-2">
        <CardTitle className="text-base">Sector trends{day ? ` · ${day}` : ""}</CardTitle>
        <div className="flex flex-wrap gap-2">
          <Button size="sm" variant="outline" onClick={fetchIndexData} disabled={busy}>
            Fetch sector index data
          </Button>
          <Button size="sm" variant="outline" onClick={refreshLists} disabled={busy}>
            Refresh Midcap/Smallcap lists
          </Button>
        </div>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        {rows.length === 0 && <p className="text-muted-foreground">No sector data yet. It fills in with the first scan after the close.</p>}
        {gates.length > 0 && (
          <div className="flex flex-wrap gap-2">
            {gates.map((g) => (
              <span key={g.index} className={`rounded px-2 py-1 text-xs ${regimeClass(g.regime)}`}>
                {g.index}: {g.regime ?? "no data"} {g.trending ? "· members allowed" : "· members blocked"}
              </span>
            ))}
          </div>
        )}
        <div className="grid gap-2 sm:grid-cols-2">
          {sectorsOnly.map((r) => (
            <div key={r.index} className="rounded border p-2">
              <div className="flex items-center justify-between gap-2">
                <span className="font-medium">{r.index}</span>
                <span className={`rounded px-2 py-0.5 text-xs ${regimeClass(r.regime)}`}>{r.regime ?? "no data"}</span>
              </div>
              <p className="mt-1 text-xs text-muted-foreground">
                {r.trending ? "Trending: top stocks eligible" : "Not trending: no buys"} · {r.stocks_ranked} stocks ranked
              </p>
              {r.leaders.length > 0 && (
                <div className="mt-1 flex flex-wrap gap-1">
                  {r.leaders.map((l) => (
                    <Badge key={l.symbol} variant="outline" className="text-xs">
                      {l.symbol} {l.rs_sector_pct >= 0 ? "+" : ""}{l.rs_sector_pct}%
                    </Badge>
                  ))}
                </div>
              )}
            </div>
          ))}
        </div>
        {status && status.missing.length > 0 && (
          <p className="text-xs text-amber-600">
            Not in the stored Kite instrument list: {status.missing.join(", ")}. Tap &quot;Fetch sector index data&quot;
            (needs today&apos;s Kite login); a name still missing after that needs fixing in the YAML.
          </p>
        )}
        {status && (
          <p className="text-xs text-muted-foreground">
            Member lists: {status.size_lists.map((l) => `${l.index} ${l.symbols} stocks${l.refreshed_on ? ` (${l.refreshed_on})` : ""}`).join(" · ")}
          </p>
        )}
      </CardContent>
    </Card>
  );
}
