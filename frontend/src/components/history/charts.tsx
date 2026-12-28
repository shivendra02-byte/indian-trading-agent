"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import { rupees, shortRupees } from "@/lib/tradeStats";

// Small SVG charts of the Trade History page, drawn at the card's real width so text never shrinks on a phone.

function useWidth() {
  const ref = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  useEffect(() => {
    if (!ref.current) return;
    const watch = new ResizeObserver(([e]) => setWidth(Math.floor(e.contentRect.width)));
    watch.observe(ref.current);
    return () => watch.disconnect();
  }, []);
  return [ref, width] as const;
}

/** Round axis steps covering [lo, hi] and zero. */
function ticks(lo: number, hi: number, n = 4): number[] {
  const a = Math.min(0, lo), b = Math.max(0, hi);
  const raw = (b - a || 1) / n, mag = 10 ** Math.floor(Math.log10(raw));
  const step = ([1, 2, 2.5, 5, 10].find((m) => m * mag >= raw) ?? 10) * mag;
  const out: number[] = [];
  for (let v = Math.floor(a / step) * step; v < b + step * 0.999; v += step) out.push(Math.round(v * 100) / 100);
  return out;
}

export type Series = { name: string; color: string; values: number[] };

export function LineChart({ series, labels, tip, area = false, dots = false, height = 260, label }: {
  series: Series[];
  labels: string[];
  tip: (i: number) => ReactNode;
  area?: boolean;
  dots?: boolean;
  height?: number;
  label: string;
}) {
  const [ref, width] = useWidth();
  const [at, setAt] = useState<number | null>(null);
  const n = Math.max(...series.map((s) => s.values.length), 1);
  const all = series.flatMap((s) => s.values);
  const marks = ticks(Math.min(...all, 0), Math.max(...all, 0));
  const lo = marks[0], hi = marks[marks.length - 1];
  const left = 50, right = 12, top = 8, bottom = 24;
  const x = (i: number) => left + (n === 1 ? 0.5 : i / (n - 1)) * Math.max(0, width - left - right);
  const y = (v: number) => top + ((hi - v) / (hi - lo || 1)) * (height - top - bottom);
  const path = (v: number[]) => v.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(p).toFixed(1)}`).join("");
  const every = Math.max(1, Math.ceil(n / Math.max(2, Math.floor((width - left) / 80))));
  const move = (clientX: number, box: DOMRect) => {
    const p = (clientX - box.left - left) / Math.max(1, width - left - right);
    setAt(Math.max(0, Math.min(n - 1, Math.round(p * (n - 1)))));
  };
  return (
    <div ref={ref} className="relative" style={{ height }}>
      {width > 0 && (
        <svg width={width} height={height} role="img" aria-label={label} className="block touch-pan-y"
             onPointerMove={(e) => move(e.clientX, e.currentTarget.getBoundingClientRect())}
             onPointerDown={(e) => move(e.clientX, e.currentTarget.getBoundingClientRect())}
             onPointerLeave={() => setAt(null)}>
          {marks.map((v) => (
            <g key={v}>
              <line x1={left} x2={width - right} y1={y(v)} y2={y(v)} stroke="var(--border)" strokeWidth={v === 0 ? 1.5 : 1} />
              <text x={left - 8} y={y(v) + 4} textAnchor="end" className="fill-muted-foreground text-[11px]">{shortRupees(v)}</text>
            </g>
          ))}
          {labels.map((l, i) => i % every === 0 && (
            <text key={i} x={x(i)} y={height - 6} textAnchor={i === 0 ? "start" : i === n - 1 ? "end" : "middle"}
                  className="fill-muted-foreground text-[11px]">{l}</text>
          ))}
          {series.map((s) => (
            <g key={s.name}>
              {area && s.values.length > 1 && (
                <path d={`${path(s.values)}L${x(s.values.length - 1)},${y(0)}L${x(0)},${y(0)}Z`}
                      fill={s.color === "var(--loss)" ? "var(--loss)" : "var(--profit)"} fillOpacity={0.15} />
              )}
              <path d={path(s.values)} fill="none" stroke={s.color} strokeWidth={2} strokeLinejoin="round" />
              {(dots || s.values.length === 1) && s.values.length < 80 && s.values.map((v, i) => (
                <circle key={i} cx={x(i)} cy={y(v)} r={2.5} fill={s.color} />
              ))}
              {at !== null && at < s.values.length && (
                <circle cx={x(at)} cy={y(s.values[at])} r={4.5} fill={s.color} stroke="var(--card)" strokeWidth={1.5} />
              )}
            </g>
          ))}
          {at !== null && <line x1={x(at)} x2={x(at)} y1={top} y2={height - bottom} stroke="var(--muted-foreground)" strokeDasharray="3 3" />}
        </svg>
      )}
      {at !== null && (
        <div className="pointer-events-none absolute top-2 z-10 w-48 rounded-lg bg-popover p-2.5 text-xs shadow-lg ring-1 ring-border"
             style={{ left: Math.max(0, Math.min(width - 192, x(at) > width / 2 ? x(at) - 204 : x(at) + 12)) }}>
          {tip(at)}
        </div>
      )}
    </div>
  );
}

export type Bar = { key: string; note?: string; values: { name: string; value: number; color?: string }[] };

/** Bars up for profit and down for loss, with the ₹ on each bar. Several values per key stand side by side. */
export function BarChart({ bars, height = 240, label, minSlot = 56, newest = false }: {
  bars: Bar[]; height?: number; label: string; minSlot?: number; newest?: boolean;
}) {
  const [ref, width] = useWidth();
  useEffect(() => {
    if (newest && ref.current) ref.current.scrollLeft = ref.current.scrollWidth;      // open on the latest day
  }, [newest, ref, width, bars.length]);
  const all = bars.flatMap((b) => b.values.map((v) => v.value));
  const marks = ticks(Math.min(...all, 0), Math.max(...all, 0));
  const lo = marks[0], hi = marks[marks.length - 1];
  const left = 50, top = 18, bottom = 40;
  const inner = Math.max(width, left + bars.length * minSlot);                 // too many bars: scroll sideways
  const slot = (inner - left) / Math.max(1, bars.length);
  const y = (v: number) => top + ((hi - v) / (hi - lo || 1)) * (height - top - bottom);
  return (
    <div ref={ref} className="overflow-x-auto" style={{ minHeight: height }}>
      {width > 0 && (
        <svg width={inner} height={height} role="img" aria-label={label} className="block">
          {marks.map((v) => (
            <g key={v}>
              <line x1={left} x2={inner} y1={y(v)} y2={y(v)} stroke="var(--border)" strokeWidth={v === 0 ? 1.5 : 1} />
              <text x={left - 8} y={y(v) + 4} textAnchor="end" className="fill-muted-foreground text-[11px]">{shortRupees(v)}</text>
            </g>
          ))}
          {bars.map((b, i) => {
            const w = Math.min(48, (slot * 0.62) / b.values.length);
            const mid = left + slot * (i + 0.5);
            return (
              <g key={b.key}>
                {b.values.map((v, j) => {
                  const x0 = mid + (j - b.values.length / 2) * w;
                  const h = Math.max(1.5, Math.abs(y(v.value) - y(0)));
                  return (
                    <g key={v.name}>
                      <title>{`${b.key} ${v.name}: ${rupees(v.value)}`}</title>
                      <rect x={x0 + 1} width={w - 2} y={v.value >= 0 ? y(0) - h : y(0)} height={h} rx={3}
                            fill={v.color ?? (v.value >= 0 ? "var(--profit)" : "var(--loss)")} />
                      {b.values.length === 1 && (
                        <text x={mid} y={v.value >= 0 ? y(0) - h - 5 : y(0) + h + 12} textAnchor="middle"
                              className="text-[11px] font-semibold" fill={v.value >= 0 ? "var(--profit)" : "var(--loss)"}>
                          {shortRupees(v.value)}
                        </text>
                      )}
                    </g>
                  );
                })}
                <text x={mid} y={height - 20} textAnchor="middle" className="fill-foreground text-[11px] font-medium">{b.key}</text>
                {b.note && <text x={mid} y={height - 6} textAnchor="middle" className="fill-muted-foreground text-[10px]">{b.note}</text>}
              </g>
            );
          })}
        </svg>
      )}
    </div>
  );
}

export function Ring({ pct, color }: { pct: number | null; color: string }) {
  const c = 2 * Math.PI * 31;
  return (
    <svg viewBox="0 0 76 76" className="mx-auto h-[76px] w-[76px]" role="img" aria-label={pct === null ? "no trades" : `${pct.toFixed(1)}%`}>
      <circle cx={38} cy={38} r={31} fill="none" stroke="var(--border)" strokeWidth={7} />
      {pct !== null && pct > 0 && (
        <circle cx={38} cy={38} r={31} fill="none" stroke={color} strokeWidth={7} strokeLinecap="round"
                strokeDasharray={`${(c * pct) / 100} ${c}`} transform="rotate(-90 38 38)" />
      )}
      <text x={38} y={42} textAnchor="middle" className="fill-foreground text-[13px] font-bold">{pct === null ? "–" : `${pct.toFixed(1)}%`}</text>
    </svg>
  );
}
