"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useState } from "react";
import { ThemeToggle } from "@/components/theme/ThemeToggle";
import { SystemControl } from "@/components/layout/SystemControl";
import { useStoredValue } from "@/lib/stored";
import { logout } from "@/lib/api";
import { toast } from "sonner";
import {
  Home,
  Radar,
  CandlestickChart,
  FlaskConical,
  History,
  Settings,
  TrendingUp,
  PieChart,
  LogOut,
  ClipboardCheck,
  Layers,
  GitCompareArrows,
  Spline,
  Lightbulb,
  Crosshair,
  Waves,
  Rocket,
  Scale,
  type LucideIcon,
  Menu,
  X,
  Zap,
  BookOpen,
  Activity,
  Coins,
  ShieldAlert,
  Beaker,
  NotebookPen,
  Timer,
  ChevronDown,
  ChevronRight,
} from "lucide-react";

type NavItem = {
  href: string;
  label: string;
  icon: LucideIcon;
  hint?: string;
  status?: "live" | "shadow" | "retired" | "rules only";
};

type NavGroup = {
  title?: string;
  collapsible?: boolean;
  items: NavItem[];
};

// Frontend tidy-up (11 Dec 2026): grouped by the day — the live books first, then alerts, review and
// research; shadow, retired and rarely used pages sit under "More" (closed unless you are on one of them).
// Pages off the sidebar still open by URL: the old upstream tools (Top Picks, Market Scan, Strategies,
// News, Deep Analysis, Performance, Top Picks Tracker, Learning Insights, Signal Performance, Confidence
// Calibration, Shadow Trades, Memory Admin, AI Backtest, My Trades), Reversals, VCP, NR7, 52-Week High
// and Pairs (retired).
type Status = "live" | "shadow" | "retired" | "rules only";

const navGroups: NavGroup[] = [
  {
    items: [
      { href: "/", label: "Today", icon: Home, hint: "P&L, regime, what happened today" },
      { href: "/journal", label: "Trade Journal", icon: History, hint: "Every signal, AI decision, outcome" },
    ],
  },
  {
    title: "TRADING",
    items: [
      { href: "/hourly-scan", label: "Futures & MCX", icon: Radar, hint: "Hourly futures, MCX and ORB" },
      { href: "/option-spreads", label: "Option Spreads", icon: Scale, hint: "NIFTY / SENSEX / BANKNIFTY spreads" },
      { href: "/winner-dip-scan", label: "Dip in a Winner", icon: TrendingUp, hint: "Cash: dips in 12-month winners" },
      { href: "/lowvol-momentum", label: "Low-Vol Momentum", icon: TrendingUp, hint: "Monthly cash portfolio", status: "rules only" },
      { href: "/momentum", label: "Momentum Book", icon: Rocket, hint: "Weekly strongest F&O stocks, half risk" },
      { href: "/my-trades", label: "My Futures Trades", icon: Crosshair, hint: "Your trades with a trailing stop" },
    ],
  },
  {
    title: "ALERTS",
    items: [
      { href: "/divergence", label: "RSI Divergence", icon: GitCompareArrows, hint: "Daily reversal warnings" },
      { href: "/chart-patterns", label: "Chart Patterns", icon: Spline, hint: "Trendlines, channels, triangles" },
      { href: "/exit-warnings", label: "Exit Warnings", icon: Waves, hint: "Top signals on longs you hold" },
      { href: "/ideas", label: "Ideas", icon: Lightbulb, hint: "Ideas from X / chats, by source" },
    ],
  },
  {
    title: "REVIEW",
    items: [
      { href: "/postmortem", label: "Weekly Post-mortem", icon: ClipboardCheck, hint: "Saturday review of the week" },
      { href: "/rule-backtests", label: "Rule Backtest", icon: FlaskConical, hint: "Rule sets on history" },
    ],
  },
  {
    // Research papers (27 Nov 2026): own journal, one AI post-mortem a week. The GOLDM + SILVERM
    // time-series momentum book sends Telegram alerts (11 Dec 2026); the rest are shadow.
    title: "RESEARCH",
    items: [
      { href: "/research/journal", label: "Research Journal", icon: BookOpen, hint: "All research trades" },
      { href: "/research/trend", label: "Trend Book", icon: Activity, hint: "Time-series momentum (metals alerted)" },
      { href: "/research/hourly", label: "Hourly Research", icon: Timer, hint: "4H trend trades", status: "shadow" },
      { href: "/research/cash-momentum", label: "Cash Momentum", icon: Coins, hint: "Clenow weekly momentum", status: "shadow" },
      { href: "/research/postmortem", label: "Research Post-mortem", icon: NotebookPen, hint: "Weekly AI review of research" },
    ],
  },
  {
    title: "MORE",
    collapsible: true,
    items: [
      { href: "/sector-leaders", label: "Sector Leaders", icon: TrendingUp, hint: "Leaders of trending sectors", status: "shadow" },
      { href: "/swing-scan", label: "Swing Scan", icon: TrendingUp, hint: "Daily cash swing setups", status: "shadow" },
      { href: "/fhm-scan", label: "First-Half-Hour", icon: Zap, hint: "Opening move into the close", status: "shadow" },
      { href: "/research/risk-switch", label: "Risk Switch", icon: ShieldAlert, hint: "NIFTY drawdown-risk score" },
      { href: "/research/lab", label: "Research Lab", icon: Beaker, hint: "Trend check, win model" },
      { href: "/options-data", label: "Option Data", icon: Layers, hint: "Option history, IV, delta" },
      { href: "/equity-portfolio-analysis", label: "Equity Portfolio", icon: PieChart, hint: "Kite holdings review" },
      { href: "/charts", label: "Charts", icon: CandlestickChart, hint: "Candlestick charts" },
      { href: "/nifty-options", label: "NIFTY Option Buying", icon: Zap, hint: "Old records", status: "retired" },
    ],
  },
  {
    items: [
      { href: "/settings", label: "Settings", icon: Settings },
    ],
  },
];

