import type { SearchHit } from "./types";

/** Where each kind of record lives in the console. */
export function recordHref(kind: SearchHit["kind"] | "admin", id: string): string {
  switch (kind) {
    case "user":
      return `/admin/users/${id}`;
    case "agent":
      return `/admin/agents/${id}`;
    case "session":
      return `/admin/sessions/${id}`;
    case "job":
      return `/admin/jobs/${id}`;
    case "invoice":
      return `/admin/invoices/${id}`;
    case "transfer":
      return `/admin/money/transfers?id=${id}`;
    case "deposit":
      return `/admin/money/deposits?id=${id}`;
    case "dispute":
      return `/admin/disputes/${id}`;
    case "approval":
      return `/admin/money/approvals?id=${id}`;
    case "admin":
      return `/admin/admins`;
  }
}

/** The audit log's target types, as record links where the console has a page. */
export function auditTargetHref(targetType: string, targetId: string | null): string | null {
  if (!targetId) return null;
  const kinds: Record<string, SearchHit["kind"] | "admin"> = {
    user: "user",
    agent: "agent",
    session: "session",
    job: "job",
    invoice: "invoice",
    transfer: "transfer",
    deposit: "deposit",
    dispute: "dispute",
    approval: "approval",
    admin: "admin",
  };
  const kind = kinds[targetType];
  return kind ? recordHref(kind, targetId) : null;
}

export function shortId(id: string | null | undefined): string {
  return id ? id.slice(0, 8) : "—";
}
