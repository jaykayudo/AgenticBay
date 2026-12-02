"use client";

import { StatusBadge, timeAgo } from "@/components/kit";
import { useAdminQuery } from "@/lib/admin/client";
import type { components } from "@/lib/api/schema";

import { DataTable, DateTime, JsonView, KV, Loaded, Muted, Panel } from "../kit";

export type AgentRead = components["schemas"]["AgentRead"];

type PayoutAddress = {
  id: string;
  chain: string;
  token: string;
  address: string;
  readinessStatus: string;
  readinessDetail: string | null;
  readinessCheckedAt: string | null;
  replacedAt: string | null;
  checks: { status: string; detail: string | null; checkedAt: string }[];
};

type Health = {
  status: string;
  baseUrl: string;
  lastCheckAt: string | null;
  lastStatus: string | null;
  consecutiveFailures: number;
  cached: Record<string, unknown> | null;
};

function price(pricing: Record<string, unknown> | null | undefined): string {
  if (!pricing) return "—";
  const amount = pricing.amount ?? pricing.min_amount ?? "";
  return `${String(pricing.model ?? "")} ${String(amount)} ${String(pricing.token ?? "")}`.trim();
}

/** The listing as the marketplace would show it, plus what reviewers check. */
export function AgentListing({ agent }: { agent: AgentRead }) {
  const actions = agent.actions ?? [];
  return (
    <div className="space-y-3">
      <Panel title="Listing">
        <KV
          items={[
            ["Name", agent.name],
            ["Status", <StatusBadge key="s" kind="agent" status={agent.status} />],
            ["Tier", agent.tier],
            [
              "Description",
              <span key="d" className="whitespace-pre-wrap">
                {agent.description}
              </span>,
            ],
            [
              "Base URL",
              <code key="u" className="break-all">
                {agent.baseUrl}
              </code>,
            ],
            [
              "Source code",
              agent.sourceCodeUrl ? (
                <a
                  key="c"
                  href={agent.sourceCodeUrl}
                  target="_blank"
                  rel="noreferrer"
                  className="text-primary hover:underline"
                >
                  {agent.sourceCodeUrl}
                </a>
              ) : (
                <Muted key="c">Not given</Muted>
              ),
            ],
            ["Categories", agent.categories.join(", ") || "—"],
            ["Tags", agent.tags.join(", ") || "—"],
            ["Owner", <code key="o">{agent.ownerId}</code>],
            ["Version", agent.agentVersion ?? "—"],
            ["Listed", <DateTime key="t" value={agent.createdAt} />],
          ]}
        />
      </Panel>
      <Panel title={`Actions (${actions.length})`}>
        <DataTable
          caption="Actions"
          rows={actions}
          rowKey={(a) => a.id}
          empty="No actions declared."
          columns={[
            { header: "Action", cell: (a) => <code>{a.name}</code> },
            { header: "Description", cell: (a) => a.description },
            { header: "Price", cell: (a) => price(a.pricing) },
            {
              header: "Chains",
              cell: (a) => (a.acceptedPayment ?? []).map((p) => String(p.chain)).join(", ") || "—",
            },
            { header: "Funded", cell: (a) => (a.funding ? "Yes" : "No") },
            {
              header: "Max duration",
              cell: (a) => (a.maxDurationMinutes ? `${a.maxDurationMinutes} min` : "—"),
            },
          ]}
        />
        {agent.capabilitiesCache ? (
          <details className="mt-2">
            <summary className="cursor-pointer text-muted-foreground">
              Capabilities document
            </summary>
            <JsonView value={agent.capabilitiesCache} className="mt-1" />
          </details>
        ) : null}
      </Panel>
    </div>
  );
}

export function AgentHealth({ agentId }: { agentId: string }) {
  const health = useAdminQuery<Health>(`/admin/agents/${agentId}/health`);
  return (
    <Panel title="Health">
      <Loaded query={health} skeleton="h-20">
        {(h) => (
          <KV
            items={[
              ["Last check", h.lastCheckAt ? timeAgo(h.lastCheckAt) : "never"],
              ["Last result", h.lastStatus ?? "—"],
              [
                "Failures in a row",
                <span key="f" className={h.consecutiveFailures ? "text-status-danger" : undefined}>
                  {h.consecutiveFailures}
                </span>,
              ],
              ["Cached result", h.cached ? <JsonView key="c" value={h.cached} /> : "—"],
            ]}
          />
        )}
      </Loaded>
    </Panel>
  );
}

export function AgentPayouts({ agentId }: { agentId: string }) {
  const payouts = useAdminQuery<PayoutAddress[]>(`/admin/agents/${agentId}/payout-addresses`);
  return (
    <Panel title="Payout addresses">
      <Loaded query={payouts} skeleton="h-20">
        {(rows) => (
          <DataTable
            caption="Payout addresses"
            rows={rows}
            rowKey={(r) => r.id}
            empty="No payout address yet: the agent can't be paid."
            columns={[
              { header: "Chain", cell: (r) => `${r.chain} ${r.token}` },
              { header: "Address", cell: (r) => <code className="break-all">{r.address}</code> },
              {
                header: "Readiness",
                cell: (r) =>
                  r.replacedAt ? (
                    <Muted>Replaced</Muted>
                  ) : (
                    <span title={r.readinessDetail ?? undefined}>
                      <StatusBadge kind="readiness" status={r.readinessStatus} />
                    </span>
                  ),
              },
              {
                header: "Checked",
                cell: (r) => (r.readinessCheckedAt ? timeAgo(r.readinessCheckedAt) : "—"),
              },
            ]}
          />
        )}
      </Loaded>
    </Panel>
  );
}
