"use client";

import { useState } from "react";

import { ErrorState, Skeleton, formatDecimal, toast } from "@/components/kit";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { errorMessage } from "@/lib/api/errors";
import { useLimits, useUpdateLimits } from "@/lib/api/queries";
import type { Limits } from "@/lib/api/types";

import { Toggle } from "./notifications-tab";

type Draft = Record<Exclude<keyof Limits, "autoPayEnabled">, string> & { autoPayEnabled: boolean };

const AMOUNT = /^\d+(\.\d{1,6})?$/;

function toDraft(limits: Limits): Draft {
  return {
    perJobLimit: limits.perJobLimit ?? "",
    dailyLimit: limits.dailyLimit ?? "",
    confirmAbove: limits.confirmAbove ?? "",
    autoPayEnabled: limits.autoPayEnabled,
    autoPayMaxPerJob: limits.autoPayMaxPerJob ?? "",
    autoPayMaxPerDay: limits.autoPayMaxPerDay ?? "",
  };
}

/** Compare decimal strings without floats: pad and compare lexically. */
export function compareDecimal(a: string, b: string): number {
  const [ai, af = ""] = a.split(".");
  const [bi, bf = ""] = b.split(".");
  const width = Math.max(ai.length, bi.length);
  const frac = Math.max(af.length, bf.length);
  const left = ai.padStart(width, "0") + af.padEnd(frac, "0");
  const right = bi.padStart(width, "0") + bf.padEnd(frac, "0");
  return left === right ? 0 : left > right ? 1 : -1;
}

/** Field errors: amounts are positive decimals and auto-pay stays within the limits. */
export function validateLimits(d: Draft): Record<string, string> {
  const errors: Record<string, string> = {};
  for (const key of [
    "perJobLimit",
    "dailyLimit",
    "confirmAbove",
    "autoPayMaxPerJob",
    "autoPayMaxPerDay",
  ] as const) {
    if (d[key] && !AMOUNT.test(d[key])) errors[key] = "Enter an amount like 25 or 12.50";
  }
  if (Object.keys(errors).length) return errors;
  if (d.perJobLimit && d.dailyLimit && compareDecimal(d.perJobLimit, d.dailyLimit) > 0)
    errors.perJobLimit = "Can't be above the daily limit";
  if (d.autoPayMaxPerJob && d.perJobLimit && compareDecimal(d.autoPayMaxPerJob, d.perJobLimit) > 0)
    errors.autoPayMaxPerJob = "Can't be above the per-job limit";
  if (d.autoPayMaxPerDay && d.dailyLimit && compareDecimal(d.autoPayMaxPerDay, d.dailyLimit) > 0)
    errors.autoPayMaxPerDay = "Can't be above the daily limit";
  return errors;
}

/** One plain sentence for what the settings mean. */
export function summarize(d: Draft): string {
  const parts: string[] = [];
  parts.push(
    d.dailyLimit
      ? `Your agent can spend up to ${formatDecimal(d.dailyLimit)} USDC a day`
      : "There's no daily limit"
  );
  if (d.perJobLimit) parts.push(`and ${formatDecimal(d.perJobLimit)} USDC on any one job`);
  let text = `${parts.join(" ")}.`;
  if (d.autoPayEnabled) {
    const caps = [
      d.autoPayMaxPerJob ? `${formatDecimal(d.autoPayMaxPerJob)} USDC per job` : null,
      d.autoPayMaxPerDay ? `${formatDecimal(d.autoPayMaxPerDay)} USDC a day` : null,
    ].filter(Boolean);
    text += caps.length
      ? ` Invoices up to ${caps.join(" and ")} are paid automatically.`
      : " Invoices within your limits are paid automatically.";
  } else {
    text += " You approve every invoice yourself.";
  }
  if (d.confirmAbove)
    text += ` Anything above ${formatDecimal(d.confirmAbove)} USDC always asks you first.`;
  return text;
}

