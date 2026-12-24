import { clsx, type ClassValue } from "clsx"
import { twMerge } from "tailwind-merge"

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}

/** The message of a thrown value, or `fallback` when it has none. */
export function errorMessage(error: unknown, fallback: string): string {
  return (error instanceof Error && error.message) || fallback;
}

/** How a setup is shown (25 Nov 2026): a breakout short is a "breakdown"; the stored setup stays "breakout". */
export function setupName(setup: string | null | undefined, direction?: string | null): string {
  if (!setup) return "";
  if (setup === "breakout" && direction === "short") return "breakdown";
  if (setup === "mcx_trend" || setup === "trend_pullback") return "trend pullback";
  if (setup === "vcp") return "VCP breakout";
  if (setup === "pullback_wide") return "pullback (wide)";
  if (setup === "breakout_10") return direction === "short" ? "10-bar breakdown" : "10-bar breakout";
  if (setup === "fhm") return "first-half-hour momentum";
  if (setup === "high52") return "52-week-high breakout";
  if (setup === "winner_dip") return "dip in a winner";
  if (setup === "lowvol_mom") return "low-vol momentum";
  if (setup === "sector_leaders") return "sector leader";
  if (setup === "asc_triangle") return "ascending triangle";
  if (setup === "desc_triangle") return "descending triangle";
  if (setup === "orb") return "ORB (stock in play)";
  if (setup === "nr7") return "NR7 breakout";
  if (setup === "rsi14_fade") return "RSI 14 fade";
  if (setup === "rsi2_fade") return "RSI 2 fade";
  if (setup === "expansion_breakout") return "expansion breakout";
  if (setup === "sweep_trend") return "liquidity sweep (trend)";
  if (setup === "sweep_range") return "liquidity sweep (range)";
  if (setup === "trend_day_index") return "trend day, index";
  if (setup === "trend_day_stock") return "trend day, stock";
  if (setup === "first_hour_break") return "first-hour break (control)";
  if (setup === "orb15_first") return "opening range, first breakout";
  if (setup === "orb15_retest") return "opening range, retest";
  if (setup === "vol_reclaim") return "high-volume candle reclaim";
  if (setup === "any_reclaim") return "normal-volume reclaim (control)";
  if (setup === "trendline_bounce") return "trendline bounce";
  if (setup === "trendline_break") return direction === "short" ? "trendline breakdown" : "trendline break";
  if (setup === "triangle_breakout") return "triangle breakout";
  if (setup === "reversal") return direction === "short" ? "top reversal" : "bottom reversal";
  return setup.replace(/_/g, " ");
}
