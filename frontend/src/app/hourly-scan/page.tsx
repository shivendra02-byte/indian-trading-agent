"use client";

import { useCallback, useState } from "react";
import { ScanView } from "@/components/scans/ScanView";
import { Button } from "@/components/ui/button";
import { getHourlyScan, getOrbScan, runHourlyScan, runOrbScan } from "@/lib/api";

type Group = "nse" | "orb" | "mcx";

const SUBTITLE: Record<Group, string> = {
  nse: "Stock futures (F&O list) and NIFTY/BANKNIFTY futures · 1h entries, 4H + daily context · long and short",
  orb: "Retired 14 Dec 2026 — no longer scanned. Past ORB scans and journal records are kept.",
  mcx: "Gold, Silver, Crude and Natural Gas minis · 1h entries, 4H + daily context · long and short",
};
const LABEL: Record<Group, string> = { nse: "NSE futures", orb: "ORB (retired)", mcx: "MCX" };
const TITLE: Record<Group, string> = {
  nse: "Futures Scan (1h)",
  orb: "Opening Range Breakout (retired 14 Dec 2026)",
  mcx: "MCX Scan (1h)",
};

export default function HourlyScanPage() {
  const [group, setGroup] = useState<Group>("nse");
  const load = useCallback(() => (group === "orb" ? getOrbScan() : getHourlyScan(group)), [group]);
  const run = useCallback(() => (group === "orb" ? runOrbScan() : runHourlyScan(group)), [group]);
  return (
    <div className="space-y-4">
      <div className="flex gap-2">
        {(["nse", "mcx", "orb"] as Group[]).map((g) => (
          <Button key={g} size="sm" variant={g === group ? "default" : "outline"} onClick={() => setGroup(g)}>
            {LABEL[g]}
          </Button>
        ))}
      </div>
      <ScanView
        key={group}
        title={TITLE[group]}
        subtitle={SUBTITLE[group]}
        load={load}
        run={run}
        emptyText={
          group === "orb"
            ? "ORB is retired: there are no new scans."
            : "No scan yet. Scans run after each completed hourly candle on trading days."
        }
      />
    </div>
  );
}
