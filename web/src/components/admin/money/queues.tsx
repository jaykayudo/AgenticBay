"use client";

import { useState } from "react";

import { StatusBadge, timeAgo, toast } from "@/components/kit";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useAdminMutation, useAdminQuery } from "@/lib/admin/client";
import { useAdminSession } from "@/lib/admin/session";
import type { Json } from "@/lib/admin/types";
import { errorMessage } from "@/lib/api/errors";

import {
  AdminPage,
  BaseAmount,
  DataTable,
  DateTime,
  KV,
  Loaded,
  Panel,
  ReasonDialog,
  RecordLink,
  Select,
  UrlTabs,
  useParam,
  useSimplePaging,
  useTab,
} from "../kit";
import { TransfersTable, str } from "../records";

// ── Deposits ──────────────────────────────────────────────────────────────────

/** Orphan and late deposits: attach each to its invoice, or resolve it with a note. */
export function DepositsQueue() {
  const [resolved, setResolved] = useParam("resolved");
  const [focus] = useParam("id");
  const deposits = useAdminQuery<Json[]>("/admin/deposits", { resolved: resolved === "1" });
  const [selected, setSelected] = useState<string | null>(null);
  const current = selected ?? focus ?? null;
  return (
    <AdminPage
      title="Deposits"
      description="Money that arrived without a matching invoice (orphan) or after it closed (late)."
      actions={
        <Select
          label="Show"
          value={resolved || "0"}
          onChange={(v) => setResolved(v === "1" ? "1" : "")}
          options={[
            { value: "0", label: "Needs action" },
            { value: "1", label: "Resolved" },
          ]}
        />
      }
    >
      <Loaded query={deposits}>
        {(rows) => (
          <div className="grid gap-3 lg:grid-cols-[3fr_2fr]">
            <DataTable
              caption="Deposits"
              rows={rows}
              rowKey={(d) => str(d, "id")}
              empty="No deposits waiting."
              columns={[
                {
                  header: "Deposit",
                  cell: (d) => (
                    <button
                      type="button"
                      className="font-medium text-primary hover:underline"
                      onClick={() => setSelected(str(d, "id"))}
                    >
                      {str(d, "id").slice(0, 8)}
                    </button>
                  ),
                },
                {
                  header: "Match",
                  cell: (d) => <StatusBadge kind="deposit" status={str(d, "matchStatus")} />,
                },
                {
                  header: "Amount",
                  cell: (d) => <BaseAmount base={str(d, "amountBase")} token={str(d, "token")} />,
                },
                { header: "Chain", cell: (d) => str(d, "chain") },
                {
                  header: "To",
                  cell: (d) => <code className="break-all">{str(d, "toAddress")}</code>,
                },
                {
                  header: "When",
                  cell: (d) => (str(d, "blockTime") ? timeAgo(str(d, "blockTime")) : "—"),
                },
              ]}
            />
            {current ? (
              <DepositPanel
                deposit={rows.find((d) => str(d, "id") === current) ?? null}
                depositId={current}
              />
            ) : (
              <p className="rounded-lg border border-dashed p-4 text-muted-foreground">
                Pick a deposit to attach or resolve it.
              </p>
            )}
          </div>
        )}
      </Loaded>
    </AdminPage>
  );
}

