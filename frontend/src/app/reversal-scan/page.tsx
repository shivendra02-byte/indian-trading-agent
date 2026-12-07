"use client";

import Link from "next/link";
import { ScanView } from "@/components/scans/ScanView";
import { getReversalScan, runReversalScan } from "@/lib/api";

// Retired 4 Dec 2026 (−0.25R over 40 trades): the scan no longer runs; old runs still show here.
// The exit warnings card moved to /exit-warnings.
export default function ReversalScanPage() {
  return (
    <div className="space-y-4">
      <ScanView
        title="Trend reversals (retired)"
        subtitle="Retired 4 Dec 2026 after the all-setups backtest (−0.25R a trade over 40 trades); the scan no longer runs and older runs are kept here · the 1H version for futures and MCX still runs as shadow in the Futures & MCX scan"
        load={getReversalScan}
        run={runReversalScan}
        emptyText="No scan runs stored."
      />
      <p className="text-sm text-muted-foreground">
        Exit warnings on longs you hold are now on their own page:{" "}
        <Link href="/exit-warnings" className="underline">Exit Warnings</Link>.
      </p>
    </div>
  );
}
