"use client";

import { useState } from "react";

import { StatusBadge, timeAgo, toast } from "@/components/kit";
import { Button } from "@/components/ui/button";
import { useAdminMutation, useAdminQuery } from "@/lib/admin/client";
import { can } from "@/lib/admin/nav";
import { useAdminSession } from "@/lib/admin/session";
import type { components } from "@/lib/api/schema";

import { AdminPage, DataTable, KV, Loaded, Panel, ReasonDialog, Select, useParam } from "../kit";

import type { AgentRead } from "./agent-parts";

type TierReview = components["schemas"]["TierReviewRead"];
type Tier = {
  tier: string;
  fundedServices: boolean;
  principalCap: string | null;
  platformFeeBps: number;
};

const TIERS = ["LEVEL_1", "LEVEL_2", "LEVEL_3", "LEVEL_4"];

/** Owners' requests to move up a tier (D-64): the agent's record, the caps, a decision. */
export function TierReviews() {
  const [status, setStatus] = useParam("status");
  const reviews = useAdminQuery<TierReview[]>("/admin/tier-reviews", {
    status: status || "PENDING",
  });
  const tiers = useAdminQuery<Tier[]>("/admin/tiers");
  const [open, setOpen] = useState<string | null>(null);

  return (
    <AdminPage
      title="Tier reviews"
      description="Owners asking for a higher tier: bigger principal caps for funded services."
      actions={
        <Select
          label="Status"
          value={status || "PENDING"}
          onChange={setStatus}
          options={["PENDING", "APPROVED", "REJECTED", "WITHDRAWN"].map((v) => ({
            value: v,
            label: v,
          }))}
        />
      }
    >
      <Loaded query={tiers} skeleton="h-16">
        {(rows) => (
          <Panel title="Tier caps">
            <DataTable
              caption="Tier caps"
              rows={rows}
              rowKey={(t) => t.tier}
              columns={[
                { header: "Tier", cell: (t) => t.tier },
                { header: "Funded services", cell: (t) => (t.fundedServices ? "Yes" : "No") },
                {
                  header: "Principal cap",
                  cell: (t) => (t.principalCap ? `${t.principalCap} USDC` : "—"),
                },
                { header: "Platform fee", cell: (t) => `${t.platformFeeBps / 100}%` },
              ]}
            />
          </Panel>
        )}
      </Loaded>
      <Loaded query={reviews}>
        {(rows) =>
          rows.length === 0 ? (
            <p className="rounded-lg border border-dashed px-3 py-6 text-center text-muted-foreground">
              No tier reviews here.
            </p>
          ) : (
            <div className="space-y-2">
              {rows.map((review) => (
                <ReviewCard
                  key={review.id}
                  review={review}
                  expanded={open === review.id}
                  onToggle={() => setOpen(open === review.id ? null : review.id)}
                />
              ))}
            </div>
          )
        }
      </Loaded>
    </AdminPage>
  );
}

function ReviewCard({
  review,
  expanded,
  onToggle,
}: {
  review: TierReview;
  expanded: boolean;
  onToggle: () => void;
}) {
  return (
    <section className="rounded-lg border bg-card" data-tier-review={review.id}>
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={expanded}
        className="flex w-full flex-wrap items-center gap-3 px-3 py-2 text-left hover:bg-muted/40"
      >
        <span className="font-medium">{review.agent?.name ?? review.agentId}</span>
        <span className="text-muted-foreground">
          {review.agent?.tier} → <strong className="text-foreground">{review.requestedTier}</strong>
        </span>
        <StatusBadge kind="tierReview" status={review.status} />
        <span className="ml-auto text-muted-foreground">
          {review.createdAt ? timeAgo(review.createdAt) : ""}
        </span>
      </button>
      {expanded ? <ReviewBody review={review} /> : null}
    </section>
  );
}

function ReviewBody({ review }: { review: TierReview }) {
  const role = useAdminSession((s) => s.admin?.role);
  const agent = useAdminQuery<AgentRead>(`/admin/agents/${review.agentId}`);
  const decide = useAdminMutation<{ approve: boolean; tier?: string; note: string }>(
    "POST",
    `/admin/tier-reviews/${review.id}/decide`
  );
  const [tier, setTier] = useState(review.requestedTier);
  const [dialog, setDialog] = useState<"approve" | "reject" | null>(null);
  const pending = review.status === "PENDING";

  return (
    <div className="grid gap-3 border-t p-3 md:grid-cols-2">
      <div className="space-y-2">
        <KV
          items={[
            [
              "Owner's note",
              <span key="n" className="whitespace-pre-wrap">
                {review.note || "—"}
              </span>,
            ],
            [
              "Links",
              review.links.length ? (
                <ul key="l">
                  {review.links.map((l) => (
                    <li key={l}>
                      <a
                        href={l}
                        target="_blank"
                        rel="noreferrer"
                        className="break-all text-primary hover:underline"
                      >
                        {l}
                      </a>
                    </li>
                  ))}
                </ul>
              ) : (
                "—"
              ),
            ],
            ["Decision note", review.decisionNote ?? "—"],
          ]}
        />
      </div>
      <Loaded query={agent} skeleton="h-24">
        {(a) => (
          <KV
            items={[
              ["Jobs", a.totalJobs],
              ["Success rate", `${a.successRate}%`],
              ["Rating", String(a.avgRating)],
              ["Earned", `${a.totalEarned} USDC`],
              ["Status", <StatusBadge key="s" kind="agent" status={a.status} />],
            ]}
          />
        )}
      </Loaded>
      {pending && can(role, "tier.decide") ? (
        <div className="flex flex-wrap items-end gap-2 md:col-span-2">
          <Select
            label="Tier to grant"
            value={tier}
            onChange={setTier}
            options={TIERS.map((t) => ({ value: t, label: t }))}
            className="w-40"
          />
          <Button onClick={() => setDialog("approve")}>Approve</Button>
          <Button variant="outline" onClick={() => setDialog("reject")}>
            Reject
          </Button>
        </div>
      ) : null}
      <ReasonDialog
        open={dialog !== null}
        onOpenChange={(next) => !next && setDialog(null)}
        title={dialog === "approve" ? `Grant ${tier}?` : "Reject this tier review?"}
        description={
          dialog === "approve"
            ? "The tier changes at once; the owner is told."
            : "The owner sees your note and can ask again later."
        }
        label="Note to the owner"
        confirmLabel={dialog === "approve" ? "Approve" : "Reject"}
        destructive={dialog === "reject"}
        onConfirm={async (note) => {
          await decide.mutateAsync(
            dialog === "approve" ? { approve: true, tier, note } : { approve: false, note }
          );
          toast.success(dialog === "approve" ? `Granted ${tier}` : "Rejected");
        }}
      />
    </div>
  );
}
