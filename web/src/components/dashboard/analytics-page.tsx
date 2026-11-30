"use client";

import { ArrowDownRight, ArrowUpRight, Minus } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import {
  EmptyState,
  ErrorState,
  Money,
  PageHeader,
  Skeleton,
  StatusBadge,
  chainName,
} from "@/components/kit";
import { buttonVariants } from "@/components/ui/button";
import { errorMessage } from "@/lib/api/errors";
import { type AnalyticsQuery, useAnalytics, useChains } from "@/lib/api/queries";
import type { components } from "@/lib/api/schema";
import { cn } from "@/lib/utils";

import { formatDate, formatSeconds, jobTitle } from "./format";

type Analytics = components["schemas"]["AnalyticsRead"];
type KpiValues = components["schemas"]["KpiValues"];

const RANGES = [
  { value: "7d", label: "7 days", days: 7 },
  { value: "30d", label: "30 days", days: 30 },
  { value: "90d", label: "90 days", days: 90 },
  { value: "12m", label: "12 months", days: 365 },
  { value: "custom", label: "Custom", days: 0 },
] as const;

// Fixed slots: a chain or a status keeps its colour whatever the filter shows.
const CHAIN_COLOR: Record<string, string> = {
  ARC: "var(--series-1)",
  SOLANA: "var(--series-2)",
  STELLAR: "var(--series-3)",
};
const STATUS_SERIES = [
  { key: "active", label: "Active", color: "var(--series-1)" },
  { key: "completed", label: "Completed", color: "var(--series-2)" },
  { key: "cancelled", label: "Cancelled", color: "var(--series-3)" },
  { key: "disputed", label: "Disputed", color: "var(--series-4)" },
] as const;
const CATEGORY_COLORS = ["var(--series-1)", "var(--series-2)", "var(--series-3)"];

/** Round y-axis ticks: 0 and four equal steps of 1, 2, 2.5 or 5 × 10ⁿ covering `max`. */
export function niceTicks(max: number): number[] {
  if (!(max > 0)) return [0, 1];
  const raw = max / 4;
  const power = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * power).find((s) => s >= raw) ?? raw;
  return [0, 1, 2, 3, 4].map((i) => Number((i * step).toPrecision(12)));
}

function isoDay(date: Date): string {
  return date.toISOString().slice(0, 10);
}

/** The query for a range: dates, and a granularity that keeps the bars readable. */
function rangeQuery(range: string, from: string | null, to: string | null, chain: string | null) {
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
  const granularity = days <= 31 ? "day" : days <= 120 ? "week" : "month";
  return { from: start, to: end, granularity, chain: chain || undefined } as AnalyticsQuery;
}

