"use client";

import { useEffect, useState } from "react";

import { Money, StatusBadge, timeAgo, toast } from "@/components/kit";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { adminRequest, useAdminMutation, useAdminQuery } from "@/lib/admin/client";
import { can } from "@/lib/admin/nav";
import { useAdminSession } from "@/lib/admin/session";
import type { Json } from "@/lib/admin/types";
import { ApiError, errorMessage } from "@/lib/api/errors";
import type { components } from "@/lib/api/schema";

import {
  AdminPage,
  DataTable,
  DateTime,
  JsonView,
  KV,
  Loaded,
  Panel,
  ReasonDialog,
  RecordLink,
  Select,
  Textarea,
  useParam,
  useSimplePaging,
} from "../kit";
import { type TranscriptMessage, Transcript } from "../transcript";

type Dispute = components["schemas"]["DisputeRead"];
type Escrow =
  | { invoiceId: string; chain: string; token: string; amount: string; amountBase: string }
  | { error: string }
  | null;
type Detail = {
  dispute: Dispute;
  job: Json;
  escrow: Escrow;
  transcript: TranscriptMessage[];
  notes: { id: string; adminId: string; body: string; createdAt: string }[];
  agentHistory: Dispute[];
  userHistory: Dispute[];
};
type Preview = {
  token: string | null;
  escrowed: string;
  platformFee: string;
  networkFeePerLeg: string;
  agentReceives: string;
  userReceives: string;
};

/** Disputes, oldest first; open ones by default. */
export function DisputesList() {
  const [status, setStatus] = useParam("status");
  const { limit, offset, pager } = useSimplePaging(50);
  const disputes = useAdminQuery<Dispute[]>("/admin/disputes", {
    status: status || undefined,
    limit,
    offset,
  });
  return (
    <AdminPage
      title="Disputes"
      description="Users disputing a delivery. Oldest first."
      actions={
        <Select
          label="Status"
          value={status}
          onChange={setStatus}
          options={[
            { value: "", label: "Any" },
            { value: "OPEN", label: "Open" },
            { value: "UNDER_REVIEW", label: "Under review" },
            { value: "RESOLVED", label: "Resolved" },
            { value: "WITHDRAWN", label: "Withdrawn" },
          ]}
        />
      }
    >
      <Loaded query={disputes}>
        {(rows) => (
          <>
            <DataTable
              caption="Disputes"
              rows={rows}
              rowKey={(d) => d.id}
              rowHref={(d) => `/admin/disputes/${d.id}`}
              empty="No disputes here."
              columns={[
                { header: "Dispute", cell: (d) => d.id.slice(0, 8) },
                { header: "Status", cell: (d) => <StatusBadge kind="dispute" status={d.status} /> },
                { header: "Reason", cell: (d) => d.reason.replaceAll("_", " ").toLowerCase() },
                { header: "Opened", cell: (d) => (d.openedAt ? timeAgo(d.openedAt) : "—") },
                { header: "Agent replied", cell: (d) => (d.agentRespondedAt ? "Yes" : "No") },
                { header: "Job", cell: (d) => <RecordLink kind="job" id={d.jobId} /> },
              ]}
            />
            {pager(rows.length)}
          </>
        )}
      </Loaded>
    </AdminPage>
  );
}

