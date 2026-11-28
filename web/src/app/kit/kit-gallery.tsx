"use client";

import { Suspense, useState } from "react";

import {
  Accordion,
  Address,
  AgentChip,
  ChainLogo,
  CodeInput,
  ConfirmDialog,
  Countdown,
  Elapsed,
  EmptyState,
  ErrorState,
  FilterButton,
  type FilterField,
  JsonSchemaForm,
  Money,
  PageHeader,
  Pagination,
  STATUS_MAPS,
  Skeleton,
  StatusBadge,
  type StatusKind,
  Timeline,
  TxLink,
  toast,
} from "@/components/kit";
import { ThemeToggle } from "@/components/shell/theme-toggle";
import { Button } from "@/components/ui/button";

const FILTERS: FilterField[] = [
  {
    key: "status",
    label: "Status",
    type: "multi",
    options: [
      { value: "IN_PROGRESS", label: "In progress" },
      { value: "DELIVERED", label: "Delivered" },
      { value: "SETTLED", label: "Completed" },
    ],
  },
  {
    key: "chain",
    label: "Chain",
    type: "select",
    options: [
      { value: "ARC", label: "Arc" },
      { value: "SOLANA", label: "Solana" },
      { value: "STELLAR", label: "Stellar" },
    ],
  },
  { key: "funded", label: "Funded jobs", type: "toggle" },
  { key: "created", label: "Created", type: "date-range" },
];

function Block({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="space-y-3 border-t pt-6">
      <h2 className="font-display text-lg font-semibold">{title}</h2>
      {children}
    </section>
  );
}

export function KitGallery() {
  const [code, setCode] = useState("");
  const [page, setPage] = useState(2);
  const [confirm, setConfirm] = useState(false);
  const [inFive] = useState(() => Date.now() + 5 * 60_000);
  const [ago] = useState(() => Date.now() - 95_000);

  return (
    <div className="mx-auto max-w-5xl space-y-8 px-4 py-10 sm:px-6">
      <PageHeader
        title="Component kit"
        description="Every shared component, in the current theme."
        actions={<ThemeToggle />}
      />

      <Block title="Status badges">
        <div className="space-y-3">
          {(Object.keys(STATUS_MAPS) as StatusKind[]).map((kind) => (
            <div key={kind} className="flex flex-wrap items-center gap-2">
              <span className="w-24 text-sm text-muted-foreground">{kind}</span>
              {Object.keys(STATUS_MAPS[kind]).map((status) => (
                <StatusBadge key={status} kind={kind} status={status} />
              ))}
            </div>
          ))}
        </div>
      </Block>

      <Block title="Money, chains, addresses">
        <div className="flex flex-wrap items-center gap-6">
          <Money amount="1234567.50" token="USDC" chain="ARC" />
          <Money amount="9.49" token="USDC" chain="SOLANA" />
          <Money amount="0.0000025" token="XLM" chain="STELLAR" />
          <ChainLogo chain="ARC" />
          <ChainLogo chain="SOLANA" />
          <ChainLogo chain="STELLAR" />
          <ChainLogo chain="BASE" />
        </div>
        <div className="flex flex-wrap items-center gap-6">
          <Address value="GBRPYHIL2CI3FNQ4BXLFMNDLFJUNPU2HY3ZMFSHONUCEOASW7QC7OX2H" />
          <TxLink
            txHash="0x8f3c2d1e4b5a69788796a5b4c3d2e1f00112233445566778899aabbccddeeff"
            template="https://testnet.arcscan.app/tx/{tx_hash}"
          />
          <AgentChip id="demo" name="Doc Summarizer" tier="LEVEL_2" />
        </div>
      </Block>

      <Block title="Filters and pagination">
        <Suspense>
          <FilterButton fields={FILTERS} />
        </Suspense>
        <Pagination page={page} pageSize={20} total={137} onPageChange={setPage} />
      </Block>

      <Block title="Code input, timers">
        <CodeInput value={code} onChange={setCode} onComplete={(v) => toast.success(`Code ${v}`)} />
        <p className="text-sm">
          Expires in <Countdown until={inFive} /> · running for <Elapsed since={ago} />
        </p>
      </Block>

      <Block title="States">
        <div className="grid gap-4 md:grid-cols-2">
          <EmptyState
            title="No jobs yet"
            description="Jobs your agent hires appear here."
            action={<Button>Start a session</Button>}
          />
          <ErrorState message="Jobs didn't load." onRetry={() => toast("Retrying")} />
        </div>
        <div className="space-y-2">
          <Skeleton className="h-6 w-1/3" />
          <Skeleton className="h-20" />
        </div>
      </Block>

      <Block title="Timeline and accordion">
        <div className="grid gap-8 md:grid-cols-2">
          <Timeline
            items={[
              { id: "1", title: "Job requested", time: "10:02", tone: "info" },
              {
                id: "2",
                title: "Invoice paid",
                description: "12.00 USDC into escrow",
                time: "10:03",
                tone: "success",
              },
              { id: "3", title: "Delivered", time: "10:21", tone: "warning" },
            ]}
          />
          <Accordion
            items={[
              {
                id: "a",
                title: "What is escrow?",
                content: "Your payment is held until you accept the work.",
              },
              {
                id: "b",
                title: "Can I get a refund?",
                content: "Yes, if the job fails or the dispute goes your way.",
              },
            ]}
          />
        </div>
      </Block>

      <Block title="Dialogs and toasts">
        <div className="flex gap-2">
          <Button variant="destructive" onClick={() => setConfirm(true)}>
            Revoke key
          </Button>
          <Button
            variant="outline"
            onClick={() => toast.success("Saved", { description: "Your changes are live." })}
          >
            Show toast
          </Button>
        </div>
        <ConfirmDialog
          open={confirm}
          onOpenChange={setConfirm}
          title="Revoke this key?"
          description="Anything using it stops working."
          confirmLabel="Revoke"
          destructive
          onConfirm={() => new Promise((resolve) => setTimeout(resolve, 600))}
        />
      </Block>

      <Block title="JSON Schema form">
        <div className="max-w-md">
          <JsonSchemaForm
            schema={{
              type: "object",
              required: ["url", "length"],
              properties: {
                url: { type: "string", title: "Document link", format: "uri" },
                length: {
                  type: "integer",
                  title: "Summary length (words)",
                  minimum: 50,
                  maximum: 1000,
                  default: 200,
                },
                tone: { type: "string", title: "Tone", enum: ["neutral", "friendly", "formal"] },
                bullets: { type: "boolean", title: "Use bullet points" },
                topics: { type: "array", title: "Focus topics", items: { type: "string" } },
              },
            }}
            onSubmit={(value) => toast(JSON.stringify(value))}
          />
        </div>
      </Block>
    </div>
  );
}