function DepositPanel({ deposit, depositId }: { deposit: Json | null; depositId: string }) {
  const candidates = useAdminQuery<Json[]>(
    deposit && str(deposit, "matchStatus") === "ORPHAN"
      ? `/admin/deposits/${depositId}/candidates`
      : null
  );
  const attach = useAdminMutation<{ invoiceId: string; note: string }>(
    "POST",
    `/admin/deposits/${depositId}/attach`
  );
  const resolve = useAdminMutation<string>(
    "POST",
    `/admin/deposits/${depositId}/resolve`,
    (note) => ({ note })
  );
  const [target, setTarget] = useState<string | null>(null);
  const [resolving, setResolving] = useState(false);
  if (!deposit)
    return <p className="text-muted-foreground">This deposit isn&apos;t in the list any more.</p>;
  const orphan = str(deposit, "matchStatus") === "ORPHAN";
  return (
    <Panel
      title={`Deposit ${depositId.slice(0, 8)}`}
      actions={
        !deposit.resolvedAt ? (
          <Button size="sm" variant="outline" onClick={() => setResolving(true)}>
            Resolve…
          </Button>
        ) : null
      }
    >
      <KV
        items={[
          [
            "Amount",
            <BaseAmount key="a" base={str(deposit, "amountBase")} token={str(deposit, "token")} />,
          ],
          ["Chain", str(deposit, "chain")],
          [
            "From",
            <code key="f" className="break-all">
              {str(deposit, "fromAddress")}
            </code>,
          ],
          [
            "To",
            <code key="t" className="break-all">
              {str(deposit, "toAddress")}
            </code>,
          ],
          [
            "Tx",
            <code key="x" className="break-all">
              {str(deposit, "txHash")}
            </code>,
          ],
          ["Resolution", str(deposit, "resolutionNote") || "—"],
        ]}
      />
      {orphan && !deposit.resolvedAt ? (
        <div className="mt-3 space-y-1">
          <h3 className="font-semibold">Invoices paid to this address</h3>
          <Loaded query={candidates} skeleton="h-20">
            {(rows) => (
              <DataTable
                caption="Candidate invoices"
                rows={rows}
                rowKey={(i) => str(i, "invoiceId")}
                empty="No invoice uses this address: resolve it instead."
                columns={[
                  {
                    header: "Invoice",
                    cell: (i) => <RecordLink kind="invoice" id={str(i, "invoiceId")} />,
                  },
                  {
                    header: "Outstanding",
                    cell: (i) => (
                      <BaseAmount base={str(i, "outstandingBase")} token={str(i, "token")} />
                    ),
                  },
                  {
                    header: "Status",
                    cell: (i) => <StatusBadge kind="invoice" status={str(i, "status")} />,
                  },
                  {
                    header: "Match",
                    cell: (i) =>
                      i.exactAmount ? (
                        <span className="text-status-success">Exact amount</span>
                      ) : (
                        "—"
                      ),
                  },
                  {
                    header: "",
                    cell: (i) => (
                      <Button size="sm" onClick={() => setTarget(str(i, "invoiceId"))}>
                        Attach
                      </Button>
                    ),
                  },
                ]}
              />
            )}
          </Loaded>
        </div>
      ) : null}
      <ReasonDialog
        open={target !== null}
        onOpenChange={(next) => !next && setTarget(null)}
        title="Attach the deposit?"
        description={`It counts towards invoice ${target?.slice(0, 8)}, which may then be paid.`}
        label="Note"
        confirmLabel="Attach"
        onConfirm={async (note) => {
          await attach.mutateAsync({ invoiceId: target as string, note });
          toast.success("Attached");
        }}
      />
      <ReasonDialog
        open={resolving}
        onOpenChange={setResolving}
        title="Resolve without attaching?"
        description="Takes it off the queue: say what happened (refunded by hand, kept, …)."
        label="Note"
        confirmLabel="Resolve"
        onConfirm={async (note) => {
          await resolve.mutateAsync(note);
          toast.success("Resolved");
        }}
      />
    </Panel>
  );
}

// ── Transfers ─────────────────────────────────────────────────────────────────

const TRANSFER_STATUSES = [
  "",
  "PENDING",
  "SUBMITTING",
  "SUBMITTED",
  "CONFIRMED",
  "FAILED",
  "HELD",
  "CANCELLED",
];
const TRANSFER_KINDS = [
  "",
  "PAY_INVOICE",
  "WITHDRAWAL",
  "ESCROW_RELEASE",
  "PRINCIPAL_RELEASE",
  "PLATFORM_FEE",
  "REFUND",
  "REFUND_UNCLAIMED",
  "REFUND_RESOLVED",
  "DISPUTE_RELEASE",
  "DISPUTE_REFUND",
  "NETWORK_FEE_SWEEP",
  "FEE_WITHDRAWAL",
  "GAS_FUNDING",
  "TRUSTLINE",
];

