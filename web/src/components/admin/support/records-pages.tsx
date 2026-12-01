"use client";

import { useState } from "react";

import { Money, StatusBadge, Timeline, toast } from "@/components/kit";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useAdminMutation, useAdminQuery } from "@/lib/admin/client";
import { can } from "@/lib/admin/nav";
import { useAdminSession } from "@/lib/admin/session";
import type { Json } from "@/lib/admin/types";
import type { components } from "@/lib/api/schema";

import {
  AdminPage,
  BaseAmount,
  DataTable,
  DateTime,
  JsonView,
  KV,
  Loaded,
  Panel,
  ReasonDialog,
  RecordLink,
  Select,
  useParam,
  useSimplePaging,
} from "../kit";
import { InvoicesTable, SessionsTable, TransfersTable, str } from "../records";
import { type TranscriptMessage, Transcript } from "../transcript";

type JobAdmin = components["schemas"]["JobAdminRead"];

const SESSION_PHASES = ["", "STARTED", "CONNECTED", "IN_JOB", "CLOSED"];
const JOB_STATUSES = [
  "",
  "CREATED",
  "AWAITING_PAYMENT",
  "IN_PROGRESS",
  "DELIVERED",
  "ACCEPTED",
  "SETTLED",
  "DISPUTED",
  "RESOLVED",
  "CANCELLED",
  "FAILED",
  "EXPIRED",
];
const INVOICE_STATUSES = [
  "",
  "PENDING",
  "PARTIALLY_PAID",
  "PAID",
  "RELEASING",
  "DISBURSED",
  "EXPIRED",
  "CANCELLED",
  "REFUNDING",
  "REFUNDED",
  "REFUND_HELD",
  "REFUND_UNCLAIMED",
];

const options = (values: string[]) => values.map((v) => ({ value: v, label: v || "Any" }));

// ── Sessions ──────────────────────────────────────────────────────────────────

export function SessionsList() {
  const [phase, setPhase] = useParam("phase");
  const [userId] = useParam("userId");
  const [agentId] = useParam("agentId");
  const { limit, offset, pager } = useSimplePaging(50);
  const sessions = useAdminQuery<Json[]>("/admin/sessions", {
    phase,
    userId,
    agentId,
    limit,
    offset,
  });
  return (
    <AdminPage
      title="Sessions"
      description="Conversations between users and agents, newest first."
      actions={
        <Select label="Phase" value={phase} onChange={setPhase} options={options(SESSION_PHASES)} />
      }
    >
      <Loaded query={sessions}>
        {(rows) => (
          <>
            <SessionsTable rows={rows} />
            {pager(rows.length)}
          </>
        )}
      </Loaded>
    </AdminPage>
  );
}

type SessionDetail = Json & { jobs: Json[]; transcript: TranscriptMessage[] };

