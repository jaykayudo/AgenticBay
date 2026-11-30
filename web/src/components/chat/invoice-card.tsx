"use client";

import { Lock, Receipt, Wallet } from "lucide-react";
import { useState } from "react";

import {
  Address,
  ChainLogo,
  Countdown,
  Money,
  StatusBadge,
  TxLink,
  chainName,
} from "@/components/kit";

import { CardButton, Spinner, SystemCard } from "./parts";
import type { InvoiceView } from "./types";

export type InvoiceActions = {
  onConnectWallet?: () => void;
  onPay?: () => void;
  onVerify?: () => void;
  onSaveRefundAddress?: (address: string) => void;
  onSimulate?: (kind: "full" | "partial" | "late") => void;
  onJumpTo?: (invoiceId: string) => void;
};

/**
 * One card per invoice, updated in place for its whole life (research 23).
 * The status comes from the backend; `phase` adds the client-side steps (paying with
 * the agent, wallet confirmation, waiting for a seen payment).
 */
export function InvoiceCard({
  invoice,
  actions = {},
  demo = false,
}: {
  invoice: InvoiceView;
  actions?: InvoiceActions;
  demo?: boolean;
}) {
  const { status, phase = "idle" } = invoice;
  return (
    <SystemCard
      data-card="invoice"
      data-status={status}
      title={
        <span className="flex items-center gap-2">
          Invoice{" "}
          <span className="font-mono text-xs text-muted-foreground">#{invoice.id.slice(0, 8)}</span>
        </span>
      }
      icon={<Receipt className="size-4" />}
      aside={
        <span className="flex items-center gap-2">
          <StatusBadge kind="invoice" status={status} />
          <ChainLogo chain={invoice.chain} size={18} />
        </span>
      }
    >
      <dl className="space-y-1.5">
        <Line label="Service fee" amount={invoice.serviceFee} token={invoice.token} />
        {invoice.principal ? (
          <Line
            label="Principal"
            hint="Sent to the agent when paid"
            amount={invoice.principal}
            token={invoice.token}
          />
        ) : null}
        <Line
          label="Network fee"
          hint="included"
          amount={invoice.networkFee}
          token={invoice.token}
        />
        <div className="flex items-center justify-between border-t pt-1.5 font-semibold">
          <dt>Total</dt>
          <dd>
            <Money amount={invoice.total} token={invoice.token} />
          </dd>
        </div>
      </dl>

      {status === "PARTIALLY_PAID" && invoice.received ? (
        <div className="mt-3">
          <div className="h-1.5 overflow-hidden rounded-full bg-muted">
            <div
              className="h-full rounded-full bg-status-warning"
              style={{
                width: `${Math.min(100, (Number(invoice.received) / Number(invoice.total)) * 100)}%`,
              }}
            />
          </div>
          <p className="mt-1 text-xs text-muted-foreground">
            {invoice.received} of {invoice.total} {invoice.token} received
          </p>
        </div>
      ) : null}

      {(status === "PENDING" || status === "PARTIALLY_PAID") &&
      invoice.payer === "user" &&
      invoice.payTo ? (
        <div className="mt-3 space-y-1 rounded-xl bg-muted/50 p-3 text-xs">
          <p className="flex flex-wrap items-center gap-2">
            <span className="text-muted-foreground">Pay to</span> <Address value={invoice.payTo} />
          </p>
          {invoice.memo ? (
            <p className="flex items-center gap-2">
              <span className="text-muted-foreground">Memo</span>{" "}
              <span className="font-mono">{invoice.memo}</span>
            </p>
          ) : null}
          <p className="text-muted-foreground">
            Send exactly this amount of {invoice.token} on {chainName(invoice.chain)}.
          </p>
        </div>
      ) : null}

      <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <Buttons invoice={invoice} actions={actions} />
          {demo && (status === "PENDING" || status === "PARTIALLY_PAID") ? (
            <CardButton variant="ghost" onClick={() => actions.onSimulate?.("full")}>
              Simulate payment
            </CardButton>
          ) : null}
        </div>
        {invoice.expiresAt &&
        (status === "PENDING" || status === "PARTIALLY_PAID") &&
        phase === "idle" ? (
          <span className="text-xs text-muted-foreground">
            Expires in <Countdown until={invoice.expiresAt} />
          </span>
        ) : null}
      </div>

      {invoice.refundAddress && !["REFUND_HELD"].includes(status) ? (
        <p className="mt-2 text-xs text-muted-foreground">
          Refund address:{" "}
          <span className="font-mono">
            {invoice.refundAddress.slice(0, 6)}…{invoice.refundAddress.slice(-4)}
          </span>
        </p>
      ) : null}
    </SystemCard>
  );
}