const STATUS_STYLE: Record<Status, string> = {
  live: "border-green-500/40 text-green-700 dark:text-green-400",
  shadow: "border-amber-500/40 text-amber-700 dark:text-amber-400",
  retired: "border-muted-foreground/30 text-muted-foreground",
  "rules only": "border-sky-500/40 text-sky-700 dark:text-sky-400",
};
const MORE_KEY = "sidebar.more";

const isActiveHref = (pathname: string, href: string) =>
  pathname === href || (href !== "/" && pathname.startsWith(href));

export function Sidebar() {
  const pathname = usePathname();
  const router = useRouter();
  // Phones and portrait tablets: the sidebar is a drawer opened from the top bar.
  const [open, setOpen] = useState(false);
  const [moreStored, setMoreStored] = useStoredValue(MORE_KEY, "0");
  const moreOpen = moreStored === "1";
  const toggleMore = () => setMoreStored(moreOpen ? "0" : "1");
  const current = navGroups.flatMap((g) => g.items).find((i) => isActiveHref(pathname, i.href));

  const signOut = async () => {
    try {
      await logout();
      router.replace("/login");
      router.refresh();
    } catch {
      toast.error("Unable to sign out. Please try again.");
    }
  };

  return (
    <>
    <header className="lg:hidden fixed inset-x-0 top-0 z-40 flex h-12 items-center gap-3 border-b border-border bg-card/95 px-3 backdrop-blur">
      <button
        type="button"
        aria-label="Open menu"
        onClick={() => setOpen(true)}
        className="-ml-1 rounded-md p-2 text-foreground hover:bg-accent"
      >
        <Menu className="h-5 w-5" />
      </button>
      <TrendingUp className="h-5 w-5 text-green-500" />
      <span className="truncate font-semibold">{current?.label ?? "Trading Agent"}</span>
    </header>
    {open && (
      <div className="lg:hidden fixed inset-0 z-40 bg-black/40" aria-hidden="true" onClick={() => setOpen(false)} />
    )}
    <aside
      className={`fixed left-0 top-0 h-full w-72 max-w-[85vw] lg:w-64 bg-card border-r border-border flex flex-col z-50 overflow-y-auto lg:overflow-visible transition-transform duration-200 ${
        open ? "translate-x-0" : "-translate-x-full"
      } lg:translate-x-0`}
    >
      <button
        type="button"
        aria-label="Close menu"
        onClick={() => setOpen(false)}
        className="lg:hidden absolute right-2 top-2 rounded-md p-2 text-muted-foreground hover:bg-accent"
      >
        <X className="h-5 w-5" />
      </button>
      <div className="p-6 border-b border-border">
        <div className="flex items-center gap-2">
          <TrendingUp className="h-6 w-6 text-green-500" />
          <div>
            <h1 className="font-bold text-lg">Trading Agent</h1>
            <p className="text-xs text-muted-foreground">NSE/BSE - Indian Market</p>
          </div>
        </div>
        <div className="mt-4">
          <SystemControl />
        </div>
      </div>

      <nav className="flex-1 p-3 space-y-4 lg:overflow-y-auto">
        {navGroups.map((group, gi) => {
          // "More" opens on click, and is always open while you are on one of its pages.
          const shown = !group.collapsible || moreOpen || group.items.some((i) => isActiveHref(pathname, i.href));
          return (
          <div key={gi}>
            {group.title && (group.collapsible ? (
              <button
                type="button"
                onClick={toggleMore}
                className="flex w-full items-center justify-between px-3 mb-1.5 text-[10px] font-semibold text-muted-foreground uppercase tracking-wider hover:text-foreground"
              >
                <span>{group.title} ({group.items.length})</span>
                {shown ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}
              </button>
            ) : (
              <p className="text-[10px] font-semibold text-muted-foreground uppercase tracking-wider px-3 mb-1.5">
                {group.title}
              </p>
            ))}
            {shown && (
            <div className="space-y-0.5">
              {group.items.map((item) => {
                const isActive = isActiveHref(pathname, item.href);
                return (
                  <Link
                    key={item.href}
                    href={item.href}
                    onClick={() => setOpen(false)}
                    className={`flex items-center gap-3 px-3 py-2.5 lg:py-2 rounded-lg text-sm group ${
                      isActive
                        ? "bg-accent text-accent-foreground font-medium"
                        : "text-muted-foreground hover:text-foreground hover:bg-accent/50"
                    }`}
                  >
                    <item.icon className="h-4 w-4 flex-shrink-0" />
                    <div className="flex-1 min-w-0">
                      <div className="flex items-center gap-1.5">
                        <span className="truncate">{item.label}</span>
                        {item.status && (
                          <span className={`rounded border px-1 text-[9px] leading-4 ${STATUS_STYLE[item.status]}`}>
                            {item.status}
                          </span>
                        )}
                      </div>
                      {item.hint && !isActive && (
                        <div className="text-[10px] text-muted-foreground/70 group-hover:text-muted-foreground truncate">
                          {item.hint}
                        </div>
                      )}
                    </div>
                  </Link>
                );
              })}
            </div>
            )}
          </div>
          );
        })}
      </nav>

      <div className="p-4 border-t border-border space-y-3">
        <div>
          <p className="text-[10px] text-muted-foreground mb-1.5">Appearance</p>
          <ThemeToggle />
        </div>
        <button
          type="button"
          onClick={signOut}
          className="flex items-center gap-2 text-xs text-muted-foreground hover:text-foreground transition-colors"
        >
          <LogOut className="h-3.5 w-3.5" /> Sign out
        </button>
        <div className="text-[10px] text-muted-foreground">
          <p>Powered by Claude · Data: Zerodha Kite</p>
        </div>
      </div>
    </aside>
    </>
  );
}
