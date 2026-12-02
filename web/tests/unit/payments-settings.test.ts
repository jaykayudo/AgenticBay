import { describe, expect, it } from "vitest";

import { compareDecimal, summarize, validateLimits } from "@/components/settings/payments-tab";

const base = {
  perJobLimit: "",
  dailyLimit: "",
  confirmAbove: "",
  autoPayEnabled: false,
  autoPayMaxPerJob: "",
  autoPayMaxPerDay: "",
};

describe("payment settings", () => {
  it("compares decimal strings without floats", () => {
    expect(compareDecimal("10", "9.99")).toBe(1);
    expect(compareDecimal("0.1", "0.10")).toBe(0);
    expect(compareDecimal("2.5", "12")).toBe(-1);
  });

  it("keeps auto-pay caps within the limits", () => {
    expect(validateLimits({ ...base, perJobLimit: "10", autoPayMaxPerJob: "12" })).toEqual({
      autoPayMaxPerJob: "Can't be above the per-job limit",
    });
    expect(
      validateLimits({ ...base, dailyLimit: "50", perJobLimit: "60" }).perJobLimit
    ).toBeDefined();
    expect(validateLimits({ ...base, dailyLimit: "abc" }).dailyLimit).toMatch(/amount/);
  });

  it("explains the settings in one paragraph", () => {
    expect(
      summarize({ ...base, dailyLimit: "50", autoPayEnabled: true, autoPayMaxPerJob: "5" })
    ).toBe(
      "Your agent can spend up to 50 USDC a day. Invoices up to 5 USDC per job are paid automatically."
    );
  });
});
