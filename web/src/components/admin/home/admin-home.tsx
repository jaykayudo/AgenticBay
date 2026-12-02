"use client";

import Link from "next/link";

import { timeAgo } from "@/components/kit";
import { useAdminQuery } from "@/lib/admin/client";
import { auditTargetHref } from "@/lib/admin/links";
import { can } from "@/lib/admin/nav";
import { useAdminSession } from "@/lib/admin/session";

import {
  AdminPage,
  BaseAmount,
  DataTable,
  DateTime,
  Loaded,
  Muted,
  Panel,
  QueueCounter,
} from "../kit";

export type AuditEntry = {
  id: string;
  adminId: string | null;
  via: string;
  action: string;
  targetType: string;
  targetId: string | null;
  before: Record<string, unknown> | null;
  after: Record<string, unknown> | null;
  ip: string | null;
  createdAt: string;
};

type FeeRow = {
  chain: string;
  token: string;
  fees: { availableBase: Record<string, string>; unclaimedRefundsBase: string };
  gas: { token: string; polledBase: string };
  last30Days: { platformFeeBase: string; networkFeeBase: string };
};

type Dashboard = {
  money: {
    computedAt: string;
    volume: { chain: string; "24h": string; "7d": string; "30d": string }[];
    fees: FeeRow[];
  };
  escrow: { chain: string; token: string; amount: string; invoices: number }[];
  operations: {
    activeJobs: number;
    openDisputes: number;
    oldestDisputeOpenedAt: string | null;
    stuckInvoices: number;
    orphanDeposits: number;
    approvalsAwaiting: number;
    failedTransfers: number;
    heldPayouts: number;
    heldRefunds: number;
    refundsDueSoon: number;
    pendingAgents: number;
    pendingTierReviews: number;
    outboxFailures: number;
    unhealthyAgents: number;
    drift: number;
    staleIndexers: number;
    indexers: { name: string; chain: string; lastHeartbeat: string | null; stale: boolean }[];
    taskFailures24h: { task: string; count: number; lastAt: string }[];
  };
};

