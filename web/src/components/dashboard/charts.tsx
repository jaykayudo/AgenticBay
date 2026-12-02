"use client";

import { ArrowDownRight, ArrowUpRight, Minus } from "lucide-react";
import { useState } from "react";

import { cn } from "@/lib/utils";

/** Pieces shared by the user's Analytics and the owner's dashboards: date ranges,
 * KPI tiles with the previous-period change, chart cards with a table view. */

export const RANGES = [
  { value: "7d", label: "7 days", days: 7 },
  { value: "30d", label: "30 days", days: 30 },
  { value: "90d", label: "90 days", days: 90 },
  { value: "12m", label: "12 months", days: 365 },
  { value: "custom", label: "Custom", days: 0 },
] as const;

/** Round y-axis ticks: 0 and four equal steps of 1, 2, 2.5 or 5 × 10ⁿ covering `max`. */
export function niceTicks(max: number): number[] {
  if (!(max > 0)) return [0, 1];
  const raw = max / 4;
  const power = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * power).find((s) => s >= raw) ?? raw;
  return [0, 1, 2, 3, 4].map((i) => Number((i * step).toPrecision(12)));
}

export function isoDay(date: Date): string {
  return date.toISOString().slice(0, 10);
}

/** The query for a range: dates, and a granularity that keeps the bars readable. */
export function rangeQuery(
  range: string,
  from: string | null,
  to: string | null
): { from: string; to: string; granularity: "day" | "week" | "month" } {
  const today = new Date();
  const preset = RANGES.find((r) => r.value === range && r.days);
  let start: string;
  let end: string;
  if (preset) {
    end = isoDay(today);
    start = isoDay(new Date(today.getTime() - (preset.days - 1) * 86_400_000));
  } else {
    end = to || isoDay(today);
    start = from || isoDay(new Date(new Date(end).getTime() - 29 * 86_400_000));
  }
  const days = (new Date(end).getTime() - new Date(start).getTime()) / 86_400_000 + 1;
  const granularity: "day" | "week" | "month" = days <= 31 ? "day" : days <= 120 ? "week" : "month";
  return { from: start, to: end, granularity };
}

export const TICK = { fill: "var(--muted-foreground)", fontSize: 12 };
export const TOOLTIP: React.CSSProperties = {
  background: "var(--popover)",
  color: "var(--popover-foreground)",
  border: "1px solid var(--border)",
  borderRadius: 8,
  fontSize: 12,
};

export type Change = { pct: number | null } | null;

/** The change of `key` against `previous`, as a percentage (null without a base). */
export function change<K extends string>(
  kpis: Partial<Record<K, unknown>> & { previous: Partial<Record<K, unknown>> },
  key: K
): Change {
  const now = Number(kpis[key] ?? NaN);
  const before = Number(kpis.previous[key] ?? NaN);
  if (Number.isNaN(now) || Number.isNaN(before)) return null;
  if (before === 0) return { pct: now === 0 ? 0 : null };
  return { pct: Math.round(((now - before) / before) * 100) };
}

export function Kpi({
  label,
  value,
  change: delta,
  invert = false,
}: {
  label: string;
  value: React.ReactNode;
  change: Change;
  /** a rise is not good news (spend, delivery time): show it neutral */
  invert?: boolean;
}) {
  const pct = delta?.pct;
  const Icon =
    pct === null || pct === undefined || pct === 0
      ? Minus
      : pct > 0
        ? ArrowUpRight
        : ArrowDownRight;
  return (
    <div className="rounded-xl border bg-card p-4">
      <p className="text-sm text-muted-foreground">{label}</p>
      <p className="mt-1 font-display text-2xl font-semibold">{value}</p>
      <p
        className={cn(
          "mt-1 flex items-center gap-1 text-xs text-muted-foreground",
          !invert && pct && pct > 0 && "text-status-success"
        )}
      >
        {delta === null ? null : <Icon className="size-3.5" aria-hidden />}
        {delta === null
          ? "No earlier data"
          : pct === null || pct === undefined
            ? "New this period"
            : `${pct > 0 ? "+" : ""}${pct}% vs previous period`}
      </p>
    </div>
  );
}

export function ChartCard({
  title,
  legend,
  table,
  children,
}: {
  title: string;
  legend?: { label: string; color: string }[];
  table: { head: string[]; rows: string[][] };
  children: React.ReactNode;
}) {
  const [asTable, setAsTable] = useState(false);
  return (
    <section aria-label={title} className="rounded-xl border bg-card p-4">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <h2 className="font-display text-base font-semibold">{title}</h2>
        <button
          type="button"
          aria-pressed={asTable}
          onClick={() => setAsTable(!asTable)}
          className="rounded-md px-2 py-0.5 text-xs text-muted-foreground hover:bg-muted aria-pressed:bg-muted aria-pressed:text-foreground"
        >
          Table
        </button>
      </div>
      {legend && legend.length > 0 && !asTable ? (
        <ul
          className="mb-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground"
          aria-label="Legend"
        >
          {legend.map((l) => (
            <li key={l.label} className="flex items-center gap-1.5">
              <span aria-hidden className="size-2.5 rounded-sm" style={{ background: l.color }} />
              {l.label}
            </li>
          ))}
        </ul>
      ) : null}
      {asTable ? (
        <div className="max-h-72 overflow-auto">
          <table className="w-full text-left text-sm">
            <thead className="text-xs text-muted-foreground">
              <tr>
                {table.head.map((h) => (
                  <th key={h} scope="col" className="py-1 pr-3 font-medium">
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="tabular">
              {table.rows.map((row, i) => (
                <tr key={i} className="border-t">
                  {row.map((cell, j) => (
                    <td key={j} className="py-1 pr-3">
                      {cell}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <div>{children}</div>
      )}
    </section>
  );
}
