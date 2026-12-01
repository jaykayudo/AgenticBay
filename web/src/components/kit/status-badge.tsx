import { cn } from "@/lib/utils";

/** Every backend status maps to a tone (a status token) and a label (D-80 design pass). */
export type Tone = "success" | "warning" | "danger" | "info" | "muted";

type Entry = { tone: Tone; label: string };

export const STATUS_MAPS: Record<string, Record<string, Entry>> = {
  job: {
    CREATED: { tone: "info", label: "Requested" },
    AWAITING_PAYMENT: { tone: "warning", label: "Awaiting payment" },
    IN_PROGRESS: { tone: "info", label: "In progress" },
    DELIVERED: { tone: "warning", label: "Delivered" },
    ACCEPTED: { tone: "success", label: "Accepted" },
    SETTLED: { tone: "success", label: "Completed" },
    EXPIRED: { tone: "muted", label: "Expired" },
    CANCELLED: { tone: "muted", label: "Cancelled" },
    FAILED: { tone: "danger", label: "Failed" },
    DISPUTED: { tone: "danger", label: "Disputed" },
    RESOLVED: { tone: "success", label: "Resolved" },
  },
  invoice: {
    PENDING: { tone: "warning", label: "To pay" },
    PARTIALLY_PAID: { tone: "warning", label: "Partly paid" },
    PAID: { tone: "success", label: "Paid · in escrow" },
    RELEASING: { tone: "info", label: "Releasing" },
    DISBURSED: { tone: "success", label: "Released" },
    EXPIRED: { tone: "muted", label: "Expired" },
    CANCELLED: { tone: "muted", label: "Replaced" },
    REFUNDING: { tone: "info", label: "Refunding" },
    REFUNDED: { tone: "muted", label: "Refunded" },
    REFUND_HELD: { tone: "warning", label: "Refund needs an address" },
    REFUND_UNCLAIMED: { tone: "danger", label: "Refund with support" },
  },
  transfer: {
    PENDING: { tone: "info", label: "Pending" },
    SUBMITTING: { tone: "info", label: "Sending" },
    SUBMITTED: { tone: "info", label: "Confirming" },
    CONFIRMED: { tone: "success", label: "Confirmed" },
    FAILED: { tone: "danger", label: "Failed" },
    HELD: { tone: "warning", label: "Held" },
    CANCELLED: { tone: "muted", label: "Cancelled" },
  },
  activation: {
    AWAITING_FUNDING: { tone: "warning", label: "Not activated" },
    ACTIVATING: { tone: "info", label: "Activating" },
    ACTIVE: { tone: "success", label: "Active" },
    FROZEN: { tone: "danger", label: "Frozen" },
  },
  dispute: {
    OPEN: { tone: "warning", label: "Open" },
    UNDER_REVIEW: { tone: "info", label: "Under review" },
    RESOLVED: { tone: "success", label: "Resolved" },
    WITHDRAWN: { tone: "muted", label: "Withdrawn" },
  },
  agent: {
    DRAFT: { tone: "muted", label: "Draft" },
    PENDING: { tone: "info", label: "In review" },
    ACTIVE: { tone: "success", label: "Live" },
    PAUSED: { tone: "warning", label: "Paused" },
    SUSPENDED: { tone: "danger", label: "Suspended" },
    REJECTED: { tone: "danger", label: "Rejected" },
  },
  tierReview: {
    PENDING: { tone: "info", label: "Review requested" },
    APPROVED: { tone: "success", label: "Approved" },
    REJECTED: { tone: "danger", label: "Not approved" },
    WITHDRAWN: { tone: "muted", label: "Withdrawn" },
  },
  readiness: {
    READY: { tone: "success", label: "Ready" },
    NOT_READY: { tone: "warning", label: "Not ready" },
  },
  // Admin console (Phase 18)
  session: {
    STARTED: { tone: "info", label: "Started" },
    CONNECTED: { tone: "info", label: "Connected" },
    IN_JOB: { tone: "warning", label: "In a job" },
    CLOSED: { tone: "muted", label: "Closed" },
  },
  deposit: {
    UNMATCHED: { tone: "info", label: "Unmatched" },
    MATCHED: { tone: "success", label: "Matched" },
    LATE: { tone: "warning", label: "Late" },
    EXCESS: { tone: "warning", label: "Excess" },
    ORPHAN: { tone: "danger", label: "Orphan" },
    TOPUP: { tone: "success", label: "Top-up" },
  },
  approval: {
    PENDING_APPROVAL: { tone: "warning", label: "Awaiting approval" },
    APPROVED: { tone: "info", label: "Approved" },
    EXECUTING: { tone: "info", label: "Executing" },
    EXECUTED: { tone: "success", label: "Executed" },
    REJECTED: { tone: "muted", label: "Rejected" },
    FAILED: { tone: "danger", label: "Failed" },
  },
  user: {
    ACTIVE: { tone: "success", label: "Active" },
    SUSPENDED: { tone: "danger", label: "Suspended" },
    BANNED: { tone: "danger", label: "Banned" },
    PENDING: { tone: "info", label: "Pending" },
  },
  task: {
    RUNNING: { tone: "info", label: "Running" },
    SUCCESS: { tone: "success", label: "Succeeded" },
    FAILED: { tone: "danger", label: "Failed" },
  },
};

export type StatusKind = keyof typeof STATUS_MAPS;

const TONE_CLASS: Record<Tone, string> = {
  success: "bg-status-success/12 text-status-success",
  warning: "bg-status-warning/14 text-status-warning",
  danger: "bg-status-danger/12 text-status-danger",
  info: "bg-status-info/12 text-status-info",
  muted: "bg-status-muted/14 text-status-muted",
};

/** The tone and label for a status (unknown statuses read as muted, verbatim). */
export function statusEntry(kind: StatusKind, status: string): Entry {
  return (
    STATUS_MAPS[kind]?.[status] ?? {
      tone: "muted",
      label: status.replaceAll("_", " ").toLowerCase(),
    }
  );
}

export function StatusBadge({
  kind,
  status,
  className,
}: {
  kind: StatusKind;
  status: string;
  className?: string;
}) {
  const { tone, label } = statusEntry(kind, status);
  return (
    <span
      data-tone={tone}
      className={cn(
        "inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-semibold whitespace-nowrap",
        TONE_CLASS[tone],
        className
      )}
    >
      <span aria-hidden className="size-1.5 rounded-full bg-current" />
      {label}
    </span>
  );
}
