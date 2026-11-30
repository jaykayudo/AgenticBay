"use client";

import { Accordion } from "@base-ui/react/accordion";
import { ChevronDown, ExternalLink } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";

import { formatDate, formatDateTime, pageFrom } from "@/components/dashboard/format";
import {
  EmptyState,
  ErrorState,
  FilterButton,
  type FilterField,
  Money,
  PageHeader,
  Pagination,
  Skeleton,
  StatusBadge,
  chainName,
} from "@/components/kit";
import { errorMessage } from "@/lib/api/errors";
import {
  type OwnerInvoiceDetail,
  type OwnerInvoicesQuery,
  useOwnerAgents,
  useOwnerInvoice,
  useOwnerInvoices,
} from "@/lib/api/owner";
import { useChains } from "@/lib/api/queries";

const PAGE_SIZE = 20;
const UUID = /^[0-9a-f-]{36}$/i;
const LEG_LABEL: Record<string, string> = {
  ESCROW_RELEASE: "Your payout",
  DISPUTE_RELEASE: "Your payout (dispute)",
  PRINCIPAL_RELEASE: "Principal to spend",
  PLATFORM_FEE: "Platform fee",
};

/** Invoices of the owner's agents (FE-27), as accordion rows. */
export function OwnerInvoices() {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const page = pageFrom(params);
  const jobId = params.get("job") ?? "";
  const query = {
    page,
    pageSize: PAGE_SIZE,
    agentId: params.get("agent") || undefined,
    jobId: UUID.test(jobId) ? jobId : undefined,
    status: params.get("status") || undefined,
    chain: params.get("chain") || undefined,
    minAmount: params.get("amount_min") || undefined,
    maxAmount: params.get("amount_max") || undefined,
    from: params.get("date_from") || undefined,
    to: params.get("date_to") || undefined,
  } as OwnerInvoicesQuery;
  const invoices = useOwnerInvoices(query);
  const agents = useOwnerAgents();
  const chains = useChains();

  const fields: FilterField[] = [
    { key: "amount", label: "Amount", type: "number-range", unit: "USDC" },
    {
      key: "agent",
      label: "Agent",
      type: "select",
      options: (agents.data ?? []).map((a) => ({ value: a.id, label: a.name })),
    },
    { key: "job", label: "Job id", type: "text", placeholder: "A job's id" },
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
  ];

  return (
    <div className="space-y-6">
      <PageHeader
        title="Invoices"
        description="What each job was billed and where the money went."
        actions={<FilterButton fields={fields} />}
      />
      {invoices.isPending ? (
        <Skeleton className="h-48 rounded-lg" />
      ) : invoices.isError ? (
        <ErrorState message={errorMessage(invoices.error)} onRetry={() => invoices.refetch()} />
      ) : invoices.data.items.length === 0 ? (
        <EmptyState
          title="No invoices yet"
          description="Invoices appear when your agents bill for a job."
        />
      ) : (
        <>
          <Accordion.Root className="divide-y rounded-lg border" aria-label="Invoices">
            {invoices.data.items.map((invoice) => (
              <Row key={invoice.id} invoice={invoice} />
            ))}
          </Accordion.Root>
          <Pagination
            page={page}
            pageSize={PAGE_SIZE}
            total={invoices.data.meta.total}
            onPageChange={(next) => {
              const search = new URLSearchParams(params);
              search.set("page", String(next));
              router.replace(`${pathname}?${search}`, { scroll: false });
            }}
          />
        </>
      )}
    </div>
  );
}

type Item = NonNullable<ReturnType<typeof useOwnerInvoices>["data"]>["items"][number];

function Row({ invoice }: { invoice: Item }) {
  const [open, setOpen] = useState(false);
  return (
    <Accordion.Item value={invoice.id} onOpenChange={setOpen} data-owner-invoice={invoice.id}>
      <Accordion.Header>
        <Accordion.Trigger className="group grid w-full grid-cols-[1fr_auto] items-center gap-x-4 gap-y-1 px-4 py-3 text-left text-sm hover:bg-muted/40 md:grid-cols-[6rem_minmax(0,1fr)_7rem_8rem_8rem_9rem_6rem_1rem]">
          <span className="font-medium">Job #{invoice.job?.seq ?? "—"}</span>
          <span className="truncate">{invoice.agent?.name}</span>
          <span className="text-muted-foreground">{invoice.client}</span>
          <Money amount={invoice.total} token={invoice.token} chain={invoice.chain} />
          <span title="Your payout">
            {invoice.payout ? (
              <Money amount={invoice.payout.amount} token={invoice.payout.token} />
            ) : (
              "—"
            )}
          </span>
          <span>
            <StatusBadge kind="invoice" status={invoice.status} />
          </span>
          <span className="text-muted-foreground">{formatDate(invoice.createdAt)}</span>
          <ChevronDown className="hidden size-4 transition-transform group-data-[panel-open]:rotate-180 md:block" />
        </Accordion.Trigger>
      </Accordion.Header>
      <Accordion.Panel className="overflow-hidden">
        {open ? <InvoicePanel invoiceId={invoice.id} /> : null}
      </Accordion.Panel>
    </Accordion.Item>
  );
}