/** The user's analytics (FE-11): KPIs against the previous period and four charts. */
export function AnalyticsPage() {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const range = params.get("range") ?? "30d";
  const query = rangeQuery(range, params.get("from"), params.get("to"), params.get("chain"));
  const data = useAnalytics(query);
  const chains = useChains();

  const set = (changes: Record<string, string | null>) => {
    const next = new URLSearchParams(params);
    for (const [key, value] of Object.entries(changes)) {
      if (value) next.set(key, value);
      else next.delete(key);
    }
    router.replace(`${pathname}?${next}`, { scroll: false });
  };

  return (
    <div className="space-y-6">
      <PageHeader
        title="Analytics"
        description="What your agent spent, on what, and how it went."
      />

      <div className="flex flex-wrap items-center gap-3" role="group" aria-label="Filters">
        <div className="inline-flex rounded-lg border p-0.5" role="radiogroup" aria-label="Range">
          {RANGES.map((r) => (
            <button
              key={r.value}
              type="button"
              role="radio"
              aria-checked={range === r.value}
              onClick={() =>
                set(
                  r.value === "custom"
                    ? { range: "custom", from: query.from ?? null, to: query.to ?? null }
                    : { range: r.value === "30d" ? null : r.value, from: null, to: null }
                )
              }
              className="rounded-md px-3 py-1 text-sm aria-checked:bg-primary aria-checked:text-primary-foreground"
            >
              {r.label}
            </button>
          ))}
        </div>
        {range === "custom" ? (
          <span className="flex items-center gap-2 text-sm">
            <input
              type="date"
              aria-label="From"
              value={query.from ?? ""}
              max={query.to ?? undefined}
              onChange={(e) => set({ from: e.target.value })}
              className="h-8 rounded-lg border bg-transparent px-2"
            />
            –
            <input
              type="date"
              aria-label="To"
              value={query.to ?? ""}
              min={query.from ?? undefined}
              onChange={(e) => set({ to: e.target.value })}
              className="h-8 rounded-lg border bg-transparent px-2"
            />
          </span>
        ) : null}
        <select
          aria-label="Chain"
          value={params.get("chain") ?? ""}
          onChange={(e) => set({ chain: e.target.value || null })}
          className="h-8 rounded-lg border bg-transparent px-2 text-sm"
        >
          <option value="">All chains</option>
          {(chains.data ?? []).map((c) => (
            <option key={c.chain} value={c.chain}>
              {c.displayName}
            </option>
          ))}
        </select>
      </div>

      {data.isPending ? (
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          {Array.from({ length: 8 }, (_, i) => (
            <Skeleton key={i} className="h-24 rounded-xl" />
          ))}
        </div>
      ) : data.isError ? (
        <ErrorState message={errorMessage(data.error)} onRetry={() => data.refetch()} />
      ) : data.data.kpis.jobs === 0 && data.data.kpis.previous.jobs === 0 ? (
        <EmptyState
          title="Run your first job to see analytics"
          description="Spending, jobs and your most used agents show up here once your agent hires one."
          action={
            <Link href="/user-dashboard/sessions?new=1" className={buttonVariants()}>
              Start a session
            </Link>
          }
        />
      ) : (
        <Dashboard data={data.data} />
      )}
    </div>
  );
}