function Line({
  label,
  hint,
  amount,
  token,
}: {
  label: string;
  hint?: string;
  amount: string;
  token: string;
}) {
  return (
    <div className="flex items-center justify-between gap-3">
      <dt className="text-muted-foreground">
        {label}
        {hint ? <span className="ml-1 text-xs">({hint})</span> : null}
      </dt>
      <dd>
        <Money amount={amount} token={token} />
      </dd>
    </div>
  );
}

function Note({ children, icon }: { children: React.ReactNode; icon?: React.ReactNode }) {
  return (
    <span
      className="inline-flex items-center gap-2 text-sm text-muted-foreground"
      data-invoice-note
    >
      {icon}
      {children}
    </span>
  );
}

function Buttons({ invoice, actions }: { invoice: InvoiceView; actions: InvoiceActions }) {
  const [refund, setRefund] = useState("");
  const { status, phase = "idle" } = invoice;

  switch (status) {
    case "PAID":
      return (
        <>
          <CardButton disabled variant="secondary">
            Paid ✓
          </CardButton>
          <Note icon={<Lock className="size-3.5" />}>Held in escrow until you accept</Note>
        </>
      );
    case "RELEASING":
    case "DISBURSED":
      return (
        <CardButton disabled variant="secondary">
          Released to the agent
        </CardButton>
      );
    case "EXPIRED":
      return <Note>Expired · anything received is refunded</Note>;
    case "CANCELLED":
      return (
        <Note>
          Replaced by a newer invoice
          {invoice.replacedBy ? (
            <button
              type="button"
              className="text-primary underline underline-offset-2"
              onClick={() => actions.onJumpTo?.(invoice.replacedBy!)}
            >
              Show it
            </button>
          ) : null}
        </Note>
      );
    case "REFUNDING":
      return <Note icon={<Spinner />}>Refund on its way</Note>;
    case "REFUNDED":
      return (
        <Note>
          Refunded{invoice.refundAddress ? ` to ${invoice.refundAddress.slice(0, 6)}…` : ""}
          {invoice.refundTxHash ? (
            <TxLink txHash={invoice.refundTxHash} template={invoice.explorerTx} />
          ) : null}
        </Note>
      );
    case "REFUND_UNCLAIMED":
      return <Note>Your refund is with support. Contact us to claim it.</Note>;
    case "REFUND_HELD":
      return (
        <form
          className="flex w-full flex-wrap items-center gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            if (refund.trim()) actions.onSaveRefundAddress?.(refund.trim());
          }}
        >
          <label className="w-full text-sm" htmlFor={`refund-${invoice.id}`}>
            Where should we send your refund?
          </label>
          <input
            id={`refund-${invoice.id}`}
            value={refund}
            onChange={(e) => setRefund(e.target.value)}
            placeholder={`Your ${chainName(invoice.chain)} address`}
            className="h-8 min-w-0 flex-1 rounded-lg border bg-background px-2.5 font-mono text-xs"
          />
          <CardButton type="submit">Save</CardButton>
        </form>
      );
    default:
      break;
  }

  // PENDING / PARTIALLY_PAID
  const remaining = status === "PARTIALLY_PAID";
  if (phase === "paying_with_agent" || invoice.payer === "agent") {
    return phase === "awaiting_approval" ? (
      <CardButton disabled busy>
        Waiting for your approval
      </CardButton>
    ) : (
      <CardButton disabled busy>
        Paying with your agent
      </CardButton>
    );
  }
  if (phase === "awaiting_approval")
    return (
      <CardButton disabled busy>
        Waiting for your approval
      </CardButton>
    );
  if (phase === "wallet_confirm")
    return (
      <CardButton disabled busy>
        Confirm in your wallet…
      </CardButton>
    );
  if (phase === "submitted")
    return (
      <CardButton disabled busy>
        Submitted · confirming…
      </CardButton>
    );
  if (phase === "verifying")
    return (
      <CardButton disabled busy>
        Looking for your payment…
      </CardButton>
    );
  if (phase === "seen")
    return (
      <CardButton disabled busy>
        Payment seen · confirming
      </CardButton>
    );
  return invoice.walletAddress ? (
    <>
      <CardButton variant="secondary" onClick={actions.onConnectWallet}>
        <Wallet className="size-3.5" />
        {invoice.walletAddress.slice(0, 4)}…{invoice.walletAddress.slice(-4)}
      </CardButton>
      <CardButton onClick={actions.onPay}>{remaining ? "Pay remaining" : "Pay invoice"}</CardButton>
    </>
  ) : (
    <>
      <CardButton onClick={actions.onConnectWallet}>
        <Wallet className="size-3.5" />
        Connect wallet
      </CardButton>
      <CardButton variant="secondary" onClick={actions.onVerify}>
        {remaining ? "Verify remaining" : "Verify payment"}
      </CardButton>
    </>
  );
}
