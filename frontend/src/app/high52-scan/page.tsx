"use client";

import { ScanView } from "@/components/scans/ScanView";
import { getHigh52Scan, runHigh52Scan } from "@/lib/api";

export default function High52ScanPage() {
  return (
    <ScanView
      title="52-Week High (cash buying) — retired"
      subtitle="Retired 8 Dec 2026 (replaced by Dip in a Winner and Low-Vol Momentum); kept for its records and backtest · F&O + NIFTY 500 stocks · first close above the 52-week high (at most 4% above) on 1.5× volume, close > SMA50 > SMA200 (rising), stronger than NIFTY over 6 months · stop 2 ATR (≤ 8%), target 3R, breakeven at 1R then a 2 ATR trail · 1% risk, ≤ ₹2L per stock, max 5 open · best 2 go to the AI review and Telegram · runs after the close"
      load={getHigh52Scan}
      run={runHigh52Scan}
      emptyText="No scan yet. It runs after the cash swing scan (from 15:45) on the next trading day."
    />
  );
}
