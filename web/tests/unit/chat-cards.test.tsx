import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { FeedList, InvoiceCard } from "@/components/chat";
import {
  INVOICE_BASE,
  INVOICE_STATES,
  OTHER_EVENTS,
  SESSION_EVENTS,
} from "@/components/chat/fixtures";

describe("chat cards (D-87)", () => {
  it("renders the fixture session in order with a job header", () => {
    render(<FeedList events={SESSION_EVENTS} />);
    const items = screen.getAllByRole("listitem").filter((li) => li.dataset.kind);
    expect(items.map((li) => li.dataset.kind)).toEqual(SESSION_EVENTS.map((e) => e.kind));
    expect(screen.getByText("Job #1 · summarize")).toBeInTheDocument();
    expect(
      screen.getByText("Summarise this 40-page report and pull the key numbers")
    ).toBeInTheDocument();
  });

  it("renders every other card kind", () => {
    render(<FeedList events={OTHER_EVENTS} />);
    expect(screen.getByText("Approve this payment?")).toBeInTheDocument();
    expect(screen.getByText("Disputed · under review")).toBeInTheDocument();
    expect(screen.getByText(/Session closed · you ended it/)).toBeInTheDocument();
    // secrets stay masked
    expect(screen.queryByText("secret")).not.toBeInTheDocument();
  });

  it.each([
    ["To pay · user", "Connect wallet"],
    ["To pay · wallet connected", "Pay invoice"],
    ["Confirm in wallet", "Confirm in your wallet…"],
    ["Paying with agent", "Paying with your agent"],
    ["Waiting for approval", "Waiting for your approval"],
    ["Partly paid", "Verify remaining"],
    ["PAID", "Paid ✓"],
    ["DISBURSED", "Released to the agent"],
    ["REFUNDING", "Refund on its way"],
    ["REFUND_HELD", "Where should we send your refund?"],
  ])("invoice %s shows %s", (label, text) => {
    const state = INVOICE_STATES.find((s) => s.label === label)!;
    render(<InvoiceCard invoice={state.invoice} />);
    expect(screen.getByText(text)).toBeInTheDocument();
  });

  it("calls the injected actions", async () => {
    const onConnectWallet = vi.fn();
    const onVerify = vi.fn();
    render(
      <InvoiceCard
        invoice={{ ...INVOICE_BASE, payer: "user", phase: "idle" }}
        actions={{ onConnectWallet, onVerify }}
      />
    );
    await userEvent.click(screen.getByRole("button", { name: /Connect wallet/ }));
    await userEvent.click(screen.getByRole("button", { name: "Verify payment" }));
    expect(onConnectWallet).toHaveBeenCalledOnce();
    expect(onVerify).toHaveBeenCalledOnce();
  });

  it("shows the funded principal line", () => {
    render(<InvoiceCard invoice={{ ...INVOICE_BASE, principal: "100", total: "102.51" }} />);
    const card = screen.getByText("Principal").closest("div")!;
    expect(within(card).getByText("(Sent to the agent when paid)")).toBeInTheDocument();
  });
});
