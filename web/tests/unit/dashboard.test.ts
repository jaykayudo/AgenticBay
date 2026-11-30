import { describe, expect, it } from "vitest";

import { explorerAddress, tokenPage } from "@/components/dashboard/wallet/common";
import { addressShapeOk, memoProblem } from "@/components/dashboard/wallet/withdraw-modal";
import { applyFilters, countActive, type FilterField, readFilters } from "@/components/kit/filters";
import { addDecimals, compareDecimals, isDecimal, isZero, subDecimals } from "@/lib/decimal";
import { type InvoiceDetail, invoiceCardData } from "@/lib/invoices";

describe("decimal strings (D-85)", () => {
  it("adds, subtracts and compares without floats", () => {
    expect(addDecimals("0.1", "0.2")).toBe("0.3");
    expect(addDecimals("2.5", null, "0.0000001")).toBe("2.5000001");
    expect(addDecimals()).toBe("0");
    expect(subDecimals("2.51", "1")).toBe("1.51");
    expect(subDecimals("1", "2")).toBe("0");
    expect(compareDecimals("10", "9.9999999")).toBe(1);
    expect(compareDecimals("1.50", "1.5")).toBe(0);
    expect(isDecimal("01")).toBe(false);
    expect(isDecimal("0.5")).toBe(true);
    expect(isZero("0.000")).toBe(true);
  });
});

describe("filters in the URL", () => {
  const fields: FilterField[] = [
    { key: "date", label: "Date", type: "date-range", singleDay: true },
    { key: "amount", label: "Amount", type: "number-range" },
    { key: "agent", label: "Agent", type: "search-select", options: [] },
    { key: "status", label: "Status", type: "select", options: [] },
  ];

  it("reads, counts and writes every kind of field, resetting the page", () => {
    const params = new URLSearchParams(
      "date_from=2026-11-01&date_to=2026-11-01&amount_max=5&page=3&other=x"
    );
    const values = readFilters(params, fields);
    expect(values).toEqual({ date_from: "2026-11-01", date_to: "2026-11-01", amount_max: "5" });
    expect(countActive(values, fields)).toBe(2);
    const next = new URLSearchParams(
      applyFilters(params, fields, { amount_min: "1", agent: "a1", status: "active" })
    );
    expect(Object.fromEntries(next)).toEqual({
      amount_min: "1",
      agent: "a1",
      status: "active",
      other: "x",
    });
  });
});

describe("an invoice from the API as the chat's invoice card", () => {
  const invoice = {
    invoiceId: "inv-1",
    jobId: "job-1",
    sessionId: "s1",
    agentId: "a1",
    chain: "STELLAR",
    token: "USDC",
    status: "PENDING",
    total: "3.6",
    totalBase: "36000000",
    received: "0",
    receivedBase: "0",
    networkFee: "0.1",
    platformFee: "0.25",
    principal: "1",
    items: [
      { kind: "SERVICE_FEE", amount: "2.5" },
      { kind: "PRINCIPAL", amount: "1" },
    ],
    depositTarget: { address: "GESCROW", toRef: "42" },
    expiresAt: "2026-12-01T00:00:00Z",
    detectedAt: "2026-11-30T10:00:00Z",
    refunds: [],
    deposits: [],
  } as unknown as InvoiceDetail;

  it("maps fees, the deposit target and a seen payment", () => {
    expect(invoiceCardData(invoice, "https://x/tx/{tx_hash}")).toMatchObject({
      id: "inv-1",
      serviceFee: "2.5",
      principal: "1",
      received: null,
      payTo: "GESCROW",
      memo: "42",
      payer: "user",
      phase: "seen",
      explorerTx: "https://x/tx/{tx_hash}",
    });
    expect(invoiceCardData({ ...invoice, status: "PAID", principal: "0" }).phase).toBe("idle");
    expect(invoiceCardData({ ...invoice, principal: "0" }).principal).toBeNull();
  });
});

describe("withdraw checks", () => {
  it("knows each chain's address shape", () => {
    expect(addressShapeOk("ARC", "0x" + "ab".repeat(20))).toBe(true);
    expect(addressShapeOk("ARC", "0x123")).toBe(false);
    expect(addressShapeOk("SOLANA", "11111111111111111111111111111112")).toBe(true);
    expect(addressShapeOk("SOLANA", "0OIl")).toBe(false);
    expect(addressShapeOk("STELLAR", "G" + "A".repeat(55))).toBe(true);
    expect(addressShapeOk("STELLAR", "G" + "A".repeat(10))).toBe(false);
  });

  it("checks Stellar memos like the backend", () => {
    expect(memoProblem("")).toBeNull();
    expect(memoProblem("123456")).toBeNull();
    expect(memoProblem("18446744073709551616")).toMatch(/memo id/);
    expect(memoProblem("exchange ref 7")).toBeNull();
    expect(memoProblem("x".repeat(29))).toMatch(/28 bytes/);
    expect(memoProblem("é".repeat(15))).toMatch(/28 bytes/);
  });

  it("links to the address on a real chain only", () => {
    const base = {
      chain: "STELLAR",
      simulated: false,
      explorerTxUrl: "https://stellar.expert/explorer/testnet/tx/{tx_hash}",
    };
    expect(explorerAddress(base as never, "GABC")).toBe(
      "https://stellar.expert/explorer/testnet/account/GABC"
    );
    expect(explorerAddress({ ...base, chain: "SOLANA" } as never, "So1")).toBe(
      "https://stellar.expert/explorer/testnet/address/So1"
    );
    expect(explorerAddress({ ...base, simulated: true } as never, "GABC")).toBeNull();
    expect(tokenPage("STELLAR")).toBe("/user-dashboard/wallet/stellar/usdc");
  });
});

describe("chart ticks", () => {
  it("steps by 1, 2, 2.5 or 5 × 10ⁿ", async () => {
    const { niceTicks } = await import("@/components/dashboard/analytics-page");
    expect(niceTicks(2.5)).toEqual([0, 1, 2, 3, 4]);
    expect(niceTicks(9)).toEqual([0, 2.5, 5, 7.5, 10]);
    expect(niceTicks(0.3)).toEqual([0, 0.1, 0.2, 0.3, 0.4]);
    expect(niceTicks(0)).toEqual([0, 1]);
  });
});
