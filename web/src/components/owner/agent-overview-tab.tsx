"use client";

import { Star } from "lucide-react";
import { useState } from "react";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import {
  ChartCard,
  Kpi,
  RANGES,
  TICK,
  TOOLTIP,
  change,
  niceTicks,
  rangeQuery,
} from "@/components/dashboard/charts";
import { formatDate, formatSeconds } from "@/components/dashboard/format";
import { ErrorState, Money, Skeleton, chainName } from "@/components/kit";
import { errorMessage } from "@/lib/api/errors";
import { type AgentRead, useAgentAnalytics } from "@/lib/api/owner";

const CHAIN_COLOR: Record<string, string> = {
  ARC: "var(--series-1)",
  SOLANA: "var(--series-2)",
  STELLAR: "var(--series-3)",
};
const GROUPS = [
  { key: "active", label: "Active", color: "var(--series-1)" },
  { key: "completed", label: "Completed", color: "var(--series-2)" },
  { key: "cancelled", label: "Cancelled", color: "var(--series-3)" },
  { key: "disputed", label: "Disputed", color: "var(--series-4)" },
] as const;

/** The agent's analytics (FE-21): KPIs, earnings, jobs, per-action use, ratings. */
export function AgentOverviewTab({ agent }: { agent: AgentRead }) {
  const [range, setRange] = useState("30d");
  const query = rangeQuery(range, null, null);
  const data = useAgentAnalytics(agent.id, query);

  return (
    <div className="space-y-6">
      <div className="inline-flex rounded-lg border p-0.5" role="radiogroup" aria-label="Range">
        {RANGES.filter((r) => r.value !== "custom").map((r) => (
          <button
            key={r.value}
            type="button"
            role="radio"
            aria-checked={range === r.value}
            onClick={() => setRange(r.value)}
            className="rounded-md px-3 py-1 text-sm aria-checked:bg-primary aria-checked:text-primary-foreground"
          >
            {r.label}
          </button>
        ))}
      </div>
      {data.isPending ? (
        <Skeleton className="h-64 rounded-xl" />
      ) : data.isError ? (
        <ErrorState message={errorMessage(data.error)} onRetry={() => data.refetch()} />
      ) : (
        <Body data={data.data} />
      )}
    </div>
  );
}

