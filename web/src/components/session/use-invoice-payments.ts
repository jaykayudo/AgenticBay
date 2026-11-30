"use client";

import { useState } from "react";

import type { InvoiceActions, InvoiceView } from "@/components/chat";
import { toast } from "@/components/kit";
import { errorMessage } from "@/lib/api/errors";
import { simulator, useChains, useInvoiceActions } from "@/lib/api/queries";
import { subDecimals } from "@/lib/decimal";
import { connectWallet, connectedAddress, payWithWallet, type ChainInfo } from "@/lib/wallets";

type InvoiceLocal = Partial<Pick<InvoiceView, "phase" | "walletAddress">>;
const VERIFY_WINDOW_MS = 60_000;

/**
 * Paying an invoice card, wherever it is shown (the session chat, the job page, the
 * Payments page): connect a wallet and pay from it, verify a transfer, simulate one in
 * DEMO, confirm the refund address. `find` returns the invoice by id; `onChange` runs
 * after anything that changes it on the server (to re-fetch).
 */
export function useInvoicePayments(
  find: (id: string) => InvoiceView | undefined,
  onChange?: () => void
) {
  const chains = useChains();
  const invoices = useInvoiceActions();
  const [local, setLocal] = useState<Record<string, InvoiceLocal>>({});

  const chainInfo = (chain: string): ChainInfo | undefined =>
    chains.data?.find((c) => c.chain === chain);
  const setInvoice = (id: string, value: InvoiceLocal) =>
    setLocal((prev) => ({ ...prev, [id]: { ...prev[id], ...value } }));

  const run = async (work: () => Promise<unknown>, success?: string) => {
    try {
      await work();
      if (success) toast.success(success);
      onChange?.();
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };

  const verify = async (id: string, txHash?: string) => {
    setInvoice(id, { phase: "verifying" });
    try {
      const result = await invoices.hint(id, txHash);
      onChange?.();
      if (result.status === "PENDING" && !result.detectedAt) {
        setTimeout(() => {
          setLocal((prev) => {
            if (prev[id]?.phase !== "verifying") return prev;
            toast("Not seen yet: we'll keep watching.");
            return { ...prev, [id]: { ...prev[id], phase: "idle" } };
          });
        }, VERIFY_WINDOW_MS);
      } else {
        setInvoice(id, { phase: "idle" });
      }
    } catch (err) {
      setInvoice(id, { phase: "idle" });
      toast.error(errorMessage(err));
    }
  };

  /** The card's data with the browser's own state on top (wallet, paying, verifying). */
  const view = (invoice: InvoiceView): InvoiceView => {
    const mine = local[invoice.id] ?? {};
    const open = invoice.status === "PENDING" || invoice.status === "PARTIALLY_PAID";
    return {
      ...invoice,
      walletAddress: mine.walletAddress ?? connectedAddress(invoice.chain),
      phase: open && mine.phase && mine.phase !== "idle" ? mine.phase : invoice.phase,
    };
  };

  const actions = (id: string): InvoiceActions => ({
    onConnectWallet: () =>
      run(async () => {
        const invoice = find(id);
        const info = invoice && chainInfo(invoice.chain);
        if (!info) throw new Error("This chain isn't available.");
        const address = await connectWallet(info);
        setInvoice(id, { walletAddress: address });
      }, "Wallet connected"),
    onPay: () =>
      run(async () => {
        const invoice = find(id);
        const info = invoice && chainInfo(invoice.chain);
        const address = invoice && (local[id]?.walletAddress ?? connectedAddress(invoice.chain));
        if (!info || !address) throw new Error("Connect a wallet first.");
        setInvoice(id, { phase: "wallet_confirm" });
        try {
          const request = await invoices.paymentRequest(id, address);
          const txHash = await payWithWallet(address, request, info);
          setInvoice(id, { phase: "submitted" });
          await invoices.hint(id, txHash);
        } catch (err) {
          setInvoice(id, { phase: "idle" });
          throw err;
        }
      }),
    onVerify: () => void verify(id),
    onSimulate: () =>
      run(async () => {
        const invoice = find(id);
        if (!invoice?.payTo) throw new Error("No deposit address.");
        await simulator().deposit({
          chain: invoice.chain as "ARC" | "SOLANA" | "STELLAR",
          to_address: invoice.payTo,
          to_ref: invoice.memo ?? "",
          amount: invoice.received ? subDecimals(invoice.total, invoice.received) : invoice.total,
        });
        await verify(id);
      }, "Simulated payment sent"),
    onSaveRefundAddress: (address) =>
      run(() => invoices.refundAddress(id, address), "Refund address saved"),
  });

  return { view, actions, pay: invoices.pay };
}
