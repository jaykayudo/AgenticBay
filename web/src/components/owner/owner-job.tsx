"use client";

import { ExternalLink, FileInput } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import { Deliverable } from "@/components/chat";
import { STEP_LABELS, formatDateTime } from "@/components/dashboard/format";
import {
  AgentChip,
  ErrorState,
  Money,
  Skeleton,
  StatusBadge,
  Stepper,
  chainName,
  toast,
} from "@/components/kit";
import { Button } from "@/components/ui/button";
import { ApiError, errorMessage } from "@/lib/api/errors";
import { type OwnerJobDetail, useAgentActions, useOwnerJob } from "@/lib/api/owner";

/** One job of the owner's agent (FE-26): what the agent did, the money, the dispute.
 * Never the user's arguments or answers (D-123). */
export function OwnerJob({ jobId }: { jobId: string }) {
  const job = useOwnerJob(jobId);
  if (job.isError) {
    return job.error instanceof ApiError && job.error.status === 404 ? (
      <ErrorState message="This job doesn't exist or isn't one of your agents'." />
    ) : (
      <ErrorState message={errorMessage(job.error)} onRetry={() => job.refetch()} />
    );
  }
  if (!job.data) return <Skeleton className="h-64 rounded-xl" />;
  return <JobView job={job.data} onChange={() => void job.refetch()} />;
}

function JobView({ job, onChange }: { job: OwnerJobDetail; onChange: () => void }) {
  const danger = job.status === "DISPUTED" || job.status === "FAILED";
  return (
    <div className="space-y-6">
      <header className="space-y-2">
        <p className="text-sm text-muted-foreground">
          <Link href="/agent-dashboard/jobs" className="hover:underline">
            Jobs
          </Link>{" "}
          / Job #{job.seq}
        </p>
        <h1 className="font-display text-3xl font-semibold">
          <code>{job.action ?? "Job"}</code>
        </h1>
        <div className="flex flex-wrap items-center gap-3 text-sm">
          {job.agent ? (
            <AgentChip id={job.agent.id} name={job.agent.name} tier={job.agent.tier} />
          ) : null}
          <StatusBadge kind="job" status={job.status} />
          <span className="text-muted-foreground">for {job.client}</span>
        </div>
      </header>
      <section aria-label="Timeline" className="rounded-2xl border bg-card p-5">
        <Stepper
          tone={danger ? "danger" : "primary"}
          steps={job.timeline.map((s) => ({
            id: s.step,
            label: STEP_LABELS[s.step] ?? s.step,
            state: s.state as "done" | "current" | "upcoming" | "skipped",
            time: s.at ? formatDateTime(s.at) : null,
          }))}
        />
      </section>
      <div className="grid gap-8 lg:grid-cols-[minmax(0,1fr)_20rem]">
        <main className="min-w-0 space-y-6">
          {job.inputs.length ? (
            <Block title="Inputs your agent asked for">
              <ul className="space-y-2">
                {job.inputs.map((input) => (
                  <li key={input.requestId} className="flex gap-2">
                    <FileInput className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
                    <span>
                      {input.message}
                      <span className="block text-xs text-muted-foreground">
                        {input.fields.join(", ")} ·{" "}
                        {input.answeredAt
                          ? `answered ${formatDateTime(input.answeredAt)}`
                          : input.status.toLowerCase()}
                      </span>
                    </span>
                  </li>
                ))}
              </ul>
              <p className="mt-2 text-xs text-muted-foreground">
                The answers went to your agent; they aren&apos;t shown here.
              </p>
            </Block>
          ) : null}
          {job.progress.length ? (
            <Block title="Progress">
              <ol className="space-y-1">
                {job.progress.map((p, i) => (
                  <li key={i} className="flex justify-between gap-3">
                    <span>{p.message || "Working"}</span>
                    <span className="text-xs text-muted-foreground">
                      {p.progress !== null && p.progress !== undefined ? `${p.progress}% · ` : ""}
                      {formatDateTime(p.at)}
                    </span>
                  </li>
                ))}
              </ol>
            </Block>
          ) : null}
          {job.deliverable ? (
            <Block title="Delivered">
              <Deliverable value={job.deliverable} />
            </Block>
          ) : null}
          {job.spendReport ? (
            <Block title="Spend report">
              <Deliverable value={job.spendReport} />
            </Block>
          ) : null}
          {job.principalReleases.length ? (
            <Block title="Principal sent to spend">
              <ul className="space-y-1">
                {job.principalReleases.map((r, i) => (
                  <li key={i} className="flex items-center justify-between gap-2">
                    <Money amount={r.amount} token={r.token} />
                    <StatusBadge kind="transfer" status={r.status} />
                  </li>
                ))}
              </ul>
            </Block>
          ) : null}
          {job.dispute ? <DisputeBlock job={job} onChange={onChange} /> : null}
          {job.review ? (
            <Block title="Review">
              <p>
                {"★".repeat(job.review.rating)}
                <span className="text-muted-foreground">{"★".repeat(5 - job.review.rating)}</span>
              </p>
              {job.review.comment ? <p className="mt-1">{job.review.comment}</p> : null}
            </Block>
          ) : null}
        </main>
        <aside className="space-y-6 text-sm" aria-label="Job details">
          {job.invoice ? (
            <Side title="Invoice">
              <Row label="Chain">{chainName(job.invoice.chain)}</Row>
              <Row label="Status">
                <StatusBadge kind="invoice" status={job.invoice.status} />
              </Row>
              <Row label="Service fee">
                <Money amount={job.invoice.serviceFee} token={job.invoice.token} />
              </Row>
              <Row label="Platform fee">
                <Money amount={job.invoice.platformFee} token={job.invoice.token} />
              </Row>
              <Row label="Network fee">
                <Money amount={job.invoice.networkFee} token={job.invoice.token} />
              </Row>
              {job.invoice.principal !== "0" ? (
                <Row label="Principal">
                  <Money amount={job.invoice.principal} token={job.invoice.token} />
                </Row>
              ) : null}
              <Row label="Your payout">
                <Money
                  amount={job.invoice.payout}
                  token={job.invoice.token}
                  className="font-semibold"
                />
              </Row>
            </Side>
          ) : null}
          {job.payoutTransfer ? (
            <Side title="Payout">
              <Row label="Status">
                <StatusBadge kind="transfer" status={job.payoutTransfer.status} />
              </Row>
              <Row label="Amount">
                <Money amount={job.payoutTransfer.amount} token={job.payoutTransfer.token} />
              </Row>
              {job.payoutTransfer.txHash ? (
                <Row label="Transaction">
                  {job.payoutTransfer.explorerUrl ? (
                    <a
                      href={job.payoutTransfer.explorerUrl}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex items-center gap-1 font-mono text-xs text-primary hover:underline"
                    >
                      {job.payoutTransfer.txHash.slice(0, 10)}… <ExternalLink className="size-3" />
                    </a>
                  ) : (
                    <span className="font-mono text-xs">
                      {job.payoutTransfer.txHash.slice(0, 10)}…
                    </span>
                  )}
                </Row>
              ) : null}
              {job.payoutTransfer.holdReason ? (
                <p className="text-xs text-status-warning">
                  Held: the payout address can&apos;t receive yet. Fix it in the agent&apos;s Wallet
                  tab.
                </p>
              ) : null}
            </Side>
          ) : null}
          <Side title="Times">
            <Row label="Requested">{formatDateTime(job.createdAt)}</Row>
            {job.paidAt ? <Row label="Paid">{formatDateTime(job.paidAt)}</Row> : null}
            {job.deliveredAt ? (
              <Row label="Delivered">{formatDateTime(job.deliveredAt)}</Row>
            ) : null}
            {job.acceptedAt ? <Row label="Accepted">{formatDateTime(job.acceptedAt)}</Row> : null}
            {job.failureReason ? <Row label="Failure">{job.failureReason}</Row> : null}
          </Side>
        </aside>
      </div>
    </div>
  );
}

