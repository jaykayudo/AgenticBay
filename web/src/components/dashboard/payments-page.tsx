"use client";

import { Accordion } from "@base-ui/react/accordion";
import { AlertTriangle, ChevronDown, ExternalLink, Wallet } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";

import { InvoiceCard } from "@/components/chat";
import {
  Address,
  Countdown,
  EmptyState,
  ErrorState,
  FilterButton,
  type FilterField,
  Modal,
  Money,
  PageHeader,
  Pagination,
  Skeleton,
  StatusBadge,
  chainName,
  toast,
} from "@/components/kit";
import { useInvoicePayments } from "@/components/session/use-invoice-payments";
import { Button, buttonVariants } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { errorMessage } from "@/lib/api/errors";
import {
  type InvoicesQuery,
  useChains,
  useInvoiceActions,
  useInvoiceDetail,
  useInvoicesList,
  useJobsList,
  useMeta,
  useWallets,
} from "@/lib/api/queries";
import { type InvoiceListItem, invoiceCardData, isOpenInvoice } from "@/lib/invoices";
import { cn } from "@/lib/utils";

import { formatDate, formatDateTime, pageFrom } from "./format";
import { networkTag } from "./wallet/common";

const PAGE_SIZE = 20;
const ITEM_LABELS: Record<string, string> = { SERVICE_FEE: "Service fee", PRINCIPAL: "Principal" };
// The refund address can still change: before a refund is sent, or while one waits for it
const REFUND_EDITABLE = new Set(["PENDING", "PARTIALLY_PAID", "PAID", "REFUND_HELD"]);

/** Every invoice (FE-14), as accordion rows; unpaid ones can be paid from here. */
export function PaymentsPage() {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const page = pageFrom(params);
  const query = {
    page,
    pageSize: PAGE_SIZE,
    status: params.get("status") || undefined,
    chain: params.get("chain") || undefined,
    from: params.get("date_from") || undefined,
    to: params.get("date_to") || undefined,
    minAmount: params.get("amount_min") || undefined,
    maxAmount: params.get("amount_max") || undefined,
    agentId: params.get("agent") || undefined,
  } as InvoicesQuery;
  const list = useInvoicesList(query);
  const facets = useJobsList({ page: 1, pageSize: 1 });
  const chains = useChains();
  const [paying, setPaying] = useState<string | null>(null);
  const focused = params.get("invoice");

  const fields: FilterField[] = [
    {
      key: "status",
      label: "Status",
      type: "select",
      options: [
        { value: "to_pay", label: "To pay" },
        { value: "paid", label: "Paid" },
        { value: "refunds", label: "Refunds" },
        { value: "ended", label: "Expired or replaced" },
      ],
    },
    {
      key: "chain",
      label: "Chain",
      type: "select",
      options: (chains.data ?? []).map((c) => ({ value: c.chain, label: c.displayName })),
    },
    { key: "date", label: "Date", type: "date-range", singleDay: true },
    { key: "amount", label: "Amount", type: "number-range", unit: "USDC" },
    {
      key: "agent",
      label: "Agent",
      type: "search-select",
      options: (facets.data?.meta.facets.agents ?? []).map((a) => ({
        value: a.id,
        label: a.name,
      })),
    },
  ];
  const filtered = [...params.keys()].some((k) => k !== "page");

  return (
    <div className="space-y-6">
      <PageHeader
        title="Payments"
        description="Every invoice, what you paid and what came back."
        actions={<FilterButton fields={fields} />}
      />
      {focused ? (
        <FocusedInvoice
          invoiceId={focused}
          onPay={() => setPaying(focused)}
          onClose={() => {
            const search = new URLSearchParams(params);
            search.delete("invoice");
            router.replace(search.size ? `${pathname}?${search}` : pathname, { scroll: false });
          }}
        />
      ) : null}
      {list.isPending ? (
        <Skeleton className="h-64 rounded-xl" />
      ) : list.isError ? (
        <ErrorState message={errorMessage(list.error)} onRetry={() => list.refetch()} />
      ) : list.data.items.length === 0 ? (
        <EmptyState
          title={filtered ? "No payments match these filters" : "No payments yet"}
          description={
            filtered ? undefined : "Invoices for the jobs your agent hires show up here."
          }
          action={
            filtered ? (
              <Link href={pathname} className={buttonVariants({ variant: "outline" })}>
                Clear filters
              </Link>
            ) : null
          }
        />
      ) : (
        <>
          <Accordion.Root className="divide-y rounded-lg border" aria-label="Payments">
            {list.data.items.map((invoice) => (
              <PaymentRow
                key={invoice.invoiceId}
                invoice={invoice}
                onPay={() => setPaying(invoice.invoiceId)}
              />
            ))}
          </Accordion.Root>
          <Pagination
            page={page}
            pageSize={PAGE_SIZE}
            total={list.data.meta.total}
            onPageChange={(next) => {
              const search = new URLSearchParams(params);
              search.set("page", String(next));
              router.replace(`${pathname}?${search}`, { scroll: false });
            }}
          />
        </>
      )}
      <PayInvoiceModal
        invoiceId={paying}
        onClose={() => {
          setPaying(null);
          void list.refetch();
        }}
      />
    </div>
  );
}