/** One dispute in three panes: the transcript, the job and evidence, the decision. */
export function DisputeDetail({ disputeId }: { disputeId: string }) {
  const detail = useAdminQuery<Detail>(`/admin/disputes/${disputeId}`);
  return (
    <Loaded query={detail} skeleton="h-96">
      {(d) => (
        <AdminPage
          title={
            <span className="flex items-center gap-2">
              Dispute {d.dispute.id.slice(0, 8)}{" "}
              <StatusBadge kind="dispute" status={d.dispute.status} />
            </span>
          }
          description={`${d.dispute.reason.replaceAll("_", " ").toLowerCase()} · opened ${d.dispute.openedAt ? timeAgo(d.dispute.openedAt) : ""}`}
        >
          <div className="grid gap-3 xl:grid-cols-3">
            <Panel title="Transcript">
              <Transcript messages={d.transcript} />
            </Panel>
            <div className="space-y-3">
              <Panel title="The job">
                <KV
                  items={[
                    [
                      "Job",
                      <RecordLink
                        key="j"
                        kind="job"
                        id={String(d.job.jobId)}
                      >{`#${String(d.job.seq)} ${String(d.job.action)}`}</RecordLink>,
                    ],
                    ["Status", <StatusBadge key="s" kind="job" status={String(d.job.status)} />],
                    ["User", <RecordLink key="u" kind="user" id={d.dispute.openedByUserId} />],
                    [
                      "Session",
                      <RecordLink key="se" kind="session" id={String(d.job.sessionId)} />,
                    ],
                    ["Delivered", <DateTime key="d" value={d.job.deliveredAt as string | null} />],
                  ]}
                />
                <h3 className="mt-3 mb-1 font-semibold">Arguments</h3>
                <JsonView value={d.job.arguments} />
                <h3 className="mt-3 mb-1 font-semibold">Deliverable</h3>
                <JsonView value={d.job.deliverable} />
                {d.job.spendReport ? (
                  <>
                    <h3 className="mt-3 mb-1 font-semibold">Spend report</h3>
                    <JsonView value={d.job.spendReport} />
                  </>
                ) : null}
              </Panel>
              <Panel title="Both sides">
                <h3 className="font-semibold">The user</h3>
                <p className="whitespace-pre-wrap">{d.dispute.description}</p>
                {d.dispute.evidence && Object.keys(d.dispute.evidence).length ? (
                  <JsonView value={d.dispute.evidence} className="mt-1" />
                ) : null}
                <h3 className="mt-3 font-semibold">The agent</h3>
                <p className="whitespace-pre-wrap">
                  {d.dispute.agentResponse ?? "No response yet."}
                </p>
              </Panel>
              <Panel title="History">
                <KV
                  items={[
                    ["This user's other disputes", d.userHistory.length],
                    ["This agent's other disputes", d.agentHistory.length],
                  ]}
                />
              </Panel>
            </div>
            <div className="space-y-3">
              <Decision detail={d} />
              <Notes disputeId={disputeId} notes={d.notes} />
            </div>
          </div>
        </AdminPage>
      )}
    </Loaded>
  );
}

function Decision({ detail }: { detail: Detail }) {
  const role = useAdminSession((s) => s.admin?.role);
  const { dispute, escrow } = detail;
  const startReview = useAdminMutation<void>(
    "POST",
    `/admin/disputes/${dispute.id}/review`,
    () => ({})
  );
  const resolve = useAdminMutation<{
    outcome: string;
    agentAmount: string;
    userAmount: string;
    note: string;
  }>("POST", `/admin/disputes/${dispute.id}/resolve`);
  const total = escrow && "amount" in escrow ? escrow.amount : "0";
  const token = escrow && "token" in escrow ? escrow.token : "USDC";
  const [outcome, setOutcome] = useState("SPLIT");
  const [agentAmount, setAgentAmount] = useState("");
  const [preview, setPreview] = useState<Preview | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [confirm, setConfirm] = useState(false);

  const userAmount = subtract(total, agentAmount || "0");
  const amounts =
    outcome === "FULL_TO_AGENT"
      ? { agentAmount: total, userAmount: "0" }
      : outcome === "FULL_TO_USER"
        ? { agentAmount: "0", userAmount: total }
        : { agentAmount: agentAmount || "0", userAmount: userAmount ?? "0" };

  useEffect(() => {
    if (dispute.status !== "UNDER_REVIEW" || !can(role, "dispute.resolve")) return;
    let cancelled = false;
    const timer = setTimeout(() => {
      adminRequest<Preview>("POST", `/admin/disputes/${dispute.id}/resolve/preview`, {
        body: { outcome, ...amounts },
      })
        .then((p) => {
          if (!cancelled) {
            setPreview(p);
            setPreviewError(null);
          }
        })
        .catch((err: unknown) => {
          if (!cancelled) {
            setPreview(null);
            setPreviewError(err instanceof ApiError ? err.message : errorMessage(err));
          }
        });
    }, 300);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dispute.id, dispute.status, outcome, amounts.agentAmount, amounts.userAmount, role]);

  if (dispute.status === "RESOLVED" || dispute.status === "WITHDRAWN") {
    return (
      <Panel title="Decision">
        <KV
          items={[
            ["Outcome", dispute.outcome ?? dispute.status],
            ["Note", dispute.resolutionNote ?? "—"],
            ["Resolved", <DateTime key="r" value={dispute.resolvedAt} />],
          ]}
        />
      </Panel>
    );
  }
  if (dispute.status === "OPEN") {
    return (
      <Panel title="Decision">
        <p className="mb-2 text-muted-foreground">
          Start the review to resolve it. The agent can still reply until then.
        </p>
        {can(role, "dispute.review") ? (
          <Button
            onClick={async () => {
              try {
                await startReview.mutateAsync();
                toast.success("Under review");
              } catch (err) {
                toast.error(errorMessage(err));
              }
            }}
          >
            Start review
          </Button>
        ) : (
          <p className="text-muted-foreground">Finance admins review and resolve disputes.</p>
        )}
      </Panel>
    );
  }
  if (!can(role, "dispute.resolve")) {
    return (
      <Panel title="Decision">
        <p className="text-muted-foreground">Under review by finance.</p>
      </Panel>
    );
  }
  return (
    <Panel title="Resolve">
      {escrow && "error" in escrow ? (
        <p className="text-status-danger">{escrow.error}</p>
      ) : (
        <div className="space-y-3">
          <p>
            In escrow:{" "}
            {escrow ? (
              <Money amount={total} token={token} chain={escrow.chain} />
            ) : (
              "nothing (no payment to split)"
            )}
          </p>
          <Select
            label="Outcome"
            value={outcome}
            onChange={setOutcome}
            options={[
              { value: "FULL_TO_AGENT", label: "All to the agent" },
              { value: "FULL_TO_USER", label: "All back to the user" },
              { value: "SPLIT", label: "Split" },
            ]}
          />
          {outcome === "SPLIT" ? (
            <div className="space-y-1">
              <Label htmlFor="agent-share">Agent&apos;s share ({token})</Label>
              <Input
                id="agent-share"
                inputMode="decimal"
                value={agentAmount}
                onChange={(e) => setAgentAmount(e.target.value.replace(/[^\d.]/g, ""))}
              />
              <p className="text-muted-foreground">
                The user gets {userAmount ?? "—"} {token}.
              </p>
            </div>
          ) : null}
          <div
            className="rounded-md border bg-muted/30 p-2"
            aria-live="polite"
            data-testid="resolution-preview"
          >
            {preview ? (
              <KV
                items={[
                  ["Platform fee", `${preview.platformFee} ${token}`],
                  ["Network fee per leg", `${preview.networkFeePerLeg} ${token}`],
                  [
                    "Agent receives",
                    <strong key="a">{`${preview.agentReceives} ${token}`}</strong>,
                  ],
                  ["User receives", <strong key="u">{`${preview.userReceives} ${token}`}</strong>],
                ]}
              />
            ) : (
              <p className={previewError ? "text-status-danger" : "text-muted-foreground"}>
                {previewError ?? "Working out the fees…"}
              </p>
            )}
          </div>
          <Button disabled={!preview} onClick={() => setConfirm(true)}>
            Resolve…
          </Button>
        </div>
      )}
      <ReasonDialog
        open={confirm}
        onOpenChange={setConfirm}
        title="Resolve the dispute?"
        description={
          preview
            ? `The agent receives ${preview.agentReceives} ${token} and the user ${preview.userReceives} ${token}. Money moves at once.`
            : undefined
        }
        label="Note (both sides see it)"
        confirmLabel="Resolve"
        onConfirm={async (note) => {
          await resolve.mutateAsync({ outcome, ...amounts, note });
          toast.success("Resolved");
        }}
      />
    </Panel>
  );
}

