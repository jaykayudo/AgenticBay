"use client";

import { Dialog } from "@base-ui/react/dialog";
import { FlaskConical, X } from "lucide-react";
import { useState } from "react";

import { toast } from "@/components/kit";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { errorMessage } from "@/lib/api/errors";
import { simulator, useInvoiceActions, useMeta } from "@/lib/api/queries";
import { useDemoSession } from "@/lib/session/demo-store";

type Chain = "ARC" | "SOLANA" | "STELLAR";
const SCENARIOS = [
  { value: "full", label: "Full amount" },
  { value: "partial", label: "Partial" },
  { value: "overpay", label: "Overpay" },
  { value: "late", label: "Late (after expiry)" },
] as const;

/** LOCAL and DEMO only (D-70): pay invoices, fund wallets and open trustlines by hand. */
export function DemoDrawer() {
  const meta = useMeta();
  const [open, setOpen] = useState(false);
  const show = meta.data?.networkMode === "LOCAL" || meta.data?.networkMode === "DEMO";
  if (!show) return null;
  return (
    <Dialog.Root open={open} onOpenChange={(next) => setOpen(next)}>
      <Dialog.Trigger
        aria-label="Demo tools"
        className="inline-flex h-9 items-center gap-1.5 rounded-lg px-2.5 text-sm font-medium text-status-warning hover:bg-status-warning/10"
      >
        <FlaskConical className="size-4" /> <span className="hidden sm:inline">Demo</span>
      </Dialog.Trigger>
      <Dialog.Portal>
        <Dialog.Backdrop className="fixed inset-0 z-50 bg-black/30" />
        <Dialog.Popup className="fixed inset-y-0 right-0 z-50 w-full max-w-md overflow-y-auto border-l bg-background p-6 shadow-xl">
          <div className="flex items-center justify-between">
            <Dialog.Title className="font-display text-xl font-semibold">Demo tools</Dialog.Title>
            <Dialog.Close
              aria-label="Close"
              className="inline-flex size-8 items-center justify-center rounded-md hover:bg-muted"
            >
              <X className="size-4" />
            </Dialog.Close>
          </div>
          <Dialog.Description className="mt-1 text-sm text-muted-foreground">
            Simulated chains only ({meta.data?.networkMode}). Nothing here moves real money.
          </Dialog.Description>
          <div className="mt-6 space-y-8">
            <SimulatePayment />
            <FundWallet />
            <Trustline />
          </div>
        </Dialog.Popup>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="space-y-3">
      <h3 className="font-semibold">{title}</h3>
      {children}
    </section>
  );
}