/** Home: every queue links to where it's resolved (D-109), then money and platform health. */
export function AdminHome() {
  const role = useAdminSession((s) => s.admin?.role);
  const dashboard = useAdminQuery<Dashboard>("/admin/dashboard");
  const audit = useAdminQuery<AuditEntry[]>("/admin/audit-log", { limit: 10 });
  const money = can(role, "money.write");

  return (
    <AdminPage title="Overview" description="What needs attention, and how the platform is doing.">
      <Loaded query={dashboard} skeleton="h-64">
        {(d) => {
          const o = d.operations;
          return (
            <>
              <section
                aria-label="Queues"
                className="grid grid-cols-2 gap-2 sm:grid-cols-3 xl:grid-cols-6"
              >
                <QueueCounter
                  label="Agents to review"
                  count={o.pendingAgents}
                  href="/admin/review"
                  tone="info"
                />
                <QueueCounter
                  label="Tier reviews"
                  count={o.pendingTierReviews}
                  href="/admin/tier-reviews"
                  tone="info"
                />
                <QueueCounter
                  label="Open disputes"
                  count={o.openDisputes}
                  href="/admin/disputes"
                  hint={
                    o.oldestDisputeOpenedAt
                      ? `Oldest ${timeAgo(o.oldestDisputeOpenedAt)}`
                      : undefined
                  }
                />
                {money ? (
                  <>
                    <QueueCounter
                      label="Orphan deposits"
                      count={o.orphanDeposits}
                      href="/admin/money/deposits"
                    />
                    <QueueCounter
                      label="Approvals for you"
                      count={o.approvalsAwaiting}
                      href="/admin/money/approvals"
                      tone="info"
                    />
                    <QueueCounter
                      label="Failed transfers"
                      count={o.failedTransfers}
                      href="/admin/money/transfers?status=FAILED"
                      tone="danger"
                    />
                    <QueueCounter
                      label="Held payouts"
                      count={o.heldPayouts}
                      href="/admin/money/transfers?status=HELD"
                    />
                    <QueueCounter
                      label="Held refunds"
                      count={o.heldRefunds}
                      href="/admin/money/refunds"
                      hint={o.refundsDueSoon ? `${o.refundsDueSoon} due within a day` : undefined}
                    />
                  </>
                ) : null}
                <QueueCounter
                  label="Stuck invoices"
                  count={o.stuckInvoices}
                  href="/admin/invoices?status=RELEASING"
                  tone="danger"
                  hint="Releasing over 30 min"
                />
                <QueueCounter
                  label="Outbox failures"
                  count={o.outboxFailures}
                  href="/admin/platform/outbox"
                  tone="danger"
                />
                <QueueCounter
                  label="Unhealthy agents"
                  count={o.unhealthyAgents}
                  href="/admin/agents?unhealthy=1"
                />
                <QueueCounter
                  label="Active jobs"
                  count={o.activeJobs}
                  href="/admin/jobs"
                  tone="info"
                />
              </section>

              <div className="grid gap-3 lg:grid-cols-2">
                <Panel
                  title="Money health"
                  actions={<Muted>Totals as of {timeAgo(d.money.computedAt)}</Muted>}
                >
                  <div className="space-y-3">
                    <DataTable
                      caption="Volume per chain"
                      rows={d.money.volume}
                      rowKey={(r) => r.chain}
                      empty="No paid volume in the last 30 days."
                      columns={[
                        { header: "Chain", cell: (r) => r.chain },
                        { header: "24 h", cell: (r) => r["24h"], className: "tabular text-right" },
                        { header: "7 days", cell: (r) => r["7d"], className: "tabular text-right" },
                        {
                          header: "30 days",
                          cell: (r) => r["30d"],
                          className: "tabular text-right",
                        },
                      ]}
                    />
                    <DataTable
                      caption="Escrow held"
                      rows={d.escrow}
                      rowKey={(r) => `${r.chain}${r.token}`}
                      empty="Nothing in escrow."
                      columns={[
                        { header: "In escrow", cell: (r) => r.chain },
                        {
                          header: "Amount",
                          cell: (r) => `${r.amount} ${r.token}`,
                          className: "tabular text-right",
                        },
                        {
                          header: "Invoices",
                          cell: (r) => r.invoices,
                          className: "tabular text-right",
                        },
                      ]}
                    />
                    {money ? (
                      <DataTable
                        caption="Fees and gas"
                        rows={d.money.fees}
                        rowKey={(r) => r.chain}
                        columns={[
                          { header: "Fees and gas", cell: (r) => r.chain },
                          {
                            header: "Platform fees",
                            cell: (r) => (
                              <BaseAmount
                                base={r.fees.availableBase.platform_fee ?? "0"}
                                token={r.token}
                              />
                            ),
                            className: "text-right",
                          },
                          {
                            header: "Gas wallet",
                            cell: (r) => <BaseAmount base={r.gas.polledBase} token={r.gas.token} />,
                            className: "text-right",
                          },
                        ]}
                      />
                    ) : null}
                    <p className={o.drift ? "text-status-danger" : "text-muted-foreground"}>
                      {o.drift
                        ? `${o.drift} wallet${o.drift === 1 ? "" : "s"} where the ledger and the chain disagree.`
                        : "Ledger and chain balances agree."}{" "}
                      {money ? (
                        <Link
                          href="/admin/money/wallets?tab=reconciliation"
                          className="text-primary underline"
                        >
                          Reconciliation
                        </Link>
                      ) : null}
                    </p>
                  </div>
                </Panel>

                <Panel title="Platform health">
                  <div className="space-y-3">
                    <DataTable
                      caption="Indexers"
                      rows={o.indexers}
                      rowKey={(r) => r.name}
                      columns={[
                        { header: "Indexer", cell: (r) => r.name },
                        {
                          header: "Last heartbeat",
                          cell: (r) => (r.lastHeartbeat ? timeAgo(r.lastHeartbeat) : "never"),
                        },
                        {
                          header: "State",
                          cell: (r) =>
                            r.stale ? (
                              <span className="text-status-danger">Stale</span>
                            ) : (
                              <span className="text-status-success">OK</span>
                            ),
                        },
                      ]}
                    />
                    <DataTable
                      caption="Task failures in the last 24 hours"
                      rows={o.taskFailures24h}
                      rowKey={(r) => r.task}
                      empty="No task failed in the last 24 hours."
                      columns={[
                        {
                          header: "Failed task (24 h)",
                          cell: (r) => (
                            <Link
                              href={`/admin/platform/tasks?status=FAILED&task=${encodeURIComponent(r.task)}`}
                              className="text-primary hover:underline"
                            >
                              {r.task}
                            </Link>
                          ),
                        },
                        {
                          header: "Failures",
                          cell: (r) => r.count,
                          className: "tabular text-right",
                        },
                        { header: "Last", cell: (r) => timeAgo(r.lastAt) },
                      ]}
                    />
                  </div>
                </Panel>
              </div>
            </>
          );
        }}
      </Loaded>

      <Panel
        title="Recent admin activity"
        actions={
          <Link href="/admin/platform/audit" className="text-primary hover:underline">
            Audit log
          </Link>
        }
      >
        <Loaded query={audit} skeleton="h-24">
          {(rows) => (
            <DataTable
              caption="Recent admin activity"
              rows={rows}
              rowKey={(r) => r.id}
              empty="No admin actions yet."
              columns={[
                { header: "When", cell: (r) => <DateTime value={r.createdAt} /> },
                { header: "Action", cell: (r) => <code>{r.action}</code> },
                {
                  header: "Target",
                  cell: (r) => {
                    const href = auditTargetHref(r.targetType, r.targetId);
                    const text = `${r.targetType} ${r.targetId?.slice(0, 8) ?? ""}`;
                    return href ? (
                      <Link href={href} className="text-primary hover:underline">
                        {text}
                      </Link>
                    ) : (
                      text
                    );
                  },
                },
                { header: "Via", cell: (r) => r.via },
              ]}
            />
          )}
        </Loaded>
      </Panel>
    </AdminPage>
  );
}