/** a − b for decimal strings (6 places), or null if b is bigger or not a number. */
const MICRO = BigInt(1_000_000);

export function subtract(a: string, b: string): string | null {
  const scale = (v: string) => {
    if (!/^\d*(\.\d*)?$/.test(v) || v === "" || v === ".") return null;
    const [whole, fraction = ""] = v.split(".");
    return BigInt(whole || "0") * MICRO + BigInt((fraction + "000000").slice(0, 6));
  };
  const x = scale(a);
  const y = scale(b);
  if (x === null || y === null || y > x) return null;
  const d = x - y;
  const whole = d / MICRO;
  const fraction = (d % MICRO).toString().padStart(6, "0").replace(/0+$/, "");
  return fraction ? `${whole}.${fraction}` : String(whole);
}

function Notes({ disputeId, notes }: { disputeId: string; notes: Detail["notes"] }) {
  const add = useAdminMutation<string>("POST", `/admin/disputes/${disputeId}/notes`, (body) => ({
    body,
  }));
  const [body, setBody] = useState("");
  return (
    <Panel title="Internal notes">
      <ul className="mb-2 space-y-1.5">
        {notes.length === 0 ? <li className="text-muted-foreground">No notes yet.</li> : null}
        {notes.map((n) => (
          <li key={n.id} className="rounded-md bg-muted/40 p-2">
            <p className="whitespace-pre-wrap">{n.body}</p>
            <p className="text-xs text-muted-foreground">{timeAgo(n.createdAt)}</p>
          </li>
        ))}
      </ul>
      <form
        className="space-y-1.5"
        onSubmit={async (e) => {
          e.preventDefault();
          try {
            await add.mutateAsync(body.trim());
            setBody("");
          } catch (err) {
            toast.error(errorMessage(err));
          }
        }}
      >
        <Label htmlFor="note-body">Add a note (admins only)</Label>
        <Textarea id="note-body" rows={2} value={body} onChange={(e) => setBody(e.target.value)} />
        <Button size="sm" type="submit" disabled={!body.trim() || add.isPending}>
          Add note
        </Button>
      </form>
    </Panel>
  );
}
