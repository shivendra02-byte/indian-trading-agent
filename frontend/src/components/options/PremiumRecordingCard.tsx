"use client";

import { useCallback, useEffect, useState } from "react";
import { Database, Loader2 } from "lucide-react";
import { toast } from "sonner";
import { getOptionPremiums, runOptionPremiums } from "@/lib/api";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { errorMessage } from "@/lib/utils";

// GET /api/options/premiums (backend/options/premium_recorder.py status)
type Day = {
  day: string;
  symbol: string;
  expiry: string;
  status: string;
  contracts: number | null;
  bars: number | null;
  strike_from: number | null;
  strike_to: number | null;
  detail: string | null;
};

type PremiumStatus = {
  enabled: boolean;
  symbols: string[];
  strikes_each_side: number;
  expiries: number;
  after: string;
  days_recorded: number;
  expiry_rows: number;
  bars: number;
  recent: Day[];
  futures_days?: number;
  futures_from?: string | null;
  futures_to?: string | null;
};

type RunResult = { status: string; reason?: string; still_due?: string[] };

export function PremiumRecordingCard() {
  const [data, setData] = useState<PremiumStatus | null>(null);
  const [busy, setBusy] = useState(false);

  const fetchData = useCallback(() => {
    getOptionPremiums()
      .then((r) => setData(r as PremiumStatus))
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    fetchData();
  }, [fetchData]);

  const record = async () => {
    setBusy(true);
    try {
      const r = (await runOptionPremiums()) as RunResult;
      if (r.status === "ok") {
        toast.success(r.still_due?.length ? `Recorded; still due: ${r.still_due.join(", ")}` : "Recorded");
      } else {
        toast.error(r.reason ?? r.status);
      }
      fetchData();
    } catch (e) {
      toast.error(errorMessage(e, "Could not record option premiums"));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center gap-2 text-base">
          <Database className="h-4 w-4" /> Real option premiums
          {data && <Badge variant={data.enabled ? "secondary" : "outline"}>{data.enabled ? "recording" : "off"}</Badge>}
        </CardTitle>
        <CardDescription>
          Every trading day after {data?.after ?? "15:45"} the 5-minute bars of the calls and puts within{" "}
          {data?.strikes_each_side ?? 6} strikes of the day&apos;s range ({data?.symbols.join(", ") ?? "NIFTY"}, nearest{" "}
          {data?.expiries ?? 2} expiries) are stored, because expired options can&apos;t be downloaded later.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        <div className="flex flex-wrap items-center gap-4">
          <span>
            <strong>{data?.days_recorded ?? 0}</strong> days recorded
          </span>
          <span>
            <strong>{(data?.bars ?? 0).toLocaleString("en-IN")}</strong> option bars
          </span>
          <span title="The NIFTY future's 5-minute bars with volume, for the option-buying VWAP and volume checks (from 21 Dec 2026)">
            <strong>{data?.futures_days ?? 0}</strong> days of futures bars
            {data?.futures_from ? ` (${data.futures_from} – ${data.futures_to})` : ""}
          </span>
          <Button size="sm" variant="outline" disabled={busy} onClick={record}>
            {busy && <Loader2 className="mr-1 h-4 w-4 animate-spin" />}Record now
          </Button>
        </div>
        {data && data.recent.length > 0 && (
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead className="text-muted-foreground">
                <tr className="border-b text-left">
                  <th className="py-1 pr-2">Day</th>
                  <th className="py-1 pr-2">Index</th>
                  <th className="py-1 pr-2">Expiry</th>
                  <th className="py-1 pr-2">Strikes</th>
                  <th className="py-1 pr-2 text-right">Contracts</th>
                  <th className="py-1 pr-2 text-right">Bars</th>
                  <th className="py-1 pr-2">Status</th>
                </tr>
              </thead>
              <tbody>
                {data.recent.slice(0, 12).map((d) => (
                  <tr key={`${d.day}-${d.symbol}-${d.expiry}`} className="border-b last:border-0">
                    <td className="py-1 pr-2">{d.day}</td>
                    <td className="py-1 pr-2">{d.symbol}</td>
                    <td className="py-1 pr-2">{d.expiry}</td>
                    <td className="py-1 pr-2">
                      {d.strike_from ?? "—"}–{d.strike_to ?? "—"}
                    </td>
                    <td className="py-1 pr-2 text-right">{d.contracts ?? 0}</td>
                    <td className="py-1 pr-2 text-right">{d.bars ?? 0}</td>
                    <td className="py-1 pr-2" title={d.detail ?? undefined}>
                      {d.status}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </CardContent>
    </Card>
  );
}