export function SessionDetailPage({ sessionId }: { sessionId: string }) {
  const role = useAdminSession((s) => s.admin?.role);
  const session = useAdminQuery<SessionDetail>(`/admin/sessions/${sessionId}`);
  const close = useAdminMutation<string>(
    "POST",
    `/admin/sessions/${sessionId}/close`,
    (reason) => ({ reason })
  );
  const [closing, setClosing] = useState(false);
  return (
    <Loaded query={session} skeleton="h-96">
      {(s) => (
        <AdminPage
          title={
            <span className="flex items-center gap-2">
              Session {sessionId.slice(0, 8)}{" "}
              <StatusBadge kind="session" status={str(s, "phase")} />
            </span>
          }
          description={`Started ${new Date(str(s, "createdAt")).toLocaleString()} via ${str(s, "createdVia")}`}
          actions={
            can(role, "session.close") && str(s, "phase") !== "CLOSED" ? (
              <Button variant="outline" onClick={() => setClosing(true)}>
                Close session
              </Button>
            ) : null
          }
        >
          <div className="grid gap-3 lg:grid-cols-[2fr_1fr]">
            <Panel title="Transcript">
              <Transcript messages={s.transcript} />
            </Panel>
            <div className="space-y-3">
              <Panel title="Session">
                <KV
                  items={[
                    ["User", <RecordLink key="u" kind="user" id={str(s, "userId")} />],
                    ["Agent", <RecordLink key="a" kind="agent" id={str(s, "agentId")} />],
                    ["Payment chain", str(s, "paymentChain") || "—"],
                    ["First prompt", str(s, "initialPrompt") || "—"],
                    ["Closed", <DateTime key="c" value={str(s, "closedAt") || null} />],
                    ["Close reason", str(s, "closeReason") || "—"],
                  ]}
                />
              </Panel>
              <Panel title="Jobs">
                <DataTable
                  caption="Jobs"
                  rows={s.jobs}
                  rowKey={(j) => str(j, "jobId")}
                  rowHref={(j) => `/admin/jobs/${str(j, "jobId")}`}
                  empty="No jobs."
                  columns={[
                    { header: "Job", cell: (j) => `#${str(j, "seq")} ${str(j, "action")}` },
                    {
                      header: "Status",
                      cell: (j) => <StatusBadge kind="job" status={str(j, "status")} />,
                    },
                  ]}
                />
              </Panel>
            </div>
          </div>
          <ReasonDialog
            open={closing}
            onOpenChange={setClosing}
            title="Close this session?"
            description="Its open job ends; no money moves here. The user is told why."
            confirmLabel="Close session"
            destructive
            label="Reason (the user sees it)"
            onConfirm={async (reason) => {
              await close.mutateAsync(reason);
              toast.success("Session closed");
            }}
          />
        </AdminPage>
      )}
    </Loaded>
  );
}

// ── Jobs ──────────────────────────────────────────────────────────────────────

export function JobsList() {
  const [status, setStatus] = useParam("status");
  const [buyerId] = useParam("buyerId");
  const [agentId] = useParam("agentId");
  const { limit, offset, pager } = useSimplePaging(50);
  const jobs = useAdminQuery<JobAdmin[]>("/admin/jobs", {
    status,
    buyerId,
    agentId,
    limit,
    offset,
  });
  return (
    <AdminPage
      title="Jobs"
      description="Every job, newest first."
      actions={
        <Select
          label="Status"
          value={status}
          onChange={setStatus}
          options={options(JOB_STATUSES)}
        />
      }
    >
      <Loaded query={jobs}>
        {(rows) => (
          <>
            <DataTable
              caption="Jobs"
              rows={rows}
              rowKey={(j) => j.id}
              rowHref={(j) => `/admin/jobs/${j.id}`}
              empty="No jobs match."
              columns={[
                { header: "Job", cell: (j) => `${j.id.slice(0, 8)} #${j.seq}` },
                { header: "Status", cell: (j) => <StatusBadge kind="job" status={j.status} /> },
                { header: "Amount", cell: (j) => (j.amountUsdc ? `${j.amountUsdc} USDC` : "—") },
                { header: "Buyer", cell: (j) => <RecordLink kind="user" id={j.buyerId} /> },
                { header: "Agent", cell: (j) => <RecordLink kind="agent" id={j.agentId} /> },
                { header: "Created", cell: (j) => <DateTime value={j.createdAt} /> },
              ]}
            />
            {pager(rows.length)}
          </>
        )}
      </Loaded>
    </AdminPage>
  );
}

type JobDetail = Json & {
  timeline: { step: string; at: string | null; state: string }[];
  invoices: Json[];
  transfers: Json[];
  ledger: Json[];
  disputes: Json[];
  messages: TranscriptMessage[];
};

