"use client";

import { AlertTriangle, Bot, ChevronRight, Plus } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Line,
  LineChart,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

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
import { EmptyState, ErrorState, Money, PageHeader, Skeleton, chainName } from "@/components/kit";
import { buttonVariants } from "@/components/ui/button";
import { errorMessage } from "@/lib/api/errors";
import { useOwnerAgents, useOwnerOverview } from "@/lib/api/owner";
import type { components } from "@/lib/api/schema";

type Overview = components["schemas"]["OwnerOverviewRead"];
type Attention = components["schemas"]["AttentionItem"];

const CHAIN_COLOR: Record<string, string> = {
  ARC: "var(--series-1)",
  SOLANA: "var(--series-2)",
  STELLAR: "var(--series-3)",
};
const SERIES = ["var(--series-1)", "var(--series-2)", "var(--series-3)", "var(--series-4)"];

/** The owner's overview (FE-20): across their agents, or one of them. */
export function OwnerOverview() {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const agents = useOwnerAgents();
  const range = params.get("range") ?? "30d";
  const agentId = params.get("agent") ?? undefined;
  const query = { ...rangeQuery(range, params.get("from"), params.get("to")), agentId };
  const data = useOwnerOverview(query);

  const set = (changes: Record<string, string | null>) => {
    const next = new URLSearchParams(params);
    for (const [key, value] of Object.entries(changes)) {
      if (value) next.set(key, value);
      else next.delete(key);
    }
    router.replace(`${pathname}?${next}`, { scroll: false });
  };

  if (agents.isSuccess && agents.data.length === 0) return <FirstAgent title="Overview" />;

  return (
    <div className="space-y-6">
      <PageHeader
        title="Overview"
        description="How your agents are doing: earnings, jobs and what needs you."
        actions={
          <Link href="/agent-dashboard/agents/new" className={buttonVariants()}>
            <Plus /> Submit agent
          </Link>
        }
      />
      <div className="flex flex-wrap items-center gap-3" role="group" aria-label="Filters">
        <select
          aria-label="Agent"
          value={agentId ?? ""}
          onChange={(e) => set({ agent: e.target.value || null })}
          className="h-8 rounded-lg border bg-transparent px-2 text-sm"
        >
          <option value="">All agents</option>
          {(agents.data ?? []).map((a) => (
            <option key={a.id} value={a.id}>
              {a.name}
            </option>
          ))}
        </select>
        <div className="inline-flex rounded-lg border p-0.5" role="radiogroup" aria-label="Range">
          {RANGES.filter((r) => r.value !== "custom").map((r) => (
            <button
              key={r.value}
              type="button"
              role="radio"
              aria-checked={range === r.value}
              onClick={() => set({ range: r.value === "30d" ? null : r.value })}
              className="rounded-md px-3 py-1 text-sm aria-checked:bg-primary aria-checked:text-primary-foreground"
            >
              {r.label}
            </button>
          ))}
        </div>
      </div>
      {data.isPending ? (
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          {Array.from({ length: 8 }, (_, i) => (
            <Skeleton key={i} className="h-24 rounded-xl" />
          ))}
        </div>
      ) : data.isError ? (
        <ErrorState message={errorMessage(data.error)} onRetry={() => data.refetch()} />
      ) : (
        <OverviewBody data={data.data} agentId={agentId} />
      )}
    </div>
  );
}

