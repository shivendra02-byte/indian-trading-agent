"use client";

import { MarketOverview } from "@/components/dashboard/MarketOverview";
import { MyViews } from "@/components/dashboard/MyViews";
import { Watchlist } from "@/components/dashboard/Watchlist";
import { RecentAnalyses } from "@/components/dashboard/RecentAnalyses";
import { AiPicksToday } from "@/components/dashboard/AiPicksToday";
import { WorkflowGuide } from "@/components/dashboard/WorkflowGuide";
import { QuickActions } from "@/components/dashboard/QuickActions";
import { SectorHeatmap } from "@/components/dashboard/SectorHeatmap";
import { FIIDIIBanner } from "@/components/dashboard/FIIDIIBanner";
import { CalendarBanner } from "@/components/dashboard/CalendarBanner";
import { ConcentrationWidget } from "@/components/dashboard/ConcentrationWidget";
import { RegimeBadge } from "@/components/dashboard/RegimeBadge";
import { TodayPnl } from "@/components/dashboard/TodayPnl";
import { Triangles } from "@/components/dashboard/Triangles";
import { BooksToday } from "@/components/dashboard/BooksToday";
import { SystemPerformance } from "@/components/dashboard/SystemPerformance";
import { useStoredValue } from "@/lib/stored";
import { ChevronDown, ChevronRight } from "lucide-react";

function OlderTools() {
  const [stored, setStored] = useStoredValue("today.olderTools", "0");
  const open = stored === "1";
  return (
    <div className="space-y-5">
      <button
        type="button"
        onClick={() => setStored(open ? "0" : "1")}
        className="flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground"
      >
        {open ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}
        Older tools (Top Picks, FII/DII flows, sector heatmap, Deep Analysis, quick actions)
      </button>
      {open && (
        <>
          <FIIDIIBanner />
          <ConcentrationWidget />
          <AiPicksToday />
          <SectorHeatmap />
          <WorkflowGuide />
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
            <RecentAnalyses />
            <QuickActions />
          </div>
        </>
      )}
    </div>
  );
}

function getGreeting() {
  const hour = new Date().getHours();
  if (hour < 12) return "Good morning";
  if (hour < 17) return "Good afternoon";
  return "Good evening";
}

function getDayContext() {
  const hour = new Date().getHours();
  const minute = new Date().getMinutes();
  const totalMin = hour * 60 + minute;
  // IST. Scans run on their own; this line only says where the day is.
  if (totalMin < 9 * 60) return "Before the open. Check last night's alerts and today's events.";
  if (totalMin < 9 * 60 + 15) return "NSE opens at 9:15. MCX is already trading.";
  if (totalMin < 15 * 60 + 30) return "NSE open — scans run after every hourly bar; alerts arrive on Telegram.";
  if (totalMin < 17 * 60) return "NSE closed. Cash scans run after the close; MCX trades on until late evening.";
  if (totalMin < 23 * 60 + 55) return "MCX evening session. Option data and the spread scan update around 7 PM.";
  return "Markets closed. The Trade Journal and Weekly Post-mortem show how the day went.";
}

// Frontend tidy-up (11 Dec 2026): what the trading system needs first — P&L, the regime, today's
// events, your watchlist. The upstream tools (Top Picks, sector heatmap, FII/DII, workflow guide,
// Deep Analysis history, quick actions) are behind "Older tools" and only load when opened.
export default function DashboardPage() {
  return (
    <div className="p-6 space-y-5 max-w-7xl">
      {/* Greeting */}
      <div>
        <h1 className="text-2xl font-bold">{getGreeting()}</h1>
        <p className="text-sm text-muted-foreground mt-1">{getDayContext()}</p>
      </div>

      {/* Your own direction on the market / a stock, kept until you change it (16 Dec 2026) */}
      <MyViews />

      {/* Market Status Bar */}
      <MarketOverview />

      {/* Today's P&L — your futures trades + the system's paper trades (asked 24 Nov 2026) */}
      <TodayPnl />

      {/* Triangle shortlist and breakout trades, NIFTY 500, on trial (asked 24 Dec 2026) */}
      <Triangles />

      {/* Paper trades of the strategies from the books (asked 28 Dec 2026) */}
      <BooksToday />

      {/* How the system has done so far: numbers + running total (asked 17 Dec 2026) */}
      <SystemPerformance />

      {/* The trading engine's NIFTY regime */}
      <RegimeBadge />

      {/* Calendar / Events Banner */}
      <CalendarBanner />

      <Watchlist />

      <OlderTools />
    </div>
  );
}
