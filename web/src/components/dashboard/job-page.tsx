"use client";

import { ExternalLink, MessagesSquare, Star } from "lucide-react";
import Link from "next/link";
import { useMemo, useState } from "react";

import { FeedList, type FeedHandlers, ReviewPrompt } from "@/components/chat";
import type { FeedEvent } from "@/components/chat/types";
import {
  Address,
  AgentChip,
  ConfirmDialog,
  CopyButton,
  Countdown,
  Elapsed,
  ErrorState,
  Money,
  Skeleton,
  StatusBadge,
  Stepper,
  chainName,
  toast,
} from "@/components/kit";
import { CancelJobModal, DisputeModal } from "@/components/session/modals";
import { useInvoicePayments } from "@/components/session/use-invoice-payments";
import { buttonVariants } from "@/components/ui/button";
import { ApiError, errorMessage } from "@/lib/api/errors";
import {
  useJobActions,
  useJobDetail,
  useJobFeed,
  useMeta,
  useSessionActions,
  useWithdrawDispute,
} from "@/lib/api/queries";
import type { components } from "@/lib/api/schema";
import { cn } from "@/lib/utils";

import { formatDateTime, jobTitle, shortId, STEP_LABELS } from "./format";

type JobDetail = components["schemas"]["JobDetailRead"];
const LIVE_MS = 5_000;
const ENDED = new Set(["completed", "cancelled"]);

/** Still changing: poll it (a job that ended only changes when the user acts). */
function isLive(job: JobDetail | undefined): boolean {
  return !job || !ENDED.has(job.statusGroup);
}

/** One job (FE-08): its timeline, its own part of the session's feed, and the side panel. */
export function JobPage({ jobId }: { jobId: string }) {
  const detail = useJobDetail(jobId, (data) => (isLive(data) ? LIVE_MS : false));
  const job = detail.data;
  const feed = useJobFeed(job?.sessionId, jobId, isLive(job) ? LIVE_MS : false);

  if (detail.isError) {
    return detail.error instanceof ApiError && detail.error.status === 404 ? (
      <ErrorState message="This job doesn't exist or isn't yours." />
    ) : (
      <ErrorState message={errorMessage(detail.error)} onRetry={() => detail.refetch()} />
    );
  }
  if (!job) {
    return (
      <div className="space-y-4" aria-busy="true">
        <Skeleton className="h-10 w-1/2" />
        <Skeleton className="h-20 rounded-2xl" />
        <Skeleton className="h-64 rounded-2xl" />
      </div>
    );
  }
  return (
    <JobView
      job={job}
      events={(feed.data?.items ?? []) as FeedEvent[]}
      feedLoading={feed.isPending}
      refresh={() => {
        void detail.refetch();
        void feed.refetch();
      }}
    />
  );
}