/** Outgoing transfers; retry or cancel the ones that need a person. */
export function TransfersQueue() {
  const [status, setStatus] = useParam("status");
  const [kind, setKind] = useParam("kind");
  const [chain, setChain] = useParam("chain");
  const { limit, offset, pager } = useSimplePaging(50);
  const transfers = useAdminQuery<Json[]>("/admin/transfers", {
    status,
    kind,
    chain,
    limit,
    offset,
  });
  const [action, setAction] = useState<{ id: string; verb: "retry" | "cancel" } | null>(null);
  const act = useAdminMutation<{ id: string; verb: string; reason: string }>(
    "POST",
    (v) => `/admin/transfers/${v.id}/${v.verb}`,
    (v) => ({ reason: v.reason })
  );
  return (
    <AdminPage
      title="Transfers"
      description="Money the platform sends: payouts, refunds, fees and withdrawals."
    >
      <div className="flex flex-wrap items-end gap-2">
        <Select
          label="Status"
          value={status}
          onChange={setStatus}
          options={TRANSFER_STATUSES.map((v) => ({ value: v, label: v || "Any" }))}
        />
        <Select
          label="Kind"
          value={kind}
          onChange={setKind}
          options={TRANSFER_KINDS.map((v) => ({ value: v, label: v || "Any" }))}
        />
        <Select
          label="Chain"
          value={chain}
          onChange={setChain}
          options={["", "ARC", "SOLANA", "STELLAR"].map((v) => ({ value: v, label: v || "Any" }))}
        />
      </div>
      <Loaded query={transfers}>
        {(rows) => (
          <>
            <TransfersTable
              rows={rows}
              empty="No transfers match."
              actions={(t) => {
                const s = str(t, "status");
                return (
                  <div className="flex gap-1">
                    {s === "FAILED" ? (
                      <Button
                        size="sm"
                        onClick={() => setAction({ id: str(t, "id"), verb: "retry" })}
                      >
                        Retry
                      </Button>
                    ) : null}
                    {["FAILED", "HELD", "PENDING"].includes(s) ? (
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() => setAction({ id: str(t, "id"), verb: "cancel" })}
                      >
                        Cancel
                      </Button>
                    ) : null}
                  </div>
                );
              }}
            />
            {pager(rows.length)}
          </>
        )}
      </Loaded>
      <ReasonDialog
        open={action !== null}
        onOpenChange={(next) => !next && setAction(null)}
        title={action?.verb === "retry" ? "Retry this transfer?" : "Cancel this transfer?"}
        description={
          action?.verb === "retry"
            ? "It goes back in the queue; the provider won't send it twice."
            : "It won't be sent; its ledger hold is voided."
        }
        confirmLabel={action?.verb === "retry" ? "Retry" : "Cancel transfer"}
        destructive={action?.verb === "cancel"}
        onConfirm={async (reason) => {
          await act.mutateAsync({ id: action!.id, verb: action!.verb, reason });
          toast.success(action?.verb === "retry" ? "Queued again" : "Cancelled");
        }}
      />
    </AdminPage>
  );
}

// ── Refunds ───────────────────────────────────────────────────────────────────

/** Refunds waiting for an address, and unclaimed ones support pays out by approval. */
export function RefundsQueue() {
  const tab = useTab("held");
  const held = useAdminQuery<Json[]>(tab === "held" ? "/admin/refunds" : null, { state: "HELD" });
  const unclaimed = useAdminQuery<Json[]>(tab === "unclaimed" ? "/admin/refunds" : null, {
    state: "UNCLAIMED",
  });
  const request = useAdminMutation<{ invoiceId: string; address: string; reason: string }>(
    "POST",
    "/admin/approvals",
    (v) => ({
      kind: "REFUND_RESOLVED",
      payload: { invoice_id: v.invoiceId, address: v.address },
      reason: v.reason,
    })
  );
  const [paying, setPaying] = useState<Json | null>(null);
  const [address, setAddress] = useState("");
  return (
    <AdminPage title="Refunds" description="Refunds that couldn't go out on their own.">
      <UrlTabs
        tabs={[
          { id: "held", label: "Held (no address yet)" },
          { id: "unclaimed", label: "Unclaimed" },
        ]}
      />
      {tab === "held" ? (
        <Loaded query={held}>
          {(rows) => (
            <DataTable
              caption="Held refunds"
              rows={rows}
              rowKey={(r) => str(r, "id")}
              empty="No refund is waiting for an address."
              columns={[
                {
                  header: "Invoice",
                  cell: (r) => <RecordLink kind="invoice" id={str(r, "invoiceId")} />,
                },
                { header: "Amount", cell: (r) => `${str(r, "amount")} ${str(r, "token")}` },
                { header: "Chain", cell: (r) => str(r, "chain") },
                { header: "User", cell: (r) => <RecordLink kind="user" id={str(r, "userId")} /> },
                {
                  header: "Becomes unclaimed",
                  cell: (r) => {
                    const until = str(r, "refundHoldUntil");
                    const soon = until && new Date(until).getTime() - Date.now() < 86_400_000;
                    return (
                      <span className={soon ? "text-status-warning" : undefined}>
                        <DateTime value={until || null} />
                      </span>
                    );
                  },
                },
              ]}
            />
          )}
        </Loaded>
      ) : (
        <Loaded query={unclaimed}>
          {(rows) => (
            <DataTable
              caption="Unclaimed refunds"
              rows={rows}
              rowKey={(r) => str(r, "invoiceId")}
              empty="No unclaimed refunds."
              columns={[
                {
                  header: "Invoice",
                  cell: (r) => <RecordLink kind="invoice" id={str(r, "invoiceId")} />,
                },
                { header: "Amount", cell: (r) => `${str(r, "amount")} ${str(r, "token")}` },
                { header: "Chain", cell: (r) => str(r, "chain") },
                { header: "User", cell: (r) => <RecordLink kind="user" id={str(r, "userId")} /> },
                {
                  header: "",
                  cell: (r) => (
                    <Button size="sm" onClick={() => setPaying(r)}>
                      Pay out…
                    </Button>
                  ),
                },
              ]}
            />
          )}
        </Loaded>
      )}
      <ReasonDialog
        open={paying !== null}
        onOpenChange={(next) => {
          if (!next) {
            setPaying(null);
            setAddress("");
          }
        }}
        title="Request a refund payout"
        description="Creates an approval: another admin approves it before the money moves."
        confirmLabel="Request approval"
        onConfirm={async (reason) => {
          await request.mutateAsync({
            invoiceId: str(paying ?? {}, "invoiceId"),
            address: address.trim(),
            reason,
          });
          setAddress("");
          toast.success("Approval requested");
        }}
      >
        <div className="space-y-1">
          <Label htmlFor="refund-address">
            The user&apos;s {str(paying ?? {}, "chain")} address
          </Label>
          <Input id="refund-address" value={address} onChange={(e) => setAddress(e.target.value)} />
        </div>
      </ReasonDialog>
    </AdminPage>
  );
}

