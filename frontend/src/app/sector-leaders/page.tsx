"use client";

import { CashUniverseCard } from "@/components/scans/CashUniverseCard";
import { ScanView } from "@/components/scans/ScanView";
import { SectorTrends } from "@/components/scans/SectorTrends";
import { getSectorLeadersScan, runSectorLeadersScan } from "@/lib/api";

export default function SectorLeadersPage() {
  return (
    <div className="space-y-4">
      <ScanView
        title="Sector Leaders (cash, shadow)"
        subtitle="Shadow from 9 Dec 2026: tracked in the journal, no AI review or alert until its backtest proves an edge · F&O + NIFTY 500 stocks · sector index (NIFTY IT, AUTO, PHARMA, FMCG, METAL, FIN SERVICE, ENERGY, REALTY, INFRA …) must be STRONG_UP or MODERATE_UP on the engine's regime; Midcap 100 / Smallcap 100 members also need that index up · stock beats its sector over 3 months and ranks top 3 in it · close > EMA50, EMA20 > EMA50 · pullback to the 20-day average in the last 5 bars · buy the first close above the previous bar's high · stop under the pullback low (1–3 ATR, ≤ 8%), target 2.5R, breakeven at 1R then a 2 ATR trail, out after 30 trading days at the latest"
        load={getSectorLeadersScan}
        run={runSectorLeadersScan}
        emptyText="No scan yet. It runs with the other cash scans after the close (from 15:45)."
      />
      <SectorTrends />
      <CashUniverseCard />
    </div>
  );
}