export function JobDetailPage({ jobId }: { jobId: string }) {
  const job = useAdminQuery<JobDetail>(`/admin/jobs/${jobId}`);
  return (
    <Loaded query={job} skeleton="h-96">
      {(j) => (
        <AdminPage
          title={
            <span className="flex items-center gap-2">
              Job #{str(j, "seq")} <code>{str(j, "action")}</code>{" "}
              <StatusBadge kind="job" status={str(j, "status")} />
            </span>
          }
          description={jobId}
        >
          <div className="grid gap-3 lg:grid-cols-3">
            <Panel title="Job">
              <KV
                items={[
                  ["Buyer", <RecordLink key="b" kind="user" id={str(j, "buyerId")} />],
                  ["Agent", <RecordLink key="a" kind="agent" id={str(j, "agentId")} />],
                  ["Session", <RecordLink key="s" kind="session" id={str(j, "sessionId")} />],
                  ["Created", <DateTime key="c" value={str(j, "createdAt")} />],
                  ["Delivered", <DateTime key="d" value={str(j, "deliveredAt") || null} />],
                  ["Failure", str(j, "failureReason") || "—"],
                  ["Cancel", str(j, "cancelReason") || "—"],
                ]}
              />
              <h3 className="mt-3 mb-1 font-semibold">Arguments</h3>
              <JsonView value={j.arguments} />
              <h3 className="mt-3 mb-1 font-semibold">Deliverable</h3>
              <JsonView value={j.deliverable} />
            </Panel>
            <Panel title="Timeline">
              <Timeline
                items={j.timeline.map((t) => ({
                  id: t.step,
                  title: t.step.replaceAll("_", " "),
                  description: t.state === "done" ? undefined : t.state,
                  time: t.at ? new Date(t.at).toLocaleString() : undefined,
                  tone:
                    t.state === "done" ? "success" : t.state === "current" ? "warning" : "muted",
                }))}
              />
            </Panel>
            <Panel title="Disputes">
              <DataTable
                caption="Disputes"
                rows={j.disputes}
                rowKey={(d) => str(d, "id")}
                rowHref={(d) => `/admin/disputes/${str(d, "id")}`}
                empty="No disputes."
                columns={[
                  { header: "Dispute", cell: (d) => str(d, "id").slice(0, 8) },
                  {
                    header: "Status",
                    cell: (d) => <StatusBadge kind="dispute" status={str(d, "status")} />,
                  },
                ]}
              />
            </Panel>
          </div>
          <Panel title="Invoices">
            <InvoicesTable rows={j.invoices} />
          </Panel>
          <Panel title="Transfers">
            <TransfersTable rows={j.transfers} />
          </Panel>
          <Panel title="Ledger">
            <LedgerTable rows={j.ledger} />
          </Panel>
          <Panel title="Transcript">
            <Transcript messages={j.messages} />
          </Panel>
        </AdminPage>
      )}
    </Loaded>
  );
}

export function LedgerTable({ rows }: { rows: Json[] }) {
  return (
    <DataTable
      caption="Ledger transactions"
      rows={rows}
      rowKey={(t) => str(t, "id")}
      empty="No ledger transactions."
      columns={[
        { header: "Type", cell: (t) => <code>{str(t, "type")}</code> },
        { header: "Status", cell: (t) => str(t, "status") },
        {
          header: "Entries",
          cell: (t) => (
            <ul className="space-y-0.5">
              {((t.entries as Json[]) ?? []).map((e, i) => (
                <li key={i} className="flex gap-2">
                  <code className="max-w-56 truncate">
                    {str(e, "address")}
                    {str(e, "subRef") ? `:${str(e, "subRef")}` : ""}
                  </code>
                  <BaseAmount base={str(e, "amountBase")} token={str(t, "token")} />
                </li>
              ))}
            </ul>
          ),
        },
        {
          header: "Tx",
          cell: (t) =>
            str(t, "explorerUrl") ? (
              <a
                href={str(t, "explorerUrl")}
                target="_blank"
                rel="noreferrer"
                className="text-primary hover:underline"
              >
                view
              </a>
            ) : (
              "—"
            ),
        },
        { header: "When", cell: (t) => <DateTime value={str(t, "createdAt")} /> },
      ]}
    />
  );
}

// ── Invoices ──────────────────────────────────────────────────────────────────

