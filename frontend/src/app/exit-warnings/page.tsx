"use client";

import { ExitWarnings } from "@/components/scans/ExitWarnings";

export default function ExitWarningsPage() {
  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-2xl font-semibold">Exit warnings — retired 11 Dec 2026</h1>
        <p className="text-sm text-muted-foreground">
          Minervini top signals on the longs you hold, checked after each NSE close. Information only.
        </p>
      </div>
      <ExitWarnings />
    </div>
  );
}