/** The invoice a link or notification pointed at, open above the list. */
function FocusedInvoice({
  invoiceId,
  onPay,
  onClose,
}: {
  invoiceId: string;
  onPay: () => void;
  onClose: () => void;
}) {
  const detail = useInvoiceDetail(invoiceId);
  const invoice = detail.data;
  return (
    <section
      aria-label="Selected invoice"
      data-invoice={invoiceId}
      className="overflow-hidden rounded-lg border border-primary/40"
    >
      <div className="flex flex-wrap items-center gap-3 px-4 py-3">
        {invoice ? (
          <>
            <span className="font-medium">{invoice.agent?.name ?? "Invoice"}</span>
            <span className="text-sm text-muted-foreground">
              {invoice.description || invoice.job?.action || invoice.action}
            </span>
            <Money amount={invoice.total} token={invoice.token} chain={invoice.chain} />
            <StatusBadge kind="invoice" status={invoice.status} />
          </>
        ) : detail.isError ? (
          <span className="text-sm text-status-danger">{errorMessage(detail.error)}</span>
        ) : (
          <Skeleton className="h-5 w-64" />
        )}
        <span className="ml-auto flex gap-2">
          {invoice && isOpenInvoice(invoice.status) ? (
            <Button size="sm" onClick={onPay}>
              Pay
            </Button>
          ) : null}
          <Button size="sm" variant="ghost" onClick={onClose}>
            Show all
          </Button>
        </span>
      </div>
      {invoice ? <PaymentDetail invoiceId={invoiceId} /> : null}
    </section>
  );
}

function PaymentRow({ invoice, onPay }: { invoice: InvoiceListItem; onPay: () => void }) {
  const [open, setOpen] = useState(false);
  const label = invoice.description || invoice.job?.action || invoice.action || "Invoice";
  return (
    <Accordion.Item
      value={invoice.invoiceId}
      onOpenChange={setOpen}
      data-invoice={invoice.invoiceId}
    >
      <Accordion.Header className="flex items-center gap-2 pr-3">
        <Accordion.Trigger className="group grid min-w-0 flex-1 grid-cols-[1fr_auto] items-center gap-x-4 gap-y-1 px-4 py-3 text-left hover:bg-muted/40 md:grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)_9rem_10rem_6.5rem_1rem]">
          <span className="truncate font-medium">{invoice.agent?.name ?? "Agent"}</span>
          <span className="col-span-2 truncate text-sm text-muted-foreground md:col-span-1">
            {label}
          </span>
          <Money amount={invoice.total} token={invoice.token} chain={invoice.chain} />
          <span>
            <StatusBadge kind="invoice" status={invoice.status} />
          </span>
          <span className="text-sm text-muted-foreground">{formatDate(invoice.createdAt)}</span>
          <ChevronDown className="hidden size-4 transition-transform group-data-[panel-open]:rotate-180 md:block" />
        </Accordion.Trigger>
        {isOpenInvoice(invoice.status) ? (
          <Button size="sm" onClick={onPay} aria-label={`Pay ${label}`}>
            Pay
          </Button>
        ) : null}
      </Accordion.Header>
      <Accordion.Panel className="overflow-hidden">
        {open ? <PaymentDetail invoiceId={invoice.invoiceId} /> : null}
      </Accordion.Panel>
    </Accordion.Item>
  );
}