export function PaymentsTab() {
  const limits = useLimits();
  if (limits.isPending) return <Skeleton className="h-72" />;
  if (limits.isError)
    return <ErrorState message={errorMessage(limits.error)} onRetry={() => limits.refetch()} />;
  return <PaymentsForm limits={limits.data} />;
}

function PaymentsForm({ limits }: { limits: Limits }) {
  const update = useUpdateLimits();
  const [draft, setDraft] = useState<Draft>(() => toDraft(limits));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const set = <K extends keyof Draft>(key: K, value: Draft[K]) =>
    setDraft((d) => ({ ...d, [key]: value }));

  const field = (
    key: Exclude<keyof Draft, "autoPayEnabled">,
    label: string,
    hint: string,
    disabled = false
  ) => (
    <div className="space-y-1.5">
      <Label htmlFor={key}>{label}</Label>
      <div className="relative">
        <Input
          id={key}
          inputMode="decimal"
          placeholder="No limit"
          value={draft[key]}
          disabled={disabled}
          aria-invalid={!!errors[key] || undefined}
          onChange={(e) => set(key, e.target.value.trim())}
          className="tabular h-9 pr-14"
        />
        <span className="absolute inset-y-0 right-3 flex items-center text-xs text-muted-foreground">
          USDC
        </span>
      </div>
      <p className={errors[key] ? "text-xs text-status-danger" : "text-xs text-muted-foreground"}>
        {errors[key] ?? hint}
      </p>
    </div>
  );

  return (
    <form
      className="max-w-2xl space-y-8"
      onSubmit={async (e) => {
        e.preventDefault();
        const found = validateLimits(draft);
        setErrors(found);
        if (Object.keys(found).length) return;
        try {
          const saved = await update.mutateAsync({
            perJobLimit: draft.perJobLimit || null,
            dailyLimit: draft.dailyLimit || null,
            confirmAbove: draft.confirmAbove || null,
            autoPayEnabled: draft.autoPayEnabled,
            autoPayMaxPerJob: draft.autoPayMaxPerJob || null,
            autoPayMaxPerDay: draft.autoPayMaxPerDay || null,
          });
          setDraft(toDraft(saved));
          toast.success("Payment settings saved");
        } catch (err) {
          toast.error(errorMessage(err));
        }
      }}
    >
      <div className="rounded-xl border bg-muted/40 p-4 text-sm" aria-live="polite">
        {summarize(draft)}
      </div>
      <fieldset className="space-y-4">
        <legend className="font-display text-lg font-semibold">Spending limits</legend>
        <div className="grid gap-4 sm:grid-cols-2">
          {field("dailyLimit", "Daily limit", "Most your agent spends in a day.")}
          {field("perJobLimit", "Per-job limit", "Most it spends on one job.")}
          {field("confirmAbove", "Always ask above", "Invoices above this always wait for you.")}
        </div>
      </fieldset>
      <fieldset className="space-y-4">
        <div className="flex items-center justify-between gap-4">
          <legend className="font-display text-lg font-semibold">Auto-pay</legend>
          <Toggle
            label="Auto-pay"
            checked={draft.autoPayEnabled}
            onChange={(v) => set("autoPayEnabled", v)}
          />
        </div>
        <p className="text-sm text-muted-foreground">
          Let your agent pay invoices without asking, within these caps. Payments go into escrow and
          are released only when you accept the work.
        </p>
        <div className="grid gap-4 sm:grid-cols-2">
          {field(
            "autoPayMaxPerJob",
            "Auto-pay per job",
            "Within the per-job limit.",
            !draft.autoPayEnabled
          )}
          {field(
            "autoPayMaxPerDay",
            "Auto-pay per day",
            "Within the daily limit.",
            !draft.autoPayEnabled
          )}
        </div>
      </fieldset>
      <div className="flex gap-2">
        <Button type="submit" disabled={update.isPending}>
          {update.isPending ? "Saving…" : "Save changes"}
        </Button>
        <Button
          type="button"
          variant="ghost"
          onClick={() => (setDraft(toDraft(limits)), setErrors({}))}
        >
          Reset
        </Button>
      </div>
    </form>
  );
}
