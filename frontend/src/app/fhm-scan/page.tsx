"use client";

import { ScanView } from "@/components/scans/ScanView";
import { getFhmScan, runFhmScan } from "@/lib/api";

const RULES =
  "Live from 7 Dec 2026 (Gao, Han, Li & Zhou 2018: the first half hour's move from the previous close predicts the last half hour) · move at least 0.2 daily ATR · stop 0.3 daily ATR, target 1.5R, otherwise out at the close · AI-reviewed, Telegram alert";

// module-level so ScanView's data-loading effect sees stable functions
const loadNse = () => getFhmScan("nse");
const runNse = () => runFhmScan("nse");
const loadMcx = () => getFhmScan("mcx");
const runMcx = () => runFhmScan("mcx");

export default function FhmScanPage() {
  return (
    <div className="space-y-8">
      <ScanView
        title="First-Half-Hour Momentum — NIFTY / BANKNIFTY"
        subtitle={`${RULES} · signal: 09:15–09:45 index move · entry: limit at the future's 15:05 close · out at 15:30`}
        load={loadNse}
        run={runNse}
        emptyText="No scan yet. It runs after the 10-minute bar ending 15:05."
      />
      <ScanView
        title="First-Half-Hour Momentum — MCX minis"
        subtitle={`${RULES} · signal: move to the close of the first hourly bar (09:00–10:00) · entry: limit at the hourly close before the session's last bar (23:00) · out at the session close`}
        load={loadMcx}
        run={runMcx}
        emptyText="No scan yet. It runs after the MCX hourly bar ending 23:00."
      />
    </div>
  );
}
