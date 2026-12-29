"use client";

import { Download } from "lucide-react";
import { journalsFileUrl } from "@/lib/api";

/** One Excel file with every journal: trades, option spreads (live and shadow) and research. */
export function DownloadJournals() {
  return (
    <a href={journalsFileUrl()} title="One Excel file: trade journal, option spreads (live and research) and research journal, from the start"
       className="inline-flex h-8 items-center gap-1 whitespace-nowrap rounded border px-3 text-xs text-primary hover:bg-muted">
      <Download className="h-4 w-4" /> Download all journals (Excel)
    </a>
  );
}
