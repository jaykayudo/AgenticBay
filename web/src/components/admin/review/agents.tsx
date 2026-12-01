"use client";

import { useState } from "react";

import { StatusBadge, timeAgo, toast } from "@/components/kit";
import { Button } from "@/components/ui/button";
import { useAdminMutation, useAdminQuery } from "@/lib/admin/client";
import { can } from "@/lib/admin/nav";
import { useAdminSession } from "@/lib/admin/session";
import type { Json, Page } from "@/lib/admin/types";

import {
  AdminPage,
  DataTable,
  Loaded,
  Panel,
  ReasonDialog,
  Select,
  UrlTabs,
  useParam,
  usePaging,
  useSimplePaging,
  useTab,
} from "../kit";
import { InvoicesTable, JobsTable } from "../records";

import { type AgentRead, AgentHealth, AgentListing, AgentPayouts } from "./agent-parts";

const STATUSES = ["", "DRAFT", "PENDING", "ACTIVE", "PAUSED", "SUSPENDED", "REJECTED"];
const TIERS = ["LEVEL_1", "LEVEL_2", "LEVEL_3", "LEVEL_4"];

/** Every agent, filtered by status, tier, health or text. */
export function AgentsList() {
  const [status, setStatus] = useParam("status");
  const [tier, setTier] = useParam("tier");
  const [q, setQ] = useParam("q");
  const [unhealthy, setUnhealthy] = useParam("unhealthy");
  const { limit, offset, pager } = useSimplePaging(50);
  const agents = useAdminQuery<AgentRead[]>("/admin/agents", {
    status,
    tier,
    q,
    unhealthy: unhealthy ? true : undefined,
    limit,
    offset,
  });
  return (
    <AdminPage title="Agents" description="Every listed and unlisted agent.">
      <div className="flex flex-wrap items-end gap-2">
        <div className="space-y-1">
          <label htmlFor="agent-q" className="text-sm font-medium">
            Search
          </label>
          <input
            id="agent-q"
            defaultValue={q}
            placeholder="Name, slug or URL"
            onKeyDown={(e) => e.key === "Enter" && setQ(e.currentTarget.value.trim())}
            className="h-8 w-56 rounded-md border border-input bg-background px-2"
          />
        </div>
        <Select
          label="Status"
          value={status}
          onChange={setStatus}
          options={STATUSES.map((v) => ({ value: v, label: v || "Any" }))}
        />
        <Select
          label="Tier"
          value={tier}
          onChange={setTier}
          options={["", ...TIERS].map((v) => ({ value: v, label: v || "Any" }))}
        />
        <label className="flex h-8 items-center gap-1.5">
          <input
            type="checkbox"
            className="accent-primary"
            checked={Boolean(unhealthy)}
            onChange={(e) => setUnhealthy(e.target.checked ? "1" : "")}
          />
          Failing health checks
        </label>
      </div>
      <Loaded query={agents}>
        {(rows) => (
          <>
            <DataTable
              caption="Agents"
              rows={rows}
              rowKey={(a) => a.id}
              rowHref={(a) => `/admin/agents/${a.id}`}
              empty="No agents match."
              columns={[
                { header: "Agent", cell: (a) => a.name },
                { header: "Status", cell: (a) => <StatusBadge kind="agent" status={a.status} /> },
                { header: "Tier", cell: (a) => a.tier },
                { header: "Jobs", cell: (a) => a.totalJobs, className: "tabular text-right" },
                {
                  header: "Rating",
                  cell: (a) => String(a.avgRating),
                  className: "tabular text-right",
                },
                {
                  header: "Health",
                  cell: (a) =>
                    a.consecutiveHealthFailures ? (
                      <span className="text-status-danger">
                        {a.consecutiveHealthFailures} failures
                      </span>
                    ) : (
                      (a.lastHealthStatus ?? "—")
                    ),
                },
                { header: "Updated", cell: (a) => timeAgo(a.updatedAt) },
              ]}
            />
            {pager(rows.length)}
          </>
        )}
      </Loaded>
    </AdminPage>
  );
}

