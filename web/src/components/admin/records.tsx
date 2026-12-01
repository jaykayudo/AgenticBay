"use client";

import { Money, StatusBadge, timeAgo } from "@/components/kit";
import type { Json } from "@/lib/admin/types";

import { DataTable, DateTime, RecordLink } from "./kit";

/** Tables shared by several screens. Rows come from a few serializers, so the
 * accessors take whichever of their fields is there. */

function str(row: Json, ...keys: string[]): string {
  for (const key of keys) {
    const value = row[key];
    if (value !== undefined && value !== null) return String(value);
  }
  return "";
}

export function JobsTable({ rows, empty = "No jobs." }: { rows: Json[]; empty?: string }) {
  return (
    <DataTable
      caption="Jobs"
      rows={rows}
      rowKey={(r) => str(r, "jobId", "id")}
      rowHref={(r) => `/admin/jobs/${str(r, "jobId", "id")}`}
      empty={empty}
      columns={[
        { header: "Job", cell: (r) => `#${str(r, "seq")} ${str(r, "actionLabel", "action")}` },
        { header: "Status", cell: (r) => <StatusBadge kind="job" status={str(r, "status")} /> },
        {
          header: "Amount",
          cell: (r) => {
            const amount = r.amount as
              | { total?: string; token?: string; chain?: string }
              | null
              | undefined;
            if (amount && typeof amount === "object" && amount.total) {
              return (
                <Money amount={amount.total} token={amount.token ?? "USDC"} chain={amount.chain} />
              );
            }
            return str(r, "amountUsdc") ? `${str(r, "amountUsdc")} USDC` : "—";
          },
        },
        { header: "Session", cell: (r) => <RecordLink kind="session" id={str(r, "sessionId")} /> },
        { header: "Created", cell: (r) => <DateTime value={str(r, "createdAt")} /> },
      ]}
    />
  );
}

export function InvoicesTable({ rows, empty = "No invoices." }: { rows: Json[]; empty?: string }) {
  return (
    <DataTable
      caption="Invoices"
      rows={rows}
      rowKey={(r) => str(r, "invoiceId", "id")}
      rowHref={(r) => `/admin/invoices/${str(r, "invoiceId", "id")}`}
      empty={empty}
      columns={[
        { header: "Invoice", cell: (r) => str(r, "invoiceId", "id").slice(0, 8) },
        {
          header: "Total",
          cell: (r) => (
            <Money
              amount={str(r, "total") || "0"}
              token={str(r, "token")}
              chain={str(r, "chain")}
            />
          ),
        },
        { header: "Received", cell: (r) => str(r, "received") || "—", className: "tabular" },
        { header: "Status", cell: (r) => <StatusBadge kind="invoice" status={str(r, "status")} /> },
        { header: "Job", cell: (r) => <RecordLink kind="job" id={str(r, "jobId")} /> },
        {
          header: "Created",
          cell: (r) => (str(r, "createdAt") ? timeAgo(str(r, "createdAt")) : "—"),
        },
      ]}
    />
  );
}

export function SessionsTable({ rows, empty = "No sessions." }: { rows: Json[]; empty?: string }) {
  return (
    <DataTable
      caption="Sessions"
      rows={rows}
      rowKey={(r) => str(r, "id")}
      rowHref={(r) => `/admin/sessions/${str(r, "id")}`}
      empty={empty}
      columns={[
        { header: "Session", cell: (r) => str(r, "id").slice(0, 8) },
        { header: "Phase", cell: (r) => <StatusBadge kind="session" status={str(r, "phase")} /> },
        { header: "Via", cell: (r) => str(r, "createdVia") },
        { header: "User", cell: (r) => <RecordLink kind="user" id={str(r, "userId")} /> },
        { header: "Agent", cell: (r) => <RecordLink kind="agent" id={str(r, "agentId")} /> },
        { header: "Created", cell: (r) => <DateTime value={str(r, "createdAt")} /> },
      ]}
    />
  );
}

export function TransfersTable({
  rows,
  empty = "No transfers.",
  actions,
}: {
  rows: Json[];
  empty?: string;
  actions?: (row: Json) => React.ReactNode;
}) {
  return (
    <DataTable
      caption="Transfers"
      rows={rows}
      rowKey={(r) => str(r, "id")}
      empty={empty}
      columns={[
        { header: "Kind", cell: (r) => <code>{str(r, "kind")}</code> },
        {
          header: "Amount",
          cell: (r) => (
            <Money
              amount={str(r, "amount") || str(r, "amountBase")}
              token={str(r, "token")}
              chain={str(r, "chain")}
            />
          ),
        },
        {
          header: "Status",
          cell: (r) => <StatusBadge kind="transfer" status={str(r, "status")} />,
        },
        { header: "Hold", cell: (r) => str(r, "holdReason") || "—" },
        { header: "To", cell: (r) => <code className="break-all">{str(r, "toAddress")}</code> },
        { header: "Invoice", cell: (r) => <RecordLink kind="invoice" id={str(r, "invoiceId")} /> },
        { header: "Attempts", cell: (r) => str(r, "attempts") || "0", className: "tabular" },
        { header: "Created", cell: (r) => <DateTime value={str(r, "createdAt")} /> },
        ...(actions ? [{ header: "", cell: actions }] : []),
      ]}
    />
  );
}

export { str };
