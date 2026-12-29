import { AutoTunePanel } from "@/components/autotune/AutoTunePanel";

// Live strategies only (29 Dec 2026). The strategies from the books are tuned in their own runs, so they have their own button.
export default function AutoTunePage() {
  return (
    <>
      <AutoTunePanel />
      <div className="space-y-4 border-t p-4 sm:p-6">
        <h2 className="text-xl font-bold">Live strategies from the books</h2>
        <AutoTunePanel group="books" />
      </div>
    </>
  );
}