function InvoicePanel({ invoiceId }: { invoiceId: string }) {
  const detail = useOwnerInvoice(invoiceId);
  if (detail.isPending) return <Skeleton className="m-4 h-32" />;
  if (detail.isError) return <ErrorState className="m-4" message={errorMessage(detail.error)} />;
  return (
    <div className="border-t bg-muted/20 px-4 py-4">
      <InvoiceBody invoice={detail.data} />
      <Link
        href={`/agent-dashboard/invoices/${invoiceId}`}
        className="mt-3 inline-block text-sm text-primary hover:underline"
      >
        Open the full page
      </Link>
    </div>
  );
}

/** Lines, fees, escrow, legs and refunds: the expanded row and the detail page. */
export function InvoiceBody({ invoice }: { invoice: OwnerInvoiceDetail }) {
  const t = invoice.token;
  return (
    <div className="grid gap-6 text-sm md:grid-cols-3">
      <section className="space-y-1.5">
        <h3 className="text-xs font-semibold tracking-wide text-muted-foreground uppercase">
          Lines
        </h3>
        {invoice.items.map((item, i) => (
          <Line key={i} label={item.kind === "PRINCIPAL" ? "Principal" : "Service fee"}>
            <Money amount={item.amount} token={t} />
          </Line>
        ))}
        <Line label="Platform fee">
          <Money amount={invoice.platformFee} token={t} />
        </Line>
        <Line label="Network fee">
          <Money amount={invoice.networkFee} token={t} />
        </Line>
        <Line label="Total">
          <Money amount={invoice.total} token={t} className="font-semibold" />
        </Line>
      </section>
      <section className="space-y-1.5">
        <h3 className="text-xs font-semibold tracking-wide text-muted-foreground uppercase">
          Escrow
        </h3>
        <Line label="Chain">{chainName(invoice.chain)}</Line>
        <Line label="Received">
          <Money amount={invoice.received} token={t} />
        </Line>
        {invoice.escrowAddress ? (
          <Line label="Escrow">
            <span className="font-mono text-xs">{invoice.escrowAddress}</span>
          </Line>
        ) : null}
        <Line label="Client">{invoice.client}</Line>
        {invoice.job ? (
          <Line label="Job">
            <Link
              href={`/agent-dashboard/jobs/${invoice.job.id}`}
              className="text-primary hover:underline"
            >
              #{invoice.job.seq} <code>{invoice.job.action}</code>
            </Link>
          </Line>
        ) : null}
      </section>
      <section className="space-y-1.5">
        <h3 className="text-xs font-semibold tracking-wide text-muted-foreground uppercase">
          Where it went
        </h3>
        {invoice.legs.length === 0 && invoice.refunds.length === 0 ? (
          <p className="text-muted-foreground">Nothing sent yet.</p>
        ) : null}
        {invoice.legs.map((leg, i) => (
          <Line key={i} label={LEG_LABEL[leg.kind] ?? leg.kind}>
            <span className="inline-flex items-center gap-2">
              <Money amount={leg.amount} token={t} />
              <StatusBadge kind="transfer" status={leg.status} />
              {leg.explorerUrl ? (
                <a
                  href={leg.explorerUrl}
                  target="_blank"
                  rel="noreferrer"
                  aria-label="Open the transaction"
                >
                  <ExternalLink className="size-3.5" />
                </a>
              ) : null}
            </span>
          </Line>
        ))}
        {invoice.refunds.map((r, i) => (
          <Line key={`r${i}`} label="Refund to the client">
            <span className="inline-flex items-center gap-2">
              <Money amount={r.amount} token={t} />
              <StatusBadge kind="transfer" status={r.status} />
            </span>
          </Line>
        ))}
        <Line label="Issued">{formatDateTime(invoice.createdAt)}</Line>
        {invoice.paidAt ? <Line label="Paid">{formatDateTime(invoice.paidAt)}</Line> : null}
      </section>
    </div>
  );
}

/** The full page of an invoice. */
export function OwnerInvoicePage({ invoiceId }: { invoiceId: string }) {
  const detail = useOwnerInvoice(invoiceId);
  if (detail.isError)
    return <ErrorState message="This invoice doesn't exist or isn't one of your agents'." />;
  if (!detail.data) return <Skeleton className="h-64 rounded-xl" />;
  const invoice = detail.data;
  return (
    <div className="space-y-6">
      <header className="space-y-2">
        <p className="text-sm text-muted-foreground">
          <Link href="/agent-dashboard/invoices" className="hover:underline">
            Invoices
          </Link>{" "}
          / {invoice.id.slice(0, 8)}
        </p>
        <h1 className="flex flex-wrap items-center gap-3 font-display text-3xl font-semibold">
          <Money amount={invoice.total} token={invoice.token} chain={invoice.chain} />
          <StatusBadge kind="invoice" status={invoice.status} />
        </h1>
        <p className="text-sm text-muted-foreground">
          {invoice.agent?.name} · Job #{invoice.job?.seq} · {invoice.client}
        </p>
      </header>
      <div className="rounded-2xl border bg-card p-5">
        <InvoiceBody invoice={invoice} />
      </div>
    </div>
  );
}

function Line({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-3">
      <span className="text-muted-foreground">{label}</span>
      <span className="min-w-0 text-right">{children}</span>
    </div>
  );
}
