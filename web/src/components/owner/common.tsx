"use client";

import { cn } from "@/lib/utils";

/** "LEVEL_2" → "Level 2". */
export function tierLabel(tier: string): string {
  return tier.replace(/^LEVEL_/i, "Level ").replaceAll("_", " ");
}

export const TIERS = ["LEVEL_1", "LEVEL_2", "LEVEL_3", "LEVEL_4", "LEVEL_5"] as const;

export function TierBadge({ tier, className }: { tier: string; className?: string }) {
  return (
    <span
      className={cn(
        "inline-flex items-center rounded-full bg-primary/10 px-2 py-0.5 text-xs font-semibold text-primary",
        className
      )}
    >
      {tierLabel(tier)}
    </span>
  );
}

/** Health from the last check: a dot and how long ago. */
export function HealthDot({
  status,
  checkedAt,
  failures,
}: {
  status?: string | null;
  checkedAt?: string | null;
  failures?: number;
}) {
  const healthy = status === "healthy" && !failures;
  const label = !checkedAt
    ? "Not checked yet"
    : healthy
      ? "Healthy"
      : `Unhealthy (${status ?? "unreachable"})`;
  return (
    <span className="inline-flex items-center gap-1.5 text-xs text-muted-foreground">
      <span
        aria-hidden
        className={cn(
          "size-2 rounded-full",
          !checkedAt ? "bg-status-muted" : healthy ? "bg-status-success" : "bg-status-danger"
        )}
      />
      {label}
      {checkedAt ? ` · ${ago(checkedAt)}` : ""}
    </span>
  );
}

function ago(when: string): string {
  const minutes = Math.max(0, Math.round((Date.now() - new Date(when).getTime()) / 60_000));
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  return hours < 48 ? `${hours} h ago` : `${Math.round(hours / 24)} d ago`;
}