function PaymentDetail({ invoiceId }: { invoiceId: string }) {
  const detail = useInvoiceDetail(invoiceId);
  const chains = useChains();
  const invoices = useInvoiceActions();
  const [editing, setEditing] = useState(false);
  const [address, setAddress] = useState("");

  if (detail.isPending) return <Skeleton className="m-4 h-32" />;
  if (detail.isError) return <ErrorState className="m-4" message={errorMessage(detail.error)} />;
  const invoice = detail.data;
  const info = chains.data?.find((c) => c.chain === invoice.chain);
  const saveRefund = async () => {
    try {
      await invoices.refundAddress(invoice.invoiceId, address.trim());
      toast.success("Refund address saved");
      setEditing(false);
      void detail.refetch();
    } catch (err) {
      toast.error(errorMessage(err));
    }
  };

  return (
    <div className="grid gap-6 border-t bg-muted/20 px-4 py-4 text-sm md:grid-cols-3">
      {invoice.status === "REFUND_HELD" ? (
        <div
          role="alert"
          className="flex flex-col gap-2 rounded-lg border border-status-warning/40 bg-status-warning/10 p-3 md:col-span-3"
        >
          <p className="flex items-center gap-2 font-medium">
            <AlertTriangle className="size-4 text-status-warning" /> Your refund is waiting for an
            address
          </p>
          <p className="text-muted-foreground">
            Tell us where to send {invoice.token} on {chainName(invoice.chain)}.
            {invoice.refundHoldUntil ? (
              <>
                {" "}
                After <Countdown until={invoice.refundHoldUntil} /> it goes to support.
              </>
            ) : null}
          </p>
          <div className="flex flex-wrap gap-2">
            <Input
              aria-label="Refund address"
              placeholder={invoice.refundAddressSuggestion ?? "Address"}
              value={address}
              onChange={(e) => setAddress(e.target.value)}
              className="max-w-md font-mono"
            />
            <Button size="sm" disabled={!address.trim()} onClick={saveRefund}>
              Send refund here
            </Button>
          </div>
        </div>
      ) : null}

      <section className="space-y-1.5">
        <h3 className="text-xs font-semibold tracking-wide text-muted-foreground uppercase">
          Charges
        </h3>
        {invoice.items.map((item, i) => (
          <Line key={i} label={ITEM_LABELS[item.kind] ?? item.kind}>
            <Money amount={item.amount} token={invoice.token} />
          </Line>
        ))}
        <Line label="Network fee">
          <Money amount={invoice.networkFee} token={invoice.token} />
        </Line>
        <Line label="Platform fee (included)">
          <Money amount={invoice.platformFee} token={invoice.token} />
        </Line>
        <Line label="Total">
          <Money amount={invoice.total} token={invoice.token} className="font-semibold" />
        </Line>
        <Line label="Received">
          <Money amount={invoice.received} token={invoice.token} />
        </Line>
      </section>

      <section className="space-y-1.5">
        <h3 className="text-xs font-semibold tracking-wide text-muted-foreground uppercase">
          Payment
        </h3>
        <Line label="Chain">
          {chainName(invoice.chain)}
          {info ? <span className="text-muted-foreground"> · {networkTag(info)}</span> : null}
        </Line>
        <Line label="Token">{invoice.token}</Line>
        {invoice.depositTarget ? (
          <Line label="Pay to">
            <Address value={invoice.depositTarget.address} />
          </Line>
        ) : null}
        {invoice.depositTarget?.toRef ? (
          <Line label="Memo">
            <span className="font-mono">{invoice.depositTarget.toRef}</span>
          </Line>
        ) : null}
        <Line label="Refunds to">
          {editing ? (
            <span className="flex gap-1">
              <Input
                aria-label="New refund address"
                value={address}
                onChange={(e) => setAddress(e.target.value)}
                className="h-7 w-44 font-mono text-xs"
              />
              <Button size="sm" variant="outline" disabled={!address.trim()} onClick={saveRefund}>
                Save
              </Button>
            </span>
          ) : (
            <span className="inline-flex items-center gap-1">
              {invoice.refundAddress ? <Address value={invoice.refundAddress} /> : "—"}
              {REFUND_EDITABLE.has(invoice.status) && invoice.status !== "REFUND_HELD" ? (
                <button
                  type="button"
                  onClick={() => {
                    setAddress(invoice.refundAddress ?? "");
                    setEditing(true);
                  }}
                  className="text-xs text-primary hover:underline"
                >
                  Edit
                </button>
              ) : null}
            </span>
          )}
        </Line>
        {(invoice.deposits ?? []).map((d) => (
          <Line key={d.id} label={`Deposit · ${d.amount ?? ""}`}>
            <TxLink hash={d.txHash} href={d.explorerUrl} />
          </Line>
        ))}
        {(invoice.refunds ?? []).map((r) => (
          <Line key={r.id} label={`Refund · ${r.amount}`}>
            {r.txHash ? (
              <TxLink hash={r.txHash} href={r.explorerUrl} />
            ) : (
              <StatusBadge kind="transfer" status={r.status} />
            )}
          </Line>
        ))}
      </section>

      <section className="space-y-1.5">
        <h3 className="text-xs font-semibold tracking-wide text-muted-foreground uppercase">
          Timeline
        </h3>
        <Line label="Issued">{formatDateTime(invoice.createdAt)}</Line>
        {invoice.paidAt ? <Line label="Paid">{formatDateTime(invoice.paidAt)}</Line> : null}
        {invoice.expiredAt ? (
          <Line label="Expired">{formatDateTime(invoice.expiredAt)}</Line>
        ) : null}
        {isOpenInvoice(invoice.status) && invoice.expiresAt ? (
          <Line label="Expires in">
            <Countdown until={invoice.expiresAt} />
          </Line>
        ) : null}
        <div className="flex flex-wrap gap-3 pt-2">
          <Link
            href={`/user-dashboard/sessions/${invoice.sessionId}`}
            className="text-primary hover:underline"
          >
            Session
          </Link>
          <Link
            href={`/user-dashboard/jobs/${invoice.jobId}`}
            className="text-primary hover:underline"
          >
            Job{invoice.job ? ` #${invoice.job.seq}` : ""}
          </Link>
        </div>
      </section>
    </div>
  );
}