// ── Approvals ─────────────────────────────────────────────────────────────────

/** Four eyes: requests by you, and requests waiting for another admin (you). */
export function ApprovalsQueue() {
  const me = useAdminSession((s) => s.admin?.id);
  const [status, setStatus] = useParam("status");
  const [focus] = useParam("id");
  const approvals = useAdminQuery<Json[]>("/admin/approvals", {
    status: status || "PENDING_APPROVAL",
  });
  const approve = useAdminMutation<string>(
    "POST",
    (id) => `/admin/approvals/${id}/approve`,
    () => ({})
  );
  const reject = useAdminMutation<{ id: string; note: string }>(
    "POST",
    (v) => `/admin/approvals/${v.id}/reject`,
    (v) => ({ note: v.note })
  );
  const [rejecting, setRejecting] = useState<string | null>(null);
  return (
    <AdminPage
      title="Approvals"
      description="Money that leaves the platform's wallets needs a second admin (and a TOTP code)."
      actions={
        <Select
          label="Status"
          value={status || "PENDING_APPROVAL"}
          onChange={setStatus}
          options={["PENDING_APPROVAL", "EXECUTED", "REJECTED", "FAILED"].map((v) => ({
            value: v,
            label: v.replace("_", " ").toLowerCase(),
          }))}
        />
      }
    >
      <Loaded query={approvals}>
        {(rows) => {
          const mine = rows.filter((r) => str(r, "requestedBy") === me);
          const others = rows.filter((r) => str(r, "requestedBy") !== me);
          const table = (list: Json[], own: boolean, caption: string) => (
            <DataTable
              caption={caption}
              rows={list}
              rowKey={(r) => str(r, "id")}
              empty={own ? "You haven't requested anything." : "Nothing waiting for you."}
              columns={[
                {
                  header: "Request",
                  cell: (r) => (
                    <span
                      className={str(r, "id") === focus ? "font-semibold text-primary" : undefined}
                    >
                      <code>{str(r, "kind")}</code>
                    </span>
                  ),
                },
                { header: "What", cell: (r) => str(r, "summary") },
                { header: "Why", cell: (r) => str(r, "reason") },
                {
                  header: "Status",
                  cell: (r) => <StatusBadge kind="approval" status={str(r, "status")} />,
                },
                { header: "Requested", cell: (r) => timeAgo(str(r, "requestedAt")) },
                {
                  header: "",
                  cell: (r) =>
                    str(r, "status") === "PENDING_APPROVAL" ? (
                      <div className="flex gap-1">
                        {!own ? (
                          <Button
                            size="sm"
                            onClick={async () => {
                              try {
                                await approve.mutateAsync(str(r, "id"));
                                toast.success("Approved and executed");
                              } catch (err) {
                                toast.error(errorMessage(err));
                              }
                            }}
                          >
                            Approve
                          </Button>
                        ) : (
                          <span className="text-xs text-muted-foreground">
                            Awaiting another admin
                          </span>
                        )}
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={() => setRejecting(str(r, "id"))}
                        >
                          {own ? "Withdraw" : "Reject"}
                        </Button>
                      </div>
                    ) : str(r, "failureReason") ? (
                      <span className="text-status-danger">{str(r, "failureReason")}</span>
                    ) : null,
                },
              ]}
            />
          );
          return (
            <div className="space-y-3">
              <Panel title="Awaiting you">{table(others, false, "Awaiting you")}</Panel>
              <Panel title="Requested by you">{table(mine, true, "Requested by you")}</Panel>
            </div>
          );
        }}
      </Loaded>
      <ReasonDialog
        open={rejecting !== null}
        onOpenChange={(next) => !next && setRejecting(null)}
        title="Reject this request?"
        description="Nothing moves; the requester sees your note."
        label="Note"
        confirmLabel="Reject"
        destructive
        onConfirm={async (note) => {
          await reject.mutateAsync({ id: rejecting as string, note });
          toast.success("Rejected");
        }}
      />
    </AdminPage>
  );
}