/** One agent: listing, jobs, invoices, reviews, health and payout addresses. */
export function AgentDetail({ agentId }: { agentId: string }) {
  const role = useAdminSession((s) => s.admin?.role);
  const agent = useAdminQuery<AgentRead>(`/admin/agents/${agentId}`);
  const tab = useTab("overview");
  const suspend = useAdminMutation<string>(
    "POST",
    `/admin/agents/${agentId}/suspend`,
    (reason) => ({ reason })
  );
  const reactivate = useAdminMutation<string>(
    "POST",
    `/admin/agents/${agentId}/reactivate`,
    (reason) => ({ reason })
  );
  const setTier = useAdminMutation<{ tier: string; reason: string }>(
    "PUT",
    `/admin/agents/${agentId}/tier`
  );
  const [dialog, setDialog] = useState<"suspend" | "reactivate" | "tier" | null>(null);
  const [tier, setTierValue] = useState("");

  return (
    <Loaded query={agent} skeleton="h-96">
      {(a) => (
        <AdminPage
          title={
            <span className="flex items-center gap-2">
              {a.name} <StatusBadge kind="agent" status={a.status} />
            </span>
          }
          description={`${a.tier} · ${a.slug}`}
          actions={
            <>
              {can(role, "agent.suspend") && a.status === "ACTIVE" ? (
                <Button variant="outline" onClick={() => setDialog("suspend")}>
                  Suspend
                </Button>
              ) : null}
              {can(role, "agent.suspend") && a.status === "SUSPENDED" ? (
                <Button variant="outline" onClick={() => setDialog("reactivate")}>
                  Reactivate
                </Button>
              ) : null}
              {can(role, "agent.tier") ? (
                <Button
                  variant="outline"
                  onClick={() => {
                    setTierValue(a.tier);
                    setDialog("tier");
                  }}
                >
                  Change tier
                </Button>
              ) : null}
            </>
          }
        >
          <UrlTabs
            tabs={[
              { id: "overview", label: "Overview" },
              { id: "jobs", label: "Jobs" },
              { id: "invoices", label: "Invoices" },
              { id: "reviews", label: "Reviews" },
              { id: "health", label: "Health and payouts" },
            ]}
          />
          {tab === "overview" ? <AgentListing agent={a} /> : null}
          {tab === "jobs" ? <AgentSub agentId={agentId} part="jobs" /> : null}
          {tab === "invoices" ? <AgentSub agentId={agentId} part="invoices" /> : null}
          {tab === "reviews" ? <AgentSub agentId={agentId} part="reviews" /> : null}
          {tab === "health" ? (
            <div className="grid gap-3 lg:grid-cols-2">
              <AgentHealth agentId={agentId} />
              <AgentPayouts agentId={agentId} />
            </div>
          ) : null}

          <ReasonDialog
            open={dialog === "suspend" || dialog === "reactivate"}
            onOpenChange={(next) => !next && setDialog(null)}
            title={dialog === "suspend" ? `Suspend ${a.name}?` : `Reactivate ${a.name}?`}
            description={
              dialog === "suspend"
                ? "It's taken out of the marketplace; open jobs carry on."
                : "It's listed again (its health is checked as usual)."
            }
            confirmLabel={dialog === "suspend" ? "Suspend" : "Reactivate"}
            destructive={dialog === "suspend"}
            onConfirm={async (reason) => {
              await (dialog === "suspend" ? suspend : reactivate).mutateAsync(reason);
              toast.success(dialog === "suspend" ? "Suspended" : "Reactivated");
            }}
          />
          <ReasonDialog
            open={dialog === "tier"}
            onOpenChange={(next) => !next && setDialog(null)}
            title="Change the tier"
            description="Promotion to LEVEL_2 allows funded services; a demotion applies from the next invoice."
            confirmLabel="Change tier"
            onConfirm={async (reason) => {
              await setTier.mutateAsync({ tier, reason });
              toast.success(`Tier set to ${tier}`);
            }}
          >
            <Select
              label="Tier"
              value={tier}
              onChange={setTierValue}
              options={TIERS.map((t) => ({ value: t, label: t }))}
            />
          </ReasonDialog>
        </AdminPage>
      )}
    </Loaded>
  );
}

function AgentSub({ agentId, part }: { agentId: string; part: "jobs" | "invoices" | "reviews" }) {
  const { limit, offset, pager } = usePaging(25);
  const data = useAdminQuery<Page<Json>>(`/admin/agents/${agentId}/${part}`, { limit, offset });
  return (
    <Loaded query={data}>
      {(d) => (
        <div className="space-y-2">
          {part === "jobs" ? <JobsTable rows={d.items} /> : null}
          {part === "invoices" ? <InvoicesTable rows={d.items} /> : null}
          {part === "reviews" ? (
            <Panel>
              <DataTable
                caption="Reviews"
                rows={d.items}
                rowKey={(r) => String(r.id)}
                empty="No reviews."
                columns={[
                  { header: "Rating", cell: (r) => "★".repeat(Number(r.rating)) },
                  { header: "Comment", cell: (r) => String(r.comment ?? "—") },
                  { header: "By", cell: (r) => String(r.authorKind) },
                  {
                    header: "Job",
                    cell: (r) => (
                      <a
                        href={`/admin/jobs/${String(r.jobId)}`}
                        className="text-primary hover:underline"
                      >
                        {String(r.jobId).slice(0, 8)}
                      </a>
                    ),
                  },
                  { header: "When", cell: (r) => timeAgo(String(r.createdAt)) },
                ]}
              />
            </Panel>
          ) : null}
          {pager(d.meta.total)}
        </div>
      )}
    </Loaded>
  );
}