function SimulatePayment() {
  const invoices = useDemoSession((s) => s.invoices);
  const actions = useInvoiceActions();
  const [invoiceId, setInvoiceId] = useState("");
  const [scenario, setScenario] = useState<(typeof SCENARIOS)[number]["value"]>("full");
  const [amount, setAmount] = useState("");
  const [from, setFrom] = useState("");
  const [busy, setBusy] = useState(false);
  const chosen = invoices.find((i) => i.id === invoiceId) ?? (invoiceId ? null : invoices[0]);

  return (
    <Section title="Simulate a payment">
      <div className="space-y-1.5">
        <Label htmlFor="demo-invoice">Invoice</Label>
        {invoices.length ? (
          <select
            id="demo-invoice"
            value={chosen?.id ?? ""}
            onChange={(e) => setInvoiceId(e.target.value)}
            className="h-9 w-full rounded-lg border bg-background px-2 text-sm"
          >
            {invoices.map((i) => (
              <option key={i.id} value={i.id}>
                #{i.id.slice(0, 8)} · {i.total} {i.token} · {i.chain}
              </option>
            ))}
          </select>
        ) : (
          <Input
            id="demo-invoice"
            placeholder="Invoice id"
            value={invoiceId}
            onChange={(e) => setInvoiceId(e.target.value.trim())}
          />
        )}
      </div>
      <div className="flex flex-wrap gap-2" role="radiogroup" aria-label="Scenario">
        {SCENARIOS.map((s) => (
          <button
            key={s.value}
            type="button"
            role="radio"
            aria-checked={scenario === s.value}
            onClick={() => setScenario(s.value)}
            className="rounded-full border px-3 py-1 text-sm aria-checked:border-primary aria-checked:bg-primary/10 aria-checked:text-primary"
          >
            {s.label}
          </button>
        ))}
      </div>
      {scenario === "partial" || scenario === "overpay" ? (
        <div className="space-y-1.5">
          <Label htmlFor="demo-amount">Amount</Label>
          <Input
            id="demo-amount"
            inputMode="decimal"
            value={amount}
            onChange={(e) => setAmount(e.target.value)}
          />
        </div>
      ) : null}
      <div className="space-y-1.5">
        <Label htmlFor="demo-from">From address (optional)</Label>
        <Input
          id="demo-from"
          value={from}
          onChange={(e) => setFrom(e.target.value.trim())}
          placeholder="A random sender"
        />
      </div>
      <Button
        disabled={busy}
        onClick={async () => {
          setBusy(true);
          try {
            const target =
              chosen ??
              (invoiceId
                ? await actions.paymentRequest(invoiceId).then((r) => ({
                    id: invoiceId,
                    chain: r.chain,
                    payTo: r.address,
                    memo: r.toRef,
                    total: r.amount,
                    received: null,
                  }))
                : null);
            if (!target?.payTo) throw new Error("Pick an open invoice.");
            const remaining = target.total;
            await simulator().deposit({
              chain: target.chain as Chain,
              to_address: target.payTo,
              to_ref: target.memo ?? "",
              amount:
                scenario === "partial" || scenario === "overpay" ? amount || remaining : remaining,
              from_address: from || null,
              scenario: scenario === "late" ? "late" : null,
            });
            await actions.hint(target.id);
            toast.success("Payment simulated");
          } catch (err) {
            toast.error(errorMessage(err));
          } finally {
            setBusy(false);
          }
        }}
      >
        Simulate payment
      </Button>
    </Section>
  );
}

function FundWallet() {
  const [chain, setChain] = useState<Chain>("ARC");
  const [address, setAddress] = useState("");
  const [token, setToken] = useState<"USDC" | "SOL" | "XLM">("USDC");
  const [amount, setAmount] = useState("100");
  return (
    <Section title="Fund a wallet">
      <div className="grid grid-cols-3 gap-2">
        <select
          aria-label="Chain"
          value={chain}
          onChange={(e) => setChain(e.target.value as Chain)}
          className="h-9 rounded-lg border bg-background px-2 text-sm"
        >
          <option value="ARC">Arc</option>
          <option value="SOLANA">Solana</option>
          <option value="STELLAR">Stellar</option>
        </select>
        <select
          aria-label="Token"
          value={token}
          onChange={(e) => setToken(e.target.value as typeof token)}
          className="h-9 rounded-lg border bg-background px-2 text-sm"
        >
          <option value="USDC">USDC</option>
          <option value="SOL">SOL</option>
          <option value="XLM">XLM</option>
        </select>
        <Input aria-label="Amount" value={amount} onChange={(e) => setAmount(e.target.value)} />
      </div>
      <Input
        aria-label="Address"
        placeholder="Address"
        value={address}
        onChange={(e) => setAddress(e.target.value.trim())}
      />
      <Button
        variant="outline"
        onClick={() =>
          simulator()
            .fund({ chain, address, token, amount })
            .then(() => toast.success("Funded"))
            .catch((err) => toast.error(errorMessage(err)))
        }
      >
        Fund
      </Button>
    </Section>
  );
}

function Trustline() {
  const [address, setAddress] = useState("");
  return (
    <Section title="Open a Stellar trustline">
      <Input
        aria-label="Stellar address"
        placeholder="G…"
        value={address}
        onChange={(e) => setAddress(e.target.value.trim())}
      />
      <Button
        variant="outline"
        onClick={() =>
          simulator()
            .trustline(address)
            .then(() => toast.success("Trustline opened"))
            .catch((err) => toast.error(errorMessage(err)))
        }
      >
        Open trustline
      </Button>
    </Section>
  );
}
