"use client";

import { ScanView } from "@/components/scans/ScanView";
import { getWinnerDipScan, runWinnerDipScan } from "@/lib/api";

export default function WinnerDipScanPage() {
  return (
    <ScanView
      title="Dip in a Winner (cash buying)"
      subtitle="Live from 8 Dec 2026 · F&O + NIFTY 500 stocks · 12-month winner (12-1 momentum ≥ 20%, ≥ 10 points stronger than NIFTY over 6 months), close > SMA200 and SMA50 > SMA200 · dip to the 20-day average in the last 5 bars, at least 1 ATR off the 20-day high, no close under SMA50 · buy the first close above the previous bar's high · stop under the dip low (1–3 ATR, ≤ 8%), target 2.5R, breakeven at 1R then a 2 ATR trail, out after 20 days at the latest · 1% risk, ≤ ₹2L per stock, max 5 open · best 2 go to the AI review and Telegram · runs after the close"
      load={getWinnerDipScan}
      run={runWinnerDipScan}
      emptyText="No scan yet. It runs after the cash swing scan (from 15:45) on the next trading day."
    />
  );
}
