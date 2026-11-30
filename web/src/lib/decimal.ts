/**
 * Decimal strings from the backend ("2.5", "0.000001") added, subtracted and compared
 * without floating point (D-85). Seven places covers every token we list (Stellar's 7).
 */
const PLACES = 7;

function scaled(value: string | null | undefined): bigint {
  const text = (value ?? "0").trim() || "0";
  const negative = text.startsWith("-");
  const [whole, fraction = ""] = (negative ? text.slice(1) : text).split(".");
  const units = BigInt((whole || "0") + fraction.padEnd(PLACES, "0").slice(0, PLACES));
  return negative ? -units : units;
}

function text(units: bigint): string {
  const negative = units < BigInt(0);
  const digits = (negative ? -units : units).toString().padStart(PLACES + 1, "0");
  const whole = digits.slice(0, -PLACES);
  const fraction = digits.slice(-PLACES).replace(/0+$/, "");
  return `${negative ? "-" : ""}${whole}${fraction ? `.${fraction}` : ""}`;
}

/** a + b + … */
export function addDecimals(...values: (string | null | undefined)[]): string {
  return text(values.reduce((sum, v) => sum + scaled(v), BigInt(0)));
}

/** a − b, never below zero. */
export function subDecimals(a: string, b: string | null | undefined): string {
  const diff = scaled(a) - scaled(b);
  return text(diff < BigInt(0) ? BigInt(0) : diff);
}

/** −1, 0 or 1. */
export function compareDecimals(a: string, b: string): number {
  const diff = scaled(a) - scaled(b);
  return diff === BigInt(0) ? 0 : diff < BigInt(0) ? -1 : 1;
}

/** Whether the string is a non-negative decimal ("1", "0.5"). */
export function isDecimal(value: string): boolean {
  return /^(0|[1-9]\d*)(\.\d+)?$/.test(value.trim());
}

export function isZero(value: string | null | undefined): boolean {
  return scaled(value) === BigInt(0);
}