export function InvoicesList() {
  const [status, setStatus] = useParam("status");
  const [chain, setChain] = useParam("chain");
  const [q, setQ] = useParam("q");
  const { limit, offset, pager } = useSimplePaging(50);
  const invoices = useAdminQuery<Json[]>("/admin/invoices", { status, chain, q, limit, offset });
  return (
    <AdminPage title="Invoices" description="Every invoice, newest first.">
      <div className="flex flex-wrap items-end gap-2">
        <div className="space-y-1">
          <Label htmlFor="invoice-q">Invoice id or tx hash</Label>
          <Input
            id="invoice-q"
            defaultValue={q}
            className="h-8 w-72"
            onKeyDown={(e) => e.key === "Enter" && setQ(e.currentTarget.value.trim())}
          />
        </div>
        <Select
          label="Status"
          value={status}
          onChange={setStatus}
          options={options(INVOICE_STATUSES)}
        />
        <Select
          label="Chain"
          value={chain}
          onChange={setChain}
          options={options(["", "ARC", "SOLANA", "STELLAR"])}
        />
      </div>
      <Loaded query={invoices}>
        {(rows) => (
          <>
            <InvoicesTable rows={rows} empty="No invoices match." />
            {pager(rows.length)}
          </>
        )}
      </Loaded>
    </AdminPage>
  );
}

export function InvoiceDetailPage({ invoiceId }: { invoiceId: string }) {
  const invoice = useAdminQuery<Json & { items: Json[]; deposits?: Json[]; ledger: Json[] }>(
    `/admin/invoices/${invoiceId}`
  );
  return (
    <Loaded query={invoice} skeleton="h-96">
      {(i) => (
        <AdminPage
          title={
            <span className="flex items-center gap-2">
              <Money amount={str(i, "total")} token={str(i, "token")} chain={str(i, "chain")} />
              <StatusBadge kind="invoice" status={str(i, "status")} />
            </span>
          }
          description={invoiceId}
        >
          <div className="grid gap-3 lg:grid-cols-2">
            <Panel title="Invoice">
              <KV
                items={[
                  ["Job", <RecordLink key="j" kind="job" id={str(i, "jobId")} />],
                  ["Session", <RecordLink key="s" kind="session" id={str(i, "sessionId")} />],
                  ["Agent", <RecordLink key="a" kind="agent" id={str(i, "agentId")} />],
                  ["Received", `${str(i, "received")} ${str(i, "token")}`],
                  ["Platform fee", str(i, "platformFee")],
                  ["Network fee", str(i, "networkFee")],
                  [
                    "Deposit address",
                    <code key="d" className="break-all">
                      {((i.depositTarget as Json | null)?.address as string) ?? "—"}
                    </code>,
                  ],
                  ["Refund address", str(i, "refundAddress") || "—"],
                  ["Expires", <DateTime key="e" value={str(i, "expiresAt") || null} />],
                  ["Paid", <DateTime key="p" value={str(i, "paidAt") || null} />],
                ]}
              />
            </Panel>
            <Panel title="Items">
              <DataTable
                caption="Items"
                rows={i.items}
                rowKey={(it) => `${str(it, "kind")}${str(it, "amount")}`}
                columns={[
                  { header: "Kind", cell: (it) => str(it, "kind") },
                  { header: "Amount", cell: (it) => str(it, "amount") },
                  { header: "Fee", cell: (it) => str(it, "platformFee") },
                  { header: "Release", cell: (it) => str(it, "releasePolicy") },
                ]}
              />
            </Panel>
          </div>
          <Panel title="Deposits">
            <DataTable
              caption="Deposits"
              rows={(i.deposits as Json[] | undefined) ?? []}
              rowKey={(d) => str(d, "id")}
              empty="No deposits."
              columns={[
                { header: "Amount", cell: (d) => str(d, "amount") || str(d, "amountBase") },
                {
                  header: "Match",
                  cell: (d) => <StatusBadge kind="deposit" status={str(d, "matchStatus")} />,
                },
                {
                  header: "From",
                  cell: (d) => <code className="break-all">{str(d, "fromAddress")}</code>,
                },
                {
                  header: "Tx",
                  cell: (d) => <code className="break-all">{str(d, "txHash")}</code>,
                },
                { header: "When", cell: (d) => <DateTime value={str(d, "blockTime") || null} /> },
              ]}
            />
          </Panel>
          <Panel title="Ledger">
            <LedgerTable rows={i.ledger} />
          </Panel>
        </AdminPage>
      )}
    </Loaded>
  );
}
