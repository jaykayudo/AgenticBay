import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { STATUS_MAPS, StatusBadge, statusEntry } from "@/components/kit/status-badge";

describe("StatusBadge", () => {
  it("maps backend statuses to a label and tone", () => {
    render(<StatusBadge kind="invoice" status="PAID" />);
    const badge = screen.getByText("Paid · in escrow").closest("span");
    expect(badge).toHaveAttribute("data-tone", "success");
  });

  it("reads an unknown status as muted, in words", () => {
    expect(statusEntry("job", "SOMETHING_NEW")).toEqual({ tone: "muted", label: "something new" });
  });

  it("covers every status the backend's job and invoice enums have", () => {
    expect(Object.keys(STATUS_MAPS.job)).toEqual(
      expect.arrayContaining([
        "CREATED",
        "IN_PROGRESS",
        "DELIVERED",
        "SETTLED",
        "FAILED",
        "DISPUTED",
      ])
    );
    expect(Object.keys(STATUS_MAPS.invoice)).toEqual(
      expect.arrayContaining(["PENDING", "PAID", "DISBURSED", "REFUNDED", "REFUND_HELD"])
    );
  });
});