function JobView({
  job,
  events,
  feedLoading,
  refresh,
}: {
  job: JobDetail;
  events: FeedEvent[];
  feedLoading: boolean;
  refresh: () => void;
}) {
  const meta = useMeta();
  const jobs = useJobActions();
  const session = useSessionActions(job.sessionId);
  const withdrawDispute = useWithdrawDispute();
  const demo = meta.data?.networkMode === "LOCAL" || meta.data?.networkMode === "DEMO";
  const [cancelling, setCancelling] = useState(false);
  const [disputing, setDisputing] = useState(false);
  const [withdrawing, setWithdrawing] = useState(false);
  const [draft, setDraft] = useState<{ rating: number; comment: string } | null>(null);
  const [inputs, setInputs] = useState<
    Record<string, { busy?: boolean; errors?: Record<string, string> }>
  >({});

  const findInvoice = (id: string) =>
    events.find(
      (e): e is Extract<FeedEvent, { kind: "invoice" }> => e.kind === "invoice" && e.data.id === id
    )?.data;
  const payments = useInvoicePayments(findInvoice, refresh);

  // The review lives in its own section here; the chat's prompts would repeat it.
  const hidden = useMemo(
    () => new Set(events.filter((e) => e.kind === "review_prompt").map((e) => e.seq)),
    [events]
  );

  const run = async (work: () => Promise<unknown>, success?: string) => {
    try {
      await work();
      if (success) toast.success(success);
      refresh();
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };

  const handlers: FeedHandlers = {
    demo,
    invoiceView: payments.view,
    invoice: payments.actions,
    job: () => ({
      onAccept: job.canAccept
        ? () => void run(() => jobs.accept(job.id), "Accepted · the agent is paid")
        : undefined,
      onDispute: job.canDispute ? () => setDisputing(true) : undefined,
    }),
    inputState: (requestId) => inputs[requestId] ?? {},
    onSubmitInputs: async (requestId, values) => {
      setInputs((prev) => ({ ...prev, [requestId]: { busy: true } }));
      try {
        await session.answerInput(requestId, values);
        setInputs((prev) => ({ ...prev, [requestId]: {} }));
        refresh();
      } catch (err) {
        const fields = err instanceof ApiError ? (err.fields as Record<string, string>) : undefined;
        setInputs((prev) => ({ ...prev, [requestId]: { errors: fields } }));
        toast.error(errorMessage(err));
      }
    },
  };

  const danger = job.status === "DISPUTED" || job.status === "FAILED";
  const invoice =
    [...job.invoices].reverse().find((i) => i.status !== "CANCELLED") ?? job.invoices.at(-1);

  return (
    <div className="space-y-6">
      <header className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0 space-y-2">
          <p className="text-sm text-muted-foreground">
            <Link href="/user-dashboard/jobs" className="hover:underline">
              Jobs
            </Link>{" "}
            / Job #{job.seq}
          </p>
          <h1 className="font-display text-3xl font-semibold">{jobTitle(job)}</h1>
          <div className="flex flex-wrap items-center gap-3">
            {job.agent ? (
              <AgentChip
                id={job.agent.id}
                name={job.agent.name}
                avatarUrl={job.agent.avatarUrl}
                tier={job.agent.tier}
              />
            ) : null}
            <StatusBadge kind="job" status={job.status} />
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Link
            href={`/user-dashboard/sessions/${job.sessionId}`}
            className={buttonVariants({ variant: "outline" })}
          >
            <MessagesSquare /> Open session
          </Link>
          {job.canCancel ? (
            <button
              type="button"
              onClick={() => setCancelling(true)}
              className={cn(buttonVariants({ variant: "ghost" }), "text-status-danger")}
            >
              Cancel job
            </button>
          ) : null}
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
        {job.status === "IN_PROGRESS" ? (
          <p className="mt-4 flex flex-wrap gap-x-6 gap-y-1 border-t pt-3 text-sm">
            {job.paidAt ? (
              <span>
                Running for <Elapsed since={job.paidAt} className="font-medium" />
              </span>
            ) : null}
            {job.deliverDeadline ? (
              <span className="text-muted-foreground">
                Due in{" "}
                <Countdown until={job.deliverDeadline} className="font-medium text-foreground" />
              </span>
            ) : null}
          </p>
        ) : null}
      </section>

      <div className="grid gap-8 lg:grid-cols-[minmax(0,1fr)_20rem]">
        <main className="min-w-0 space-y-6" aria-label="Job feed">
          {feedLoading ? (
            <Skeleton className="h-48 rounded-2xl" />
          ) : events.length === 0 ? (
            <p className="text-sm text-muted-foreground">Nothing has happened in this job yet.</p>
          ) : (
            <FeedList events={events} handlers={handlers} hidden={hidden} />
          )}

          {job.dispute ? (
            <DisputeBlock dispute={job.dispute} onWithdraw={() => setWithdrawing(true)} />
          ) : null}

          {job.review ? (
            <ReviewPrompt
              rating={job.review.rating}
              comment={job.review.comment ?? ""}
              drafted={false}
              posted
            />
          ) : job.canReview ? (
            <ReviewPrompt
              key={draft ? `${draft.rating}-${draft.comment}` : "empty"}
              rating={draft?.rating ?? 0}
              comment={draft?.comment ?? ""}
              drafted={!!draft}
              posted={false}
              onDraft={() =>
                void run(async () => {
                  setDraft(await jobs.draftReview(job.id));
                })
              }
              onSubmit={(review) =>
                void run(
                  () =>
                    jobs.review(job.id, { rating: review.rating, comment: review.comment || null }),
                  "Review posted"
                )
              }
            />
          ) : null}
        </main>

        <aside className="space-y-6 text-sm" aria-label="Job details">
          <Section title="Job">
            <Row label="Id">
              <span className="inline-flex items-center font-mono text-xs">
                {shortId(job.id)}
                <CopyButton value={job.id} label="Copy job id" />
              </span>
            </Row>
            <Row label="Session">
              <Link
                href={`/user-dashboard/sessions/${job.sessionId}`}
                className="text-primary hover:underline"
              >
                Open
              </Link>
            </Row>
            <Row label="Action">
              <span className="font-mono text-xs">{job.action ?? "—"}</span>
            </Row>
            <Row label="Requested">{formatDateTime(job.createdAt)}</Row>
            {job.paidAt ? <Row label="Paid">{formatDateTime(job.paidAt)}</Row> : null}
            {job.deliveredAt ? (
              <Row label="Delivered">{formatDateTime(job.deliveredAt)}</Row>
            ) : null}
            {job.acceptedAt ? <Row label="Accepted">{formatDateTime(job.acceptedAt)}</Row> : null}
          </Section>

          {invoice ? (
            <Section title="Payment">
              <Row label="Chain">{chainName(invoice.chain)}</Row>
              <Row label="Invoice">
                <StatusBadge kind="invoice" status={invoice.status} />
              </Row>
              {invoice.items.map((item, i) => (
                <Row key={i} label={ITEM_LABELS[item.kind] ?? item.kind}>
                  <Money amount={item.amount} token={invoice.token} />
                </Row>
              ))}
              <Row label="Network fee">
                <Money amount={invoice.networkFee} token={invoice.token} />
              </Row>
              <Row label="Total">
                <Money amount={invoice.total} token={invoice.token} className="font-semibold" />
              </Row>
              <Row label="Received">
                <Money amount={invoice.received} token={invoice.token} />
              </Row>
              {invoice.depositTarget ? (
                <Row label="Pay to">
                  <Address value={invoice.depositTarget.address} />
                </Row>
              ) : null}
              {invoice.depositTarget?.toRef ? (
                <Row label="Memo">
                  <span className="font-mono">{invoice.depositTarget.toRef}</span>
                </Row>
              ) : null}
              {invoice.refundAddress ? (
                <Row label="Refunds to">
                  <Address value={invoice.refundAddress} />
                </Row>
              ) : null}
              {invoice.deposits?.map((d) => (
                <Row key={d.id} label="Deposit">
                  <TxLink hash={d.txHash} href={d.explorerUrl} />
                </Row>
              ))}
              {invoice.refunds?.map((r) => (
                <Row key={r.id} label={`Refund · ${r.amount}`}>
                  {r.txHash ? (
                    <TxLink hash={r.txHash} href={r.explorerUrl} />
                  ) : (
                    <StatusBadge kind="transfer" status={r.status} />
                  )}
                </Row>
              ))}
            </Section>
          ) : null}

          {job.agent ? (
            <Section title="Agent">
              <Row label="Name">
                <Link href={`/agents/${job.agent.id}`} className="text-primary hover:underline">
                  {job.agent.name}
                </Link>
              </Row>
              {job.agent.tier ? <Row label="Tier">{tierLabel(job.agent.tier)}</Row> : null}
              {job.agent.avgRating && job.agent.avgRating !== "0.00" ? (
                <Row label="Rating">
                  <span className="inline-flex items-center gap-1">
                    <Star className="size-3.5 fill-amber-400 text-amber-400" />
                    {Number(job.agent.avgRating).toFixed(1)}
                  </span>
                </Row>
              ) : null}
            </Section>
          ) : null}

          {job.status === "CANCELLED" || job.status === "EXPIRED" || job.status === "FAILED" ? (
            <Section title="Outcome">
              {job.cancelNote ? <Row label="Your reason">{job.cancelNote}</Row> : null}
              {job.cancelReason ? (
                <Row label="Cancelled by">{CANCELLED_BY[job.cancelReason] ?? job.cancelReason}</Row>
              ) : null}
              {job.cancelOutcome ? (
                <Row label="Refund">{OUTCOMES[job.cancelOutcome] ?? job.cancelOutcome}</Row>
              ) : null}
              {job.failureReason ? <Row label="Failure">{job.failureReason}</Row> : null}
            </Section>
          ) : null}
        </aside>
      </div>

      <CancelJobModal
        open={cancelling}
        onOpenChange={setCancelling}
        inProgress={job.status === "IN_PROGRESS"}
        onSubmit={async (reason) => {
          await jobs.cancel(job.id, reason);
          toast.success("Cancel requested");
          refresh();
        }}
      />
      <DisputeModal
        open={disputing}
        onOpenChange={setDisputing}
        onSubmit={async ({ reason, description, links }) => {
          await jobs.dispute(job.id, {
            reason,
            description,
            evidence: links.length ? { links } : {},
          });
          toast.success("Dispute opened · under review");
          refresh();
        }}
      />
      <ConfirmDialog
        open={withdrawing}
        onOpenChange={setWithdrawing}
        title="Withdraw your dispute?"
        description="The job counts as accepted and the agent is paid."
        confirmLabel="Withdraw dispute"
        destructive
        onConfirm={async () => {
          if (!job.dispute) return;
          try {
            await withdrawDispute.mutateAsync(job.dispute.id);
            toast.success("Dispute withdrawn");
            refresh();
          } catch (err) {
            toast.error(errorMessage(err));
          }
        }}
      />
    </div>
  );
}

/** "LEVEL_2" → "Level 2". */
function tierLabel(tier: string): string {
  return tier.replace(/^LEVEL_/i, "Level ").replaceAll("_", " ");
}

const ITEM_LABELS: Record<string, string> = {
  SERVICE_FEE: "Service fee",
  PRINCIPAL: "Principal",
};
const CANCELLED_BY: Record<string, string> = {
  USER: "You",
  DEADLINE: "The deadline",
  SESSION_CLOSED: "Closing the session",
  ADMIN: "Support",
};
const OUTCOMES: Record<string, string> = {
  REFUND_ALL: "Everything refunded",
  REFUND_SERVICE_FEE: "Service fee refunded",
  NO_REFUND: "No refund",
};

function DisputeBlock({
  dispute,
  onWithdraw,
}: {
  dispute: NonNullable<JobDetail["dispute"]>;
  onWithdraw: () => void;
}) {
  return (
    <section
      aria-label="Dispute"
      className="space-y-3 rounded-2xl border border-status-danger/30 bg-status-danger/5 p-5 text-sm"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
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
          <p className="text-xs font-medium text-muted-foreground">The agent answered</p>
          <p>{dispute.agentResponse}</p>
        </div>
      ) : null}
      {dispute.status === "RESOLVED" ? (
        <div>
          <p className="text-xs font-medium text-muted-foreground">Resolution</p>
          <p>
            {dispute.outcome ? `${dispute.outcome.replaceAll("_", " ").toLowerCase()}. ` : ""}
            {dispute.resolutionNote}
          </p>
        </div>
      ) : null}
      {dispute.status === "OPEN" ? (
        <button
          type="button"
          onClick={onWithdraw}
          className={buttonVariants({ variant: "outline", size: "sm" })}
        >
          Withdraw dispute
        </button>
      ) : null}
    </section>
  );
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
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

function TxLink({ hash, href }: { hash: string; href?: string | null }) {
  return href ? (
    <a
      href={href}
      target="_blank"
      rel="noreferrer"
      className="inline-flex items-center gap-1 font-mono text-xs text-primary hover:underline"
    >
      {hash.slice(0, 10)}… <ExternalLink className="size-3" />
    </a>
  ) : (
    <span className="font-mono text-xs">{hash.slice(0, 10)}…</span>
  );
}