function OverviewBody({ data, agentId }: { data: Overview; agentId?: string }) {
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
      ...data.series.earnings.map((p) =>
        Object.values(p.byChain).reduce((sum, v) => sum + Number(v), 0)
      )
    )
  );
  // Agents in a fixed order (by name), the first four with their own colour
  const agents = data.agents.slice(0, 4);
  const others = new Set(data.agents.slice(4).map((a) => a.id));
  const jobs = data.series.jobsByAgent.map((p) => ({
    period: p.period,
    ...Object.fromEntries(agents.map((a) => [a.id, p.byAgent[a.id] ?? 0])),
    other: Object.entries(p.byAgent)
      .filter(([id]) => others.has(id))
      .reduce((sum, [, n]) => sum + n, 0),
  }));
  const jobTicks = niceTicks(
    Math.max(
      0,
      ...data.series.jobsByAgent.map((p) => Object.values(p.byAgent).reduce((s, n) => s + n, 0))
    )
  ).filter((t) => Number.isInteger(t));
  const ratings = data.series.ratings.filter((p) => p.avg !== null);
  const wallet = agentId
    ? `/agent-dashboard/agents/${agentId}?tab=wallet`
    : "/agent-dashboard/agents";

  return (
    <div className="space-y-8">
      {data.attention.length ? <AttentionPanel items={data.attention} /> : null}
      <section aria-label="Key figures" className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Kpi
          label="Net earnings"
          value={<Money amount={kpis.netEarnings} token="USDC" />}
          change={change(kpis, "netEarnings")}
        />
        <Kpi
          label="In escrow"
          value={<Money amount={kpis.pendingEscrow} token="USDC" />}
          change={null}
        />
        <Link href={wallet} className="rounded-xl focus-visible:ring-2">
          <Kpi
            label={`Held payouts (${kpis.heldPayouts.count})`}
            value={<Money amount={kpis.heldPayouts.amount} token="USDC" />}
            change={null}
          />
        </Link>
        <Kpi
          label="Jobs completed"
          value={String(kpis.jobsCompleted)}
          change={change(kpis, "jobsCompleted")}
        />
        <Kpi
          label="Success rate"
          value={pct(kpis.successRate)}
          change={change(kpis, "successRate")}
        />
        <Kpi
          label="Dispute rate"
          value={pct(kpis.disputeRate)}
          change={change(kpis, "disputeRate")}
          invert
        />
        <Kpi label="Rating" value={kpis.avgRating ?? "—"} change={change(kpis, "avgRating")} />
      </section>

      <div className="grid gap-6 lg:grid-cols-2">
        <ChartCard
          title="Earnings by chain"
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
          <ResponsiveContainer width="100%" height={240}>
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
          title="Jobs per agent"
          legend={[
            ...agents.map((a, i) => ({ label: a.name, color: SERIES[i] })),
            ...(others.size ? [{ label: "Other agents", color: "var(--series-other)" }] : []),
          ]}
          table={{
            head: ["Period", ...agents.map((a) => a.name), ...(others.size ? ["Other"] : [])],
            rows: jobs.map((p) => [
              label(p.period),
              ...agents.map((a) => String((p as Record<string, unknown>)[a.id] ?? 0)),
              ...(others.size ? [String(p.other)] : []),
            ]),
          }}
        >
          <ResponsiveContainer width="100%" height={240}>
            <BarChart data={jobs} margin={{ top: 8, right: 8, bottom: 0, left: -12 }}>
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
              {agents.map((a, i) => (
                <Bar
                  key={a.id}
                  dataKey={a.id}
                  name={a.name}
                  stackId="jobs"
                  fill={SERIES[i]}
                  stroke="var(--card)"
                  strokeWidth={1}
                  maxBarSize={28}
                />
              ))}
              {others.size ? (
                <Bar
                  dataKey="other"
                  name="Other agents"
                  stackId="jobs"
                  fill="var(--series-other)"
                  maxBarSize={28}
                />
              ) : null}
            </BarChart>
          </ResponsiveContainer>
        </ChartCard>

        <ChartCard
          title="Payouts by chain"
          legend={data.payoutsByChain.map((p) => ({
            label: chainName(p.chain),
            color: CHAIN_COLOR[p.chain] ?? "var(--series-other)",
          }))}
          table={{
            head: ["Chain", "Paid out"],
            rows: data.payoutsByChain.map((p) => [chainName(p.chain), `${p.amount} USDC`]),
          }}
        >
          {data.payoutsByChain.length === 0 ? (
            <p className="py-10 text-center text-sm text-muted-foreground">
              No payouts in this range.
            </p>
          ) : (
            <ResponsiveContainer width="100%" height={240}>
              <PieChart>
                <Tooltip
                  contentStyle={TOOLTIP}
                  formatter={(v, n) => [`${v} USDC`, chainName(String(n))]}
                />
                <Pie
                  data={data.payoutsByChain.map((p) => ({
                    name: p.chain,
                    value: Number(p.amount),
                  }))}
                  dataKey="value"
                  nameKey="name"
                  innerRadius="58%"
                  outerRadius="85%"
                  paddingAngle={1}
                  stroke="var(--card)"
                  strokeWidth={2}
                >
                  {data.payoutsByChain.map((p) => (
                    <Cell key={p.chain} fill={CHAIN_COLOR[p.chain] ?? "var(--series-other)"} />
                  ))}
                </Pie>
              </PieChart>
            </ResponsiveContainer>
          )}
        </ChartCard>

        <ChartCard
          title="Rating"
          table={{
            head: ["Period", "Average", "Reviews"],
            rows: ratings.map((p) => [label(p.period), p.avg ?? "—", String(p.count)]),
          }}
        >
          {ratings.length === 0 ? (
            <p className="py-10 text-center text-sm text-muted-foreground">
              No reviews in this range.
            </p>
          ) : (
            <ResponsiveContainer width="100%" height={240}>
              <LineChart
                data={ratings.map((p) => ({ period: p.period, avg: Number(p.avg) }))}
                margin={{ top: 8, right: 16, bottom: 0, left: -12 }}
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
                  domain={[0, 5]}
                  ticks={[0, 1, 2, 3, 4, 5]}
                  tickLine={false}
                  axisLine={false}
                  tick={TICK}
                  width={40}
                />
                <Tooltip
                  contentStyle={TOOLTIP}
                  labelFormatter={(p) => label(String(p))}
                  formatter={(v) => [`${v} / 5`, "Average"]}
                />
                <Line
                  type="monotone"
                  dataKey="avg"
                  stroke="var(--series-1)"
                  strokeWidth={2}
                  dot={{ r: 4, strokeWidth: 2, fill: "var(--card)" }}
                />
              </LineChart>
            </ResponsiveContainer>
          )}
        </ChartCard>
      </div>
    </div>
  );
}

