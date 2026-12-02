/** Shared display helpers for the dashboard pages. */

const DATE: Intl.DateTimeFormatOptions = { day: "numeric", month: "short", year: "numeric" };
const DATE_TIME: Intl.DateTimeFormatOptions = { ...DATE, hour: "2-digit", minute: "2-digit" };

export function formatDate(value?: string | null): string {
  return value ? new Date(value).toLocaleDateString(undefined, DATE) : "—";
}

export function formatDateTime(value?: string | null): string {
  return value ? new Date(value).toLocaleString(undefined, DATE_TIME) : "—";
}

/** The first 8 characters of an id, as shown next to a copy button. */
export function shortId(id: string): string {
  return id.slice(0, 8);
}

export const STEP_LABELS: Record<string, string> = {
  requested: "Requested",
  invoiced: "Invoiced",
  paid: "Paid",
  in_progress: "In progress",
  delivered: "Delivered",
  accepted: "Accepted",
  paid_out: "Agent paid",
  cancelled: "Cancelled",
  expired: "Expired",
  failed: "Failed",
  disputed: "Disputed",
  resolved: "Resolved",
};

/** A job's name: its action's label, else the command. */
export function jobTitle(job: {
  actionLabel?: string | null;
  action?: string | null;
  seq?: number;
}) {
  return job.actionLabel || job.action || `Job #${job.seq ?? ""}`;
}

/** Seconds as "1h 05m", "4m 09s", "12s". */
export function formatSeconds(total: number | null | undefined): string {
  if (total === null || total === undefined) return "—";
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h) return `${h}h ${String(m).padStart(2, "0")}m`;
  if (m) return `${m}m ${String(s).padStart(2, "0")}s`;
  return `${s}s`;
}

/** The page number from the URL, at least 1. */
export function pageFrom(params: URLSearchParams): number {
  const page = Number(params.get("page") ?? "1");
  return Number.isFinite(page) && page >= 1 ? Math.floor(page) : 1;
}
