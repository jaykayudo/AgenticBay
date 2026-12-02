import type { PriceRange } from "@/lib/api/types";

/** Success rate as 0–100 (the backend stores a percentage; a 0–1 fraction is accepted). */
export function successPercent(value: string | number | null | undefined): number {
  const n = Number(value ?? 0);
  if (!Number.isFinite(n) || n <= 0) return 0;
  return Math.min(100, n <= 1 ? n * 100 : n);
}

/** Trim trailing zeros from a decimal string ("2.500000" → "2.5"). */
export function trimDecimal(value: string): string {
  return value.includes(".") ? value.replace(/\.?0+$/, "") : value;
}

/** "from 2.5 USDC", "2.5 – 6 USDC", "Quoted" (research 21). */
export function priceText(
  range: PriceRange | null | undefined,
  startingPrice?: string | null
): string {
  if (range?.min) {
    const min = trimDecimal(range.min);
    const max = range.max ? trimDecimal(range.max) : min;
    return min === max ? `${min} ${range.token}` : `from ${min} ${range.token}`;
  }
  if (range?.quoted) return "Quoted";
  if (startingPrice) return `from ${trimDecimal(startingPrice)} USDC`;
  return "Quoted";
}

export function ratingText(value: string | number | null | undefined): string {
  const n = Number(value ?? 0);
  return n > 0 ? n.toFixed(1) : "New";
}

export function tierLabel(tier: string | null | undefined): string {
  return tier ? tier.replace("LEVEL_", "Level ") : "Level 1";
}