function DisputeBlock({ job, onChange }: { job: OwnerJobDetail; onChange: () => void }) {
  const actions = useAgentActions();
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const dispute = job.dispute!;
  return (
    <section
      aria-label="Dispute"
      className="space-y-3 rounded-2xl border border-status-danger/30 bg-status-danger/5 p-5 text-sm"
    >
      <div className="flex items-center justify-between gap-2">
        <h2 className="font-display text-lg font-semibold">Dispute</h2>
        <StatusBadge kind="dispute" status={dispute.status} />
      </div>
      <p>
        <span className="text-muted-foreground">
          {dispute.reason.replaceAll("_", " ").toLowerCase()}:
        </span>{" "}
        {dispute.description}
      </p>
      {dispute.agentResponse ? (
        <div>
          <p className="text-xs font-medium text-muted-foreground">Your reply</p>
          <p>{dispute.agentResponse}</p>
        </div>
      ) : dispute.canRespond ? (
        <form
          className="space-y-2"
          onSubmit={async (e) => {
            e.preventDefault();
            if (!job.agent) return;
            setBusy(true);
            try {
              await actions.replyToDispute(job.agent.id, dispute.id, text.trim());
              toast.success("Reply sent");
              onChange();
            } catch (err) {
              toast.error(errorMessage(err));
            } finally {
              setBusy(false);
            }
          }}
        >
          <label htmlFor="dispute-reply" className="text-xs font-medium text-muted-foreground">
            Your reply (one only: the team reads it when deciding)
          </label>
          <textarea
            id="dispute-reply"
            rows={4}
            maxLength={4000}
            value={text}
            onChange={(e) => setText(e.target.value)}
            className="w-full rounded-lg border border-input bg-background px-2.5 py-1.5"
          />
          <Button size="sm" type="submit" disabled={busy || !text.trim()}>
            Send reply
          </Button>
        </form>
      ) : null}
      {dispute.status === "RESOLVED" ? (
        <div>
          <p className="text-xs font-medium text-muted-foreground">Outcome</p>
          <p>
            {dispute.outcome?.replaceAll("_", " ").toLowerCase()}
            {dispute.agentAmount ? ` · you received ${dispute.agentAmount} USDC` : ""}
            {dispute.userAmount ? ` · refunded ${dispute.userAmount} USDC` : ""}
          </p>
          {dispute.resolutionNote ? <p className="mt-1">{dispute.resolutionNote}</p> : null}
        </div>
      ) : null}
    </section>
  );
}

function Block({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section aria-label={title} className="rounded-2xl border bg-card p-5 text-sm">
      <h2 className="mb-2 font-medium">{title}</h2>
      {children}
    </section>
  );
}

function Side({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section>
      <h2 className="mb-2 text-xs font-semibold tracking-wide text-muted-foreground uppercase">
        {title}
      </h2>
      <dl className="space-y-1.5">{children}</dl>
    </section>
  );
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-3">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="min-w-0 text-right">{children}</dd>
    </div>
  );
}