function Dashboard({ data }: { data: Analytics }) {
  const { kpis } = data;
  const chainsSeen = Array.from(
    new Set(data.series.spend.flatMap((p) => Object.keys(p.byChain)))
  ).sort((a, b) => Object.keys(CHAIN_COLOR).indexOf(a) - Object.keys(CHAIN_COLOR).indexOf(b));
  const spendTicks = niceTicks(
    Math.max(
      0,
      ...data.series.spend.map((p) =>
        Object.values(p.byChain).reduce((sum, v) => sum + Number(v), 0)
      )
    )
  );
  const jobTicks = niceTicks(
    Math.max(
      0,
      ...data.series.jobsByStatus.map((p) => p.active + p.completed + p.cancelled + p.disputed)
    )
  ).filter((t) => Number.isInteger(t));
  const spend = data.series.spend.map((p) => ({
    period: p.period,
    ...Object.fromEntries(chainsSeen.map((c) => [c, Number(p.byChain[c] ?? 0)])),
  }));
  const label = (period: string) =>
    new Date(`${period}T00:00:00`).toLocaleDateString(undefined, {
      day: data.range.granularity === "month" ? undefined : "numeric",
      month: "short",
      year: data.range.granularity === "month" ? "2-digit" : undefined,
    });

  const categories = data.byCategory.slice(0, 3).map((c, i) => ({
    name: c.category,
    value: Number(c.spent),
    color: CATEGORY_COLORS[i],
  }));
  const rest = data.byCategory.slice(3).reduce((sum, c) => sum + Number(c.spent), 0);
  if (rest > 0) categories.push({ name: "Other", value: rest, color: "var(--series-other)" });

  return (
    <div className="space-y-8">
      <section aria-label="Key figures" className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Kpi label="Jobs" value={String(kpis.jobs)} change={change(kpis, "jobs")} />
        <Kpi
          label="Agents used"
          value={String(kpis.agentsUsed)}
          change={change(kpis, "agentsUsed")}
        />
        <Kpi
          label="Spent"
          value={<Money amount={kpis.spent} token="USDC" />}
          change={change(kpis, "spent")}
          invert
        />
        <Kpi
          label="Refunded"
          value={<Money amount={kpis.refunded} token="USDC" />}
          change={change(kpis, "refunded")}
        />
        <Kpi
          label="Given to agents to spend"
          value={<Money amount={kpis.principalFunded} token="USDC" />}
          change={change(kpis, "principalFunded")}
        />
        <Kpi
          label="Accepted"
          value={
            kpis.acceptanceRate === null || kpis.acceptanceRate === undefined
              ? "—"
              : `${Math.round(kpis.acceptanceRate * 100)}%`
          }
          change={change(kpis, "acceptanceRate")}
        />
        <Kpi
          label="Average time to deliver"
          value={formatSeconds(kpis.avgDeliverSec)}
          change={change(kpis, "avgDeliverSec")}
          invert
        />
      </section>

      <div className="grid gap-6 lg:grid-cols-2">
        <ChartCard
          title="Spend over time"
          legend={chainsSeen.map((c) => ({
            label: chainName(c),
            color: CHAIN_COLOR[c] ?? "var(--series-other)",
          }))}
          table={{
            head: ["Period", ...chainsSeen.map(chainName)],
            rows: data.series.spend.map((p) => [
              label(p.period),
              ...chainsSeen.map((c) => `${p.byChain[c] ?? "0"} USDC`),
            ]),
          }}
        >
          <ResponsiveContainer width="100%" height={240}>
            <BarChart
              data={spend}
              margin={{ top: 8, right: 8, bottom: 0, left: -12 }}
              barCategoryGap="30%"
            >
              <CartesianGrid vertical={false} stroke="var(--border)" />
              <XAxis
                dataKey="period"
                tickFormatter={label}
                tickLine={false}
                axisLine={false}
                tick={TICK}
                minTickGap={16}
              />
              <YAxis
                tickLine={false}
                axisLine={false}
                tick={TICK}
                width={48}
                ticks={spendTicks}
                domain={[0, spendTicks.at(-1) ?? 1]}
              />
              <Tooltip
                cursor={{ fill: "var(--muted)" }}
                contentStyle={TOOLTIP}
                labelFormatter={(p) => label(String(p))}
                formatter={(value, name) => [`${value} USDC`, chainName(String(name))]}
              />
              {chainsSeen.map((c, i) => (
                <Bar
                  key={c}
                  dataKey={c}
                  stackId="spend"
                  fill={CHAIN_COLOR[c] ?? "var(--series-other)"}
                  stroke="var(--card)"
                  strokeWidth={1}
                  radius={i === chainsSeen.length - 1 ? [4, 4, 0, 0] : 0}
                  maxBarSize={28}
                />
              ))}
            </BarChart>
          </ResponsiveContainer>
        </ChartCard>

        <ChartCard
          title="Jobs by status"
          legend={STATUS_SERIES.map((s) => ({ label: s.label, color: s.color }))}
          table={{
            head: ["Period", ...STATUS_SERIES.map((s) => s.label)],
            rows: data.series.jobsByStatus.map((p) => [
              label(p.period),
              ...STATUS_SERIES.map((s) => String(p[s.key])),
            ]),
          }}
        >
          <ResponsiveContainer width="100%" height={240}>
            <BarChart
              data={data.series.jobsByStatus}
              margin={{ top: 8, right: 8, bottom: 0, left: -12 }}
              barCategoryGap="30%"
            >
              <CartesianGrid vertical={false} stroke="var(--border)" />
              <XAxis
                dataKey="period"
                tickFormatter={label}
                tickLine={false}
                axisLine={false}
                tick={TICK}
                minTickGap={16}
              />
              <YAxis
                tickLine={false}
                axisLine={false}
                tick={TICK}
                width={48}
                allowDecimals={false}
                ticks={jobTicks}
                domain={[0, jobTicks.at(-1) ?? 1]}
              />
              <Tooltip
                cursor={{ fill: "var(--muted)" }}
                contentStyle={TOOLTIP}
                labelFormatter={(p) => label(String(p))}
              />
              {STATUS_SERIES.map((s, i) => (
                <Bar
                  key={s.key}
                  dataKey={s.key}
                  name={s.label}
                  stackId="jobs"
                  fill={s.color}
                  stroke="var(--card)"
                  strokeWidth={1}
                  radius={i === STATUS_SERIES.length - 1 ? [4, 4, 0, 0] : 0}
                  maxBarSize={28}
                />
              ))}
            </BarChart>
          </ResponsiveContainer>
        </ChartCard>

        <ChartCard
          title="Top agents by spend"
          table={{
            head: ["Agent", "Spent", "Jobs"],
            rows: data.topAgents.map((t) => [t.agent.name, `${t.spent} USDC`, String(t.jobs)]),
          }}
        >
          {data.topAgents.length === 0 ? (
            <p className="py-10 text-center text-sm text-muted-foreground">
              No spend in this range.
            </p>
          ) : (
            <ResponsiveContainer width="100%" height={Math.max(120, data.topAgents.length * 44)}>
              <BarChart
                layout="vertical"
                data={data.topAgents.map((t) => ({
                  name: t.agent.name,
                  spent: Number(t.spent),
                  jobs: t.jobs,
                }))}
                margin={{ top: 0, right: 48, bottom: 0, left: 0 }}
              >
                <XAxis type="number" hide />
                <YAxis
                  type="category"
                  dataKey="name"
                  width={120}
                  tickLine={false}
                  axisLine={false}
                  tick={TICK}
                />
                <Tooltip
                  cursor={{ fill: "var(--muted)" }}
                  contentStyle={TOOLTIP}
                  formatter={(v) => [`${v} USDC`, "Spent"]}
                />
                <Bar
                  dataKey="spent"
                  fill="var(--series-1)"
                  radius={[0, 4, 4, 0]}
                  maxBarSize={18}
                  label={{ position: "right", fill: "var(--muted-foreground)", fontSize: 12 }}
                />
              </BarChart>
            </ResponsiveContainer>
          )}
        </ChartCard>

        <ChartCard
          title="Spend by category"
          legend={categories.map((c) => ({ label: c.name, color: c.color }))}
          table={{
            head: ["Category", "Spent"],
            rows: data.byCategory.map((c) => [c.category, `${c.spent} USDC`]),
          }}
        >
          {categories.length === 0 ? (
            <p className="py-10 text-center text-sm text-muted-foreground">
              No spend in this range.
            </p>
          ) : (
            <ResponsiveContainer width="100%" height={240}>
              <PieChart>
                <Tooltip contentStyle={TOOLTIP} formatter={(v, n) => [`${v} USDC`, String(n)]} />
                <Pie
                  data={categories}
                  dataKey="value"
                  nameKey="name"
                  innerRadius="58%"
                  outerRadius="85%"
                  paddingAngle={1}
                  stroke="var(--card)"
                  strokeWidth={2}
                >
                  {categories.map((c) => (
                    <Cell key={c.name} fill={c.color} />
                  ))}
                </Pie>
              </PieChart>
            </ResponsiveContainer>
          )}
        </ChartCard>
      </div>

      <section aria-label="Recent jobs" className="space-y-3">
        <h2 className="font-display text-lg font-semibold">Recent jobs</h2>
        {data.recent.length === 0 ? (
          <p className="text-sm text-muted-foreground">No jobs in this range.</p>
        ) : (
          <ul className="divide-y rounded-lg border">
            {data.recent.map((job) => (
              <li
                key={job.id}
                className="flex flex-wrap items-center justify-between gap-3 px-4 py-2.5 text-sm"
              >
                <Link
                  href={`/user-dashboard/jobs/${job.id}`}
                  className="min-w-0 flex-1 truncate font-medium hover:underline"
                >
                  {jobTitle(job)}
                </Link>
                <span className="text-muted-foreground">{job.agent?.name}</span>
                <span className="text-muted-foreground">{formatDate(job.createdAt)}</span>
                <StatusBadge kind="job" status={job.status} />
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}

const TICK = { fill: "var(--muted-foreground)", fontSize: 12 };
const TOOLTIP: React.CSSProperties = {
  background: "var(--popover)",
  color: "var(--popover-foreground)",
  border: "1px solid var(--border)",
  borderRadius: 8,
  fontSize: 12,
};

type Change = { pct: number | null } | null;

/** The change against the previous period, as a percentage (null without a base). */
function change(kpis: Analytics["kpis"], key: keyof KpiValues): Change {
  const now = Number(kpis[key] ?? NaN);
  const before = Number(kpis.previous[key] ?? NaN);
  if (Number.isNaN(now) || Number.isNaN(before)) return null;
  if (before === 0) return { pct: now === 0 ? 0 : null };
  return { pct: Math.round(((now - before) / before) * 100) };
}

function Kpi({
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

function ChartCard({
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
