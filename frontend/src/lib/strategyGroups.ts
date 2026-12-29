"use client";

import { useEffect, useState } from "react";
import { getStrategyGroups } from "@/lib/api";
import { errorMessage } from "@/lib/utils";

// GET /api/journal/strategies (backend/groups.py): every strategy is in one of two groups (29 Dec 2026).
export type GroupName = "live" | "research";
export type StrategyInfo = {
  key: string;
  name: string;
  page: string;
  backtest: string;
  tune: string | null;          // the Auto-Tune strategy that tests it (null = not tuned)
  tuned_with: boolean;          // a copy: tuned together with its original
  record?: {
    closed: number; open: number; waiting: number; win_rate: number | null; total_r: number | null; avg_r: number | null; enough: boolean;
  };
  error?: string;
};
export type Groups = Record<GroupName, StrategyInfo[]>;

export const GROUP_NAME: Record<GroupName, string> = { live: "Live", research: "Research" };
export const GROUP_ABOUT: Record<GroupName, string> = {
  live: "Paper trades you are told about: Telegram alerts, Today's P&L and the weekly live total.",
  research: "Tracked the same way, without alerts, and not in Today's P&L.",
};

export function useStrategyGroups(): { groups: Groups | null; failed: string | null } {
  const [groups, setGroups] = useState<Groups | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  useEffect(() => {
    let alive = true;
    getStrategyGroups()
      .then((r) => alive && setGroups(r as Groups))
      .catch((e) => alive && setFailed(errorMessage(e, "Could not load the strategies")));
    return () => {
      alive = false;
    };
  }, []);
  return { groups, failed };
}
