"use client";

import { useCallback, useSyncExternalStore } from "react";

// A small browser-remembered value (frontend tidy-up, 11 Dec 2026). useSyncExternalStore gives the
// server render ``fallback`` and the browser the stored value without a hydration mismatch.
// Storage can be missing or throw (private mode, embedded views): then the value just isn't kept.
const EVENT = "stored-value-change";

function read(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

function subscribe(onChange: () => void): () => void {
  window.addEventListener(EVENT, onChange);
  window.addEventListener("storage", onChange);
  return () => {
    window.removeEventListener(EVENT, onChange);
    window.removeEventListener("storage", onChange);
  };
}

export function useStoredValue(key: string, fallback: string): [string, (v: string) => void] {
  const value = useSyncExternalStore(
    subscribe,
    () => read(key) ?? fallback,
    () => fallback,
  );
  const set = useCallback(
    (v: string) => {
      try {
        window.localStorage.setItem(key, v);
      } catch {
        /* not kept */
      }
      window.dispatchEvent(new Event(EVENT));
    },
    [key],
  );
  return [value, set];
}
