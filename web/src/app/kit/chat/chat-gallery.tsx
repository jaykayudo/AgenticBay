"use client";

import Link from "next/link";

import { FeedList, InvoiceCard } from "@/components/chat";
import { INVOICE_STATES, OTHER_EVENTS, SESSION_EVENTS } from "@/components/chat/fixtures";
import { PageHeader, toast } from "@/components/kit";
import { ThemeToggle } from "@/components/shell/theme-toggle";

const handlers = {
  demo: true,
  invoice: () => ({
    onConnectWallet: () => toast("Connect wallet"),
    onPay: () => toast("Pay invoice"),
    onVerify: () => toast("Verify payment"),
    onSimulate: () => toast("Simulate payment"),
    onSaveRefundAddress: (a: string) => toast(`Refund to ${a}`),
  }),
  job: () => ({ onAccept: () => toast("Accept"), onDispute: () => toast("Dispute") }),
  onPickChain: (c: string) => toast(`Pay on ${c}`),
  onAnswer: (a: string) => toast(a),
};

export function ChatGallery() {
  return (
    <div className="mx-auto max-w-5xl space-y-10 px-4 py-10 sm:px-6">
      <PageHeader
        title="Chat cards"
        description="The session feed's cards with fixture data; the how-it-works animation uses the same components."
        actions={
          <>
            <Link href="/kit" className="text-sm text-primary underline underline-offset-2">
              Component kit
            </Link>
            <ThemeToggle />
          </>
        }
      />
      <section className="space-y-4">
        <h2 className="font-display text-xl font-semibold">A whole session</h2>
        <div className="rounded-2xl border bg-muted/30 p-4 sm:p-6">
          <FeedList events={SESSION_EVENTS} handlers={handlers} />
        </div>
      </section>
      <section className="space-y-4">
        <h2 className="font-display text-xl font-semibold">Invoice states</h2>
        <div className="grid gap-4 md:grid-cols-2">
          {INVOICE_STATES.map(({ label, invoice }) => (
            <div key={label} className="space-y-1.5">
              <p className="text-xs font-semibold text-muted-foreground uppercase">{label}</p>
              <InvoiceCard invoice={invoice} actions={handlers.invoice()} demo />
            </div>
          ))}
        </div>
      </section>
      <section className="space-y-4">
        <h2 className="font-display text-xl font-semibold">Every other card</h2>
        <div className="rounded-2xl border bg-muted/30 p-4 sm:p-6">
          <FeedList events={OTHER_EVENTS} handlers={handlers} />
        </div>
      </section>
    </div>
  );
}