/** The Phase 14 pay options in a modal: from the platform wallet, a connected wallet,
 * or a transfer (verify), plus Simulate in DEMO. */
export function PayInvoiceModal({
  invoiceId,
  onClose,
}: {
  invoiceId: string | null;
  onClose: () => void;
}) {
  const detail = useInvoiceDetail(invoiceId, 3_000);
  const chains = useChains();
  const meta = useMeta();
  const wallets = useWallets();
  const demo = meta.data?.networkMode === "LOCAL" || meta.data?.networkMode === "DEMO";
  const invoice = detail.data;
  const card = invoice
    ? invoiceCardData(invoice, chains.data?.find((c) => c.chain === invoice.chain)?.explorerTxUrl)
    : undefined;
  const payments = useInvoicePayments(
    (id) => (card && card.id === id ? card : undefined),
    () => void detail.refetch()
  );
  const [busy, setBusy] = useState(false);
  const platform = wallets.data?.platform.find(
    (w) => invoice && w.chain === invoice.chain && w.activationStatus === "ACTIVE"
  );

  return (
    <Modal
      open={invoiceId !== null}
      onOpenChange={(open) => !open && onClose()}
      title="Pay invoice"
      className="max-w-lg"
    >
      {!card || !invoice ? (
        <Skeleton className="h-48" />
      ) : (
        <div className="space-y-4">
          <InvoiceCard
            invoice={payments.view(card)}
            actions={payments.actions(card.id)}
            demo={demo}
          />
          {isOpenInvoice(invoice.status) && platform ? (
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border p-3 text-sm">
              <span className="flex items-center gap-2">
                <Wallet className="size-4 text-muted-foreground" />
                Your {chainName(platform.chain)} wallet ·{" "}
                <Money amount={platform.spendable} token={invoice.token} /> spendable
              </span>
              <Button
                size="sm"
                disabled={busy}
                onClick={async () => {
                  setBusy(true);
                  try {
                    const result = await payments.pay(invoice.invoiceId);
                    if (result.status === "SUBMITTED") {
                      toast.success("Paid from your wallet");
                      onClose();
                    } else {
                      toast(result.reason ?? "The payment needs your attention.");
                    }
                  } catch (err) {
                    toast.error(errorMessage(err));
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                Pay from wallet
              </Button>
            </div>
          ) : null}
        </div>
      )}
    </Modal>
  );
}

function Line({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-3">
      <span className="text-muted-foreground">{label}</span>
      <span className={cn("min-w-0 text-right")}>{children}</span>
    </div>
  );
}

function TxLink({ hash, href }: { hash: string; href?: string | null }) {
  return href ? (
    <a
      href={href}
      target="_blank"
      rel="noreferrer"
      className="inline-flex items-center gap-1 font-mono text-xs text-primary hover:underline"
    >
      {hash.slice(0, 10)}… <ExternalLink className="size-3" />
    </a>
  ) : (
    <span className="font-mono text-xs">{hash.slice(0, 10)}…</span>
  );
}
