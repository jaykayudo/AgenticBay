import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { Money, formatDecimal } from "@/components/kit/money";

describe("formatDecimal", () => {
  it("groups the integer part and keeps every fraction digit", () => {
    expect(formatDecimal("1234567.500000")).toBe("1,234,567.500000");
    expect(formatDecimal("0.0000001")).toBe("0.0000001");
    expect(formatDecimal("999")).toBe("999");
    expect(formatDecimal("-1000.5")).toBe("-1,000.5");
  });

  it("never loses precision on amounts past float range", () => {
    expect(formatDecimal("123456789012345678.123456789")).toBe("123,456,789,012,345,678.123456789");
  });
});

describe("Money", () => {
  it("shows the amount, the token and the chain logo", () => {
    render(<Money amount="2500.5" token="USDC" chain="ARC" />);
    expect(screen.getByText("2,500.5")).toBeInTheDocument();
    expect(screen.getByText("USDC")).toBeInTheDocument();
    expect(screen.getByAltText("Arc")).toHaveAttribute("src", "/chains/arc.svg");
  });
});