function Body({ data }: { data: NonNullable<ReturnType<typeof useAgentAnalytics>["data"]> }) {
  const { kpis } = data;
  const label = (period: string) =>
    new Date(`${period}T00:00:00`).toLocaleDateString(undefined, {
      day: data.range.granularity === "month" ? undefined : "numeric",
      month: "short",
    });
  const chains = Array.from(new Set(data.series.earnings.flatMap((p) => Object.keys(p.byChain))));
  const earnings = data.series.earnings.map((p) => ({
    period: p.period,
    ...Object.fromEntries(chains.map((c) => [c, Number(p.byChain[c] ?? 0)])),
  }));
  const earnTicks = niceTicks(
    Math.max(
      0,
      ...earnings.map((p) =>
        chains.reduce((s, c) => s + Number((p as Record<string, unknown>)[c] ?? 0), 0)
      )
    )
  );
  const jobTicks = niceTicks(
    Math.max(
      0,
      ...data.series.jobsByStatus.map((p) => p.active + p.completed + p.cancelled + p.disputed)
    )
  ).filter((t) => Number.isInteger(t));
  const pct = (v?: number | null) =>
    v === null || v === undefined ? "—" : `${Math.round(v * 100)}%`;

  return (
    <div className="space-y-8">
      <section aria-label="Key figures" className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Kpi
          label="Earned"
          value={<Money amount={kpis.earned} token="USDC" />}
          change={change(kpis, "earned")}
        />
        <Kpi label="Jobs" value={String(kpis.jobs)} change={change(kpis, "jobs")} />
        <Kpi
          label="Success rate"
          value={pct(kpis.successRate)}
          change={change(kpis, "successRate")}
        />
        <Kpi label="Rating" value={kpis.avgRating ?? "—"} change={change(kpis, "avgRating")} />
        <Kpi label="Completed" value={String(kpis.completed)} change={change(kpis, "completed")} />
        <Kpi label="Failed" value={String(kpis.failed)} change={change(kpis, "failed")} invert />
        <Kpi
          label="Disputed"
          value={String(kpis.disputed)}
          change={change(kpis, "disputed")}
          invert
        />
        <Kpi
          label="Average duration"
          value={formatSeconds(kpis.avgDurationSec)}
          change={change(kpis, "avgDurationSec")}
          invert
        />
      </section>
      <div className="grid gap-6 lg:grid-cols-2">
        <ChartCard
          title="Earnings"
          legend={chains.map((c) => ({
            label: chainName(c),
            color: CHAIN_COLOR[c] ?? "var(--series-other)",
          }))}
          table={{
            head: ["Period", ...chains.map(chainName)],
            rows: data.series.earnings.map((p) => [
              label(p.period),
              ...chains.map((c) => `${p.byChain[c] ?? "0"} USDC`),
            ]),
          }}
        >
          <ResponsiveContainer width="100%" height={220}>
            <BarChart data={earnings} margin={{ top: 8, right: 8, bottom: 0, left: -12 }}>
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
                ticks={earnTicks}
                domain={[0, earnTicks.at(-1) ?? 1]}
              />
              <Tooltip
                cursor={{ fill: "var(--muted)" }}
                contentStyle={TOOLTIP}
                labelFormatter={(p) => label(String(p))}
                formatter={(v, n) => [`${v} USDC`, chainName(String(n))]}
              />
              {chains.map((c, i) => (
                <Bar
                  key={c}
                  dataKey={c}
                  stackId="earn"
                  fill={CHAIN_COLOR[c] ?? "var(--series-other)"}
                  stroke="var(--card)"
                  strokeWidth={1}
                  radius={i === chains.length - 1 ? [4, 4, 0, 0] : 0}
                  maxBarSize={28}
                />
              ))}
            </BarChart>
          </ResponsiveContainer>
        </ChartCard>
        <ChartCard
          title="Jobs by status"
          legend={GROUPS.map((g) => ({ label: g.label, color: g.color }))}
          table={{
            head: ["Period", ...GROUPS.map((g) => g.label)],
            rows: data.series.jobsByStatus.map((p) => [
              label(p.period),
              ...GROUPS.map((g) => String(p[g.key])),
            ]),
          }}
        >
          <ResponsiveContainer width="100%" height={220}>
            <BarChart
              data={data.series.jobsByStatus}
              margin={{ top: 8, right: 8, bottom: 0, left: -12 }}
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
              {GROUPS.map((g) => (
                <Bar
                  key={g.key}
                  dataKey={g.key}
                  name={g.label}
                  stackId="jobs"
                  fill={g.color}
                  stroke="var(--card)"
                  strokeWidth={1}
                  maxBarSize={28}
                />
              ))}
            </BarChart>
          </ResponsiveContainer>
        </ChartCard>
        <ChartCard
          title="Use by action"
          table={{
            head: ["Action", "Jobs", "Earned"],
            rows: data.byAction.map((a) => [a.action, String(a.jobs), `${a.earned} USDC`]),
          }}
        >
          {data.byAction.length === 0 ? (
            <p className="py-10 text-center text-sm text-muted-foreground">
              No jobs in this range.
            </p>
          ) : (
            <ResponsiveContainer width="100%" height={Math.max(120, data.byAction.length * 40)}>
              <BarChart
                layout="vertical"
                data={data.byAction}
                margin={{ top: 0, right: 40, bottom: 0, left: 0 }}
              >
                <XAxis type="number" hide allowDecimals={false} />
                <YAxis
                  type="category"
                  dataKey="action"
                  width={120}
                  tickLine={false}
                  axisLine={false}
                  tick={TICK}
                />
                <Tooltip cursor={{ fill: "var(--muted)" }} contentStyle={TOOLTIP} />
                <Bar
                  dataKey="jobs"
                  name="Jobs"
                  fill="var(--series-1)"
                  radius={[0, 4, 4, 0]}
                  maxBarSize={16}
                  label={{ position: "right", fill: "var(--muted-foreground)", fontSize: 12 }}
                />
              </BarChart>
            </ResponsiveContainer>
          )}
        </ChartCard>
        <ChartCard
          title="Ratings"
          table={{
            head: ["Stars", "Reviews"],
            rows: data.ratings.map((r) => [String(r.rating), String(r.count)]),
          }}
        >
          <ResponsiveContainer width="100%" height={180}>
            <BarChart data={data.ratings} margin={{ top: 8, right: 8, bottom: 0, left: -12 }}>
              <XAxis
                dataKey="rating"
                tickFormatter={(v) => `${v}★`}
                tickLine={false}
                axisLine={false}
                tick={TICK}
              />
              <YAxis
                allowDecimals={false}
                tickLine={false}
                axisLine={false}
                tick={TICK}
                width={40}
              />
              <Tooltip
                cursor={{ fill: "var(--muted)" }}
                contentStyle={TOOLTIP}
                formatter={(v) => [String(v), "Reviews"]}
                labelFormatter={(v) => `${v} stars`}
              />
              <Bar dataKey="count" fill="var(--series-1)" radius={[4, 4, 0, 0]} maxBarSize={36} />
            </BarChart>
          </ResponsiveContainer>
        </ChartCard>
      </div>
      <section aria-label="Recent reviews" className="space-y-3">
        <h2 className="font-display text-lg font-semibold">Recent reviews</h2>
        {data.recentReviews.length === 0 ? (
          <p className="text-sm text-muted-foreground">No reviews in this range.</p>
        ) : (
          <ul className="divide-y rounded-lg border">
            {data.recentReviews.map((r, i) => (
              <li key={i} className="space-y-1 px-4 py-3 text-sm">
                <p className="flex items-center gap-2">
                  <span
                    className="inline-flex items-center gap-0.5"
                    aria-label={`${r.rating} stars`}
                  >
                    {Array.from({ length: 5 }, (_, n) => (
                      <Star
                        key={n}
                        className={
                          n < r.rating
                            ? "size-3.5 fill-amber-400 text-amber-400"
                            : "size-3.5 text-muted-foreground"
                        }
                      />
                    ))}
                  </span>
                  <span className="font-medium">{r.reviewerName ?? "A client"}</span>
                  <span className="text-muted-foreground">{formatDate(r.createdAt)}</span>
                </p>
                {r.comment ? <p>{r.comment}</p> : null}
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
