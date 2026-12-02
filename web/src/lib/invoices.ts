import type { InvoiceData } from "@/components/chat/types";
import type { components } from "@/lib/api/schema";
import { addDecimals, isZero } from "@/lib/decimal";

export type InvoiceRead = components["schemas"]["InvoiceRead"];
export type InvoiceDetail = components["schemas"]["InvoiceDetailRead"];
export type InvoiceListItem = components["schemas"]["InvoiceListItem"];

const OPEN = new Set(["PENDING", "PARTIALLY_PAID"]);

export function isOpenInvoice(status: string): boolean {
  return OPEN.has(status);
}

/** An invoice from the REST API as the chat's invoice card data, so the Payments
 * page and the job page show (and pay) the same card as the session. */
export function invoiceCardData(
  invoice: InvoiceRead | InvoiceDetail,
  explorerTxUrl?: string | null
): InvoiceData {
  const serviceFee = addDecimals(
    ...invoice.items.filter((i) => i.kind === "SERVICE_FEE").map((i) => i.amount)
  );
  const refunds = "refunds" in invoice ? (invoice.refunds ?? []) : [];
  const refundTx = refunds.find((r) => r.txHash)?.txHash ?? null;
  return {
    id: invoice.invoiceId,
    jobId: invoice.jobId,
    status: invoice.status,
    chain: invoice.chain,
    token: invoice.token,
    serviceFee,
    principal: isZero(invoice.principal) ? null : invoice.principal,
    networkFee: invoice.networkFee,
    total: invoice.total,
    received: isZero(invoice.received) ? null : invoice.received,
    payTo: invoice.depositTarget?.address ?? null,
    memo: invoice.depositTarget?.toRef || null,
    paymentUri: null,
    expiresAt: invoice.expiresAt ?? null,
    refundAddress: invoice.refundAddress ?? null,
    refundTxHash: refundTx,
    explorerTx: explorerTxUrl ?? null,
    payer: "user",
    phase: isOpenInvoice(invoice.status) && invoice.detectedAt ? "seen" : "idle",
    replacedBy: null,
  };
}