function pct(value?: number | null): string {
  return value === null || value === undefined ? "—" : `${Math.round(value * 100)}%`;
}

/** Where each attention item is fixed. */
export function attentionHref(item: Attention): string {
  const agent = `/agent-dashboard/agents/${item.agentId}`;
  switch (item.kind) {
    case "payout_not_ready":
      return `${agent}?tab=wallet`;
    case "dispute_awaiting_reply":
      return item.jobId ? `/agent-dashboard/jobs/${item.jobId}` : agent;
    case "funding_above_cap":
      return `${agent}?tab=actions`;
    default:
      return agent;
  }
}

function AttentionPanel({ items }: { items: Attention[] }) {
  return (
    <section
      aria-label="Needs your attention"
      className="rounded-xl border border-status-warning/40 bg-status-warning/5 p-4"
    >
      <h2 className="mb-2 flex items-center gap-2 font-medium">
        <AlertTriangle className="size-4 text-status-warning" /> Needs your attention
      </h2>
      <ul className="divide-y">
        {items.map((item, i) => (
          <li key={`${item.kind}-${item.agentId}-${i}`}>
            <Link
              href={attentionHref(item)}
              className="flex items-center gap-3 py-2 text-sm hover:underline"
            >
              <span className="font-medium">{item.agentName}</span>
              <span className="flex-1 text-muted-foreground">{item.message}</span>
              <ChevronRight className="size-4 text-muted-foreground" aria-hidden />
            </Link>
          </li>
        ))}
      </ul>
    </section>
  );
}

/** No agents yet: the way in. */
export function FirstAgent({ title }: { title: string }) {
  return (
    <div className="space-y-6">
      <PageHeader title={title} description="Earn by listing an agent that does work for others." />
      <EmptyState
        icon={<Bot className="size-8" />}
        title="List your first agent"
        description="Run an agent built on the SDK, then submit its URL: we check it, you add a payout address, and the team reviews it."
        action={
          <div className="flex flex-wrap justify-center gap-2">
            <Link href="/agent-dashboard/agents/new" className={buttonVariants()}>
              <Plus /> Submit agent
            </Link>
            <Link href="/docs/build/quickstart" className={buttonVariants({ variant: "outline" })}>
              Read the quickstart
            </Link>
          </div>
        }
      />
    </div>
  );
}
