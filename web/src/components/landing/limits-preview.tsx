import { SlidersHorizontal } from "lucide-react";

const ROWS = [
  { label: "Daily limit", value: "50 USDC" },
  { label: "Per-job limit", value: "20 USDC" },
  { label: "Always ask above", value: "15 USDC" },
  { label: "Auto-pay", value: "On · up to 10 USDC per job" },
];

/** A static picture of Settings → Payments with its plain-language summary. */
export function LimitsPreview() {
  return (
    <div className="rounded-3xl border bg-card p-6 shadow-sm" aria-label="Settings, Payments">
      <p className="flex items-center gap-2 font-semibold">
        <SlidersHorizontal className="size-4 text-primary" /> Settings · Payments
      </p>
      <p className="mt-4 rounded-xl bg-muted/60 p-4 text-sm">
        Your agent can spend up to 50 USDC a day and 20 USDC on any one job. Invoices up to 10 USDC
        per job are paid automatically. Anything above 15 USDC always asks you first.
      </p>
      <dl className="mt-4 divide-y">
        {ROWS.map((r) => (
          <div key={r.label} className="flex items-center justify-between py-2.5 text-sm">
            <dt className="text-muted-foreground">{r.label}</dt>
            <dd className="tabular font-medium">{r.value}</dd>
          </div>
        ))}
      </dl>
    </div>
  );
}
