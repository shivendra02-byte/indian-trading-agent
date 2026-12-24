"use client";

import { useState } from "react";
import { toast } from "sonner";
import { setJournalQuantity } from "@/lib/api";
import { errorMessage } from "@/lib/utils";

/** The shares (cash) or lots (futures) you really bought. Empty = the system's size. */
export function QuantityInput({ id, own, system, unit, onSaved }: {
  id: number;
  own: number | null;
  system?: number | null;
  unit: string;
  onSaved?: () => void;
}) {
  const [text, setText] = useState(own ? String(own) : "");
  const [saved, setSaved] = useState(own);
  const save = async () => {
    const next = text.trim() === "" ? null : Number(text);
    if (next === saved) return;
    if (next !== null && (!Number.isInteger(next) || next <= 0)) {
      toast.error("Enter a whole number above 0, or leave it empty");
      return;
    }
    try {
      await setJournalQuantity(id, next);
      setSaved(next);
      onSaved?.();
    } catch (e) {
      toast.error(errorMessage(e, "Could not save the quantity"));
    }
  };
  return (
    <input
      type="number" inputMode="numeric" min={1} step={1} value={text}
      placeholder={system ? String(system) : `your ${unit}`}
      aria-label={`Your ${unit}`} title={`How many ${unit} you really bought. Empty = the system's size.`}
      className="w-20 rounded border bg-background px-1 py-0.5"
      onChange={(e) => setText(e.target.value)}
      onBlur={() => void save()}
      onKeyDown={(e) => { if (e.key === "Enter") e.currentTarget.blur(); }}
    />
  );
}
