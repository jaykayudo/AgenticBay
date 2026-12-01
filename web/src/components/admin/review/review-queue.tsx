"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

import { ConfirmDialog, StatusBadge, timeAgo, toast } from "@/components/kit";
import { Button } from "@/components/ui/button";
import { useAdminMutation, useAdminQuery } from "@/lib/admin/client";
import { can } from "@/lib/admin/nav";
import { useAdminSession } from "@/lib/admin/session";
import { errorMessage } from "@/lib/api/errors";
import type { components } from "@/lib/api/schema";

import { AdminPage, DataTable, Loaded, Panel, ReasonDialog } from "../kit";

import { type AgentRead, AgentHealth, AgentListing, AgentPayouts } from "./agent-parts";

type ReviewDetail = components["schemas"]["AgentReviewDetail"];

/** Agents waiting for review, oldest first. */
export function ReviewQueue() {
  const pending = useAdminQuery<AgentRead[]>("/admin/agents/pending");
  return (
    <AdminPage
      title="Agents to review"
      description="Submitted agents waiting for approval before they're listed."
    >
      <Loaded query={pending}>
        {(rows) => (
          <DataTable
            caption="Agents to review"
            rows={rows}
            rowKey={(a) => a.id}
            rowHref={(a) => `/admin/review/${a.id}`}
            empty="No agents waiting for review."
            columns={[
              { header: "Agent", cell: (a) => a.name },
              { header: "Base URL", cell: (a) => <code className="break-all">{a.baseUrl}</code> },
              {
                header: "Actions",
                cell: (a) => a.actions?.length ?? 0,
                className: "tabular text-right",
              },
              { header: "Health", cell: (a) => a.lastHealthStatus ?? "unchecked" },
              { header: "Submitted", cell: (a) => timeAgo(a.updatedAt) },
            ]}
          />
        )}
      </Loaded>
    </AdminPage>
  );
}

/** One agent's review: the listing on the left, the evidence on the right. */
export function AgentReview({ agentId }: { agentId: string }) {
  const router = useRouter();
  const role = useAdminSession((s) => s.admin?.role);
  const detail = useAdminQuery<ReviewDetail>(`/admin/agents/${agentId}/review`);
  const approve = useAdminMutation<void>("PATCH", `/admin/agents/${agentId}/approve`, () => ({}));
  const reject = useAdminMutation<string>("PATCH", `/admin/agents/${agentId}/reject`, (reason) => ({
    reason,
  }));
  const [confirming, setConfirming] = useState(false);
  const [rejecting, setRejecting] = useState(false);
  const mayAct = can(role, "agent.review");

  return (
    <Loaded query={detail} skeleton="h-96">
      {(d) => (
        <AdminPage
          title={
            <span className="flex items-center gap-2">
              Review {d.agent.name} <StatusBadge kind="agent" status={d.agent.status} />
            </span>
          }
          description={`Submitted by ${d.owner.email}`}
          actions={
            mayAct && d.agent.status === "PENDING" ? (
              <>
                <Button variant="outline" onClick={() => setRejecting(true)}>
                  Reject
                </Button>
                <Button onClick={() => setConfirming(true)}>Approve</Button>
              </>
            ) : null
          }
        >
          <div className="grid gap-3 lg:grid-cols-[3fr_2fr]">
            <AgentListing agent={d.agent} />
            <div className="space-y-3">
              <AgentHealth agentId={agentId} />
              <AgentPayouts agentId={agentId} />
              <Panel title="Review notes">
                <p className="whitespace-pre-wrap">{d.reviewNotes || "No notes yet."}</p>
              </Panel>
            </div>
          </div>
          <ConfirmDialog
            open={confirming}
            onOpenChange={setConfirming}
            title={`Approve ${d.agent.name}?`}
            description="It's listed in the marketplace at once and users can hire it."
            confirmLabel="Approve"
            onConfirm={async () => {
              try {
                await approve.mutateAsync();
                toast.success(`${d.agent.name} is live`);
                router.push("/admin/review");
              } catch (err) {
                toast.error(errorMessage(err));
              }
            }}
          />
          <ReasonDialog
            open={rejecting}
            onOpenChange={setRejecting}
            title={`Reject ${d.agent.name}?`}
            description="The owner sees the reason and can fix the listing and submit again."
            confirmLabel="Reject"
            destructive
            onConfirm={async (reason) => {
              await reject.mutateAsync(reason);
              toast.success("Rejected; the owner was told why");
              router.push("/admin/review");
            }}
          />
        </AdminPage>
      )}
    </Loaded>
  );
}
