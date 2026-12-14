"use client";

import { ScanView } from "@/components/scans/ScanView";
import { getLowvolMomScan, runLowvolMomScan } from "@/lib/api";

export default function LowvolMomentumPage() {
  return (
    <ScanView
      title="Low-Vol Momentum (monthly cash portfolio)"
      subtitle="Shadow from 14 Dec 2026 (live 8–14 Dec; backtest 2023–2026: 117 trades, −0.18R after costs): ranked and journal-tracked, no Telegram · F&O + NIFTY 500 stocks · on the last trading day of each month: the top 20% by 12-1 momentum (momentum > 0), then the 10 with the lowest 1-year volatility · buy next session (limit 1% above the close), about ₹1L each · disaster stop 3 ATR (≤ 15%) · held to the day after the next month-end, kept while still picked · outside the daily/weekly trade limits · Run now on another day shows the current ranking only (no trades)"
      load={getLowvolMomScan}
      run={runLowvolMomScan}
      shortlistLabel="Monthly pick (shadow, not alerted)"
      emptyText="No ranking yet. The portfolio is rebalanced after the close on the last trading day of each month; Run now shows today's ranking."
    />
  );
}
