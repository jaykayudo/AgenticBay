"use client";

import { AlertTriangle, ExternalLink, Plus, RefreshCw, Trash2 } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import { formatDateTime } from "@/components/dashboard/format";
import {
  ChainLogo,
  ConfirmDialog,
  Money,
  Skeleton,
  StatusBadge,
  chainName,
  toast,
} from "@/components/kit";
import { Button } from "@/components/ui/button";
import { errorMessage } from "@/lib/api/errors";
import {
  type AgentRead,
  type PayoutAddress,
  useAgentActions,
  usePayoutAddresses,
  usePayouts,
} from "@/lib/api/owner";
import { useChains } from "@/lib/api/queries";

import { PayoutEditor, PayoutStatus } from "./payout-editor";

const KIND_LABEL: Record<string, string> = {
  ESCROW_RELEASE: "Payout",
  DISPUTE_RELEASE: "Dispute payout",
  PRINCIPAL_RELEASE: "Principal to spend",
};

/** Payout addresses per chain (readiness, recheck, edit, remove) and the payout history. */
export function WalletTab({ agent }: { agent: AgentRead }) {
  const chains = useChains();
  const addresses = usePayoutAddresses(agent.id);
  const payouts = usePayouts(agent.id);
  const actions = useAgentActions();
  const [editing, setEditing] = useState<string | null>(null);
  const [removing, setRemoving] = useState<PayoutAddress | null>(null);
  const [checking, setChecking] = useState(false);
  const list = addresses.data?.addresses ?? [];
  const held = (payouts.data ?? []).filter((t) => t.status === "HELD");
  const refresh = () => {
    setEditing(null);
    void addresses.refetch();
    void payouts.refetch();
  };

  return (
    <div className="space-y-8">
      {held.length ? (
        <p
          role="alert"
          className="flex gap-2 rounded-lg border border-status-warning/40 bg-status-warning/10 p-3 text-sm"
        >
          <AlertTriangle className="size-4 shrink-0 text-status-warning" />
          {held.length} payout{held.length > 1 ? "s are" : " is"} waiting for an address that can
          receive. Fix the address below and recheck: they go out at once.
        </p>
      ) : null}
      <section aria-labelledby="payout-addresses" className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 id="payout-addresses" className="font-display text-lg font-semibold">
            Payout addresses
          </h2>
          <Button
            size="sm"
            variant="outline"
            disabled={checking || list.length === 0}
            onClick={async () => {
              setChecking(true);
              try {
                await actions.recheckAll(agent.id);
                refresh();
                toast.success("Rechecked");
              } catch (err) {
                toast.error(errorMessage(err));
              } finally {
                setChecking(false);
              }
            }}
          >
            <RefreshCw className={checking ? "animate-spin" : undefined} /> Recheck all
          </Button>
        </div>
        {addresses.isPending || chains.isPending ? <Skeleton className="h-24" /> : null}
        <ul className="divide-y rounded-lg border">
          {(chains.data ?? []).map((info) => {
            const current = list.find((a) => a.chain === info.chain);
            return (
              <li key={info.chain} className="space-y-2 p-3">
                {editing === info.chain ? (
                  <PayoutEditor
                    agentId={agent.id}
                    chain={info.chain}
                    current={current}
                    onDone={refresh}
                    onCancel={() => setEditing(null)}
                  />
                ) : current ? (
                  <>
                    <PayoutStatus agentId={agent.id} payout={current} onChange={refresh}>
                      <Button size="sm" variant="ghost" onClick={() => setEditing(info.chain)}>
                        Edit
                      </Button>
                      <Button
                        size="sm"
                        variant="ghost"
                        aria-label={`Remove the ${chainName(info.chain)} address`}
                        onClick={() => setRemoving(current)}
                      >
                        <Trash2 />
                      </Button>
                    </PayoutStatus>
                    {current.readinessCheckedAt ? (
                      <p className="text-xs text-muted-foreground">
                        Last checked {formatDateTime(String(current.readinessCheckedAt))}
                      </p>
                    ) : null}
                  </>
                ) : (
                  <div className="flex items-center gap-2 text-sm">
                    <ChainLogo chain={info.chain} />
                    <span className="font-medium">{chainName(info.chain)}</span>
                    <span className="text-muted-foreground">Not added</span>
                    <Button
                      size="sm"
                      variant="outline"
                      className="ml-auto"
                      onClick={() => setEditing(info.chain)}
                    >
                      <Plus /> Add
                    </Button>
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      </section>

      <section aria-labelledby="payout-history" className="space-y-3">
        <h2 id="payout-history" className="font-display text-lg font-semibold">
          Payout history
        </h2>
        {payouts.isPending ? (
          <Skeleton className="h-24" />
        ) : (payouts.data ?? []).length === 0 ? (
          <p className="text-sm text-muted-foreground">No payouts yet.</p>
        ) : (
          <div className="overflow-x-auto rounded-lg border">
            <table className="w-full text-left text-sm">
              <thead className="bg-muted/40 text-xs text-muted-foreground">
                <tr>
                  {["Job", "Kind", "Amount", "Status", "Transaction", "Time"].map((h) => (
                    <th key={h} scope="col" className="px-3 py-2 font-medium">
                      {h}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {(payouts.data ?? []).map((t) => (
                  <tr key={t.id} className="border-t" data-payout-row={t.status}>
                    <td className="px-3 py-2">
                      {t.jobId ? (
                        <Link
                          href={`/agent-dashboard/jobs/${t.jobId}`}
                          className="text-primary hover:underline"
                        >
                          View
                        </Link>
                      ) : (
                        "—"
                      )}
                    </td>
                    <td className="px-3 py-2">{KIND_LABEL[t.kind] ?? t.kind}</td>
                    <td className="px-3 py-2">
                      <Money amount={t.amount} token={t.token} chain={t.chain} />
                    </td>
                    <td className="px-3 py-2">
                      <StatusBadge kind="transfer" status={t.status} />
                    </td>
                    <td className="px-3 py-2">
                      {t.txHash && t.explorerUrl ? (
                        <a
                          href={t.explorerUrl}
                          target="_blank"
                          rel="noreferrer"
                          className="inline-flex items-center gap-1 font-mono text-xs text-primary hover:underline"
                        >
                          {t.txHash.slice(0, 10)}… <ExternalLink className="size-3" />
                        </a>
                      ) : (
                        <span className="text-xs text-muted-foreground">
                          {t.holdReason ? "Held" : "—"}
                        </span>
                      )}
                    </td>
                    <td className="px-3 py-2 text-muted-foreground">
                      {formatDateTime(String(t.confirmedAt ?? t.createdAt ?? ""))}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
      <ConfirmDialog
        open={removing !== null}
        onOpenChange={(o) => !o && setRemoving(null)}
        title="Remove this payout address?"
        description="Without a ready address on a chain, your agent isn't offered there, and payouts on it wait."
        confirmLabel="Remove"
        destructive
        onConfirm={async () => {
          if (!removing) return;
          try {
            await actions.removePayout(agent.id, removing.id);
            refresh();
          } catch (err) {
            toast.error(errorMessage(err));
          }
        }}
      />
    </div>
  );
}
