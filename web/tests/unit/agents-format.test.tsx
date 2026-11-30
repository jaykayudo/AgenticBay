import { describe, expect, it } from "vitest";

import { effectiveCap } from "@/components/agents/agent-detail";
import { priceText, ratingText, successPercent, trimDecimal } from "@/components/agents/format";
import type { AgentAction } from "@/lib/api/types";

describe("agent formatting", () => {
  it("reads success rates as percentages or fractions", () => {
    expect(successPercent("97.50")).toBe(97.5);
    expect(successPercent("0.9")).toBe(90);
    expect(successPercent(null)).toBe(0);
    expect(successPercent("250")).toBe(100);
  });

  it("describes prices", () => {
    expect(priceText({ min: "2.500000", max: "6.000000", token: "USDC", quoted: false })).toBe(
      "from 2.5 USDC"
    );
    expect(priceText({ min: "1.20", max: "1.20", token: "USDC", quoted: false })).toBe("1.2 USDC");
    expect(priceText({ min: null, max: null, token: "USDC", quoted: true })).toBe("Quoted");
    expect(priceText(null, "0.300000")).toBe("from 0.3 USDC");
    expect(trimDecimal("10.000")).toBe("10");
    expect(ratingText("0")).toBe("New");
    expect(ratingText("4.75")).toBe("4.8");
  });

  it("caps funding at the smaller of the action and the tier", () => {
    const action = { funding: { max_principal: "200" } } as unknown as AgentAction;
    expect(effectiveCap(action, "150.00")).toBe("150");
    expect(effectiveCap(action, "500")).toBe("200");
    expect(effectiveCap(action, null)).toBe("200");
    expect(effectiveCap({ funding: null } as unknown as AgentAction, "500")).toBe("500");
  });
});
