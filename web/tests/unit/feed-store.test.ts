import { describe, expect, it } from "vitest";

import { INVOICE_BASE } from "@/components/chat/fixtures";
import type { FeedEvent } from "@/components/chat/types";
import { EMPTY_FEED, mergeFeed, openJobs } from "@/lib/session/feed-store";
import { parseSolanaPay, toBase } from "@/lib/wallets/solana";

const msg = (seq: number, text = `m${seq}`): FeedEvent => ({
  seq,
  at: "",
  side: "user",
  kind: "user_message",
  data: { text },
});
const invoice = (seq: number, status: string): FeedEvent => ({
  seq,
  at: "",
  side: "system",
  kind: "invoice",
  data: { ...INVOICE_BASE, status },
});

describe("mergeFeed", () => {
  it("keeps seq order and drops duplicates", () => {
    let state = mergeFeed(EMPTY_FEED, [msg(1), msg(3)], 3);
    state = mergeFeed(state, [msg(2), msg(3, "again")]);
    expect(state.events.map((e) => e.seq)).toEqual([1, 2, 3]);
    expect(state.events[2].data).toEqual({ text: "m3" });
    expect(state.lastSeq).toBe(3);
  });

  it("updates an invoice card in place by id", () => {
    let state = mergeFeed(EMPTY_FEED, [msg(1), invoice(2, "PENDING"), msg(3)]);
    state = mergeFeed(state, [invoice(9, "PAID")]);
    expect(state.events.map((e) => e.seq)).toEqual([1, 2, 3]);
    expect(state.events[1].kind === "invoice" && state.events[1].data.status).toBe("PAID");
    expect(state.lastSeq).toBe(9);
  });

  it("marks answered forms and accepted or disputed deliveries as events arrive", () => {
    const form: FeedEvent = {
      seq: 1,
      at: "",
      side: "system",
      kind: "input_required",
      data: { requestId: "r1", message: "?", schema: {}, status: "OPEN" },
    };
    const done: FeedEvent = {
      seq: 2,
      at: "",
      side: "system",
      kind: "job_done",
      jobId: "j1",
      data: { message: "Done", state: "delivered" },
    };
    let state = mergeFeed(EMPTY_FEED, [form, done]);
    state = mergeFeed(state, [
      {
        seq: 3,
        at: "",
        side: "user",
        kind: "inputs_provided",
        data: { requestId: "r1", values: [], answeredBy: "USER" },
      },
      {
        seq: 4,
        at: "",
        side: "system",
        kind: "job_update",
        jobId: "j1",
        data: { text: "", tone: "danger", status: "DISPUTED" },
      },
    ]);
    expect(state.events[0].kind === "input_required" && state.events[0].data.status).toBe(
      "ANSWERED"
    );
    expect(state.events[1].kind === "job_done" && state.events[1].data.state).toBe("disputed");
  });

  it("lists jobs that can still be cancelled", () => {
    const update = (seq: number, jobId: string, status: string): FeedEvent => ({
      seq,
      at: "",
      side: "system",
      kind: "job_update",
      jobId,
      data: { text: "", tone: "info", status },
    });
    expect(
      openJobs([
        update(1, "a", "CREATED"),
        update(2, "b", "IN_PROGRESS"),
        update(3, "a", "CANCELLED"),
      ])
    ).toEqual(["b"]);
  });
});

describe("Solana Pay parsing", () => {
  it("reads the transfer request and converts amounts without floats", () => {
    expect(
      parseSolanaPay(
        "solana:9xQeWvG816bUx9EPjHmaT23yvVM2ZWbrrpZb9PusVFin?amount=2.51&spl-token=Mint1&memo=4410009"
      )
    ).toEqual({
      recipient: "9xQeWvG816bUx9EPjHmaT23yvVM2ZWbrrpZb9PusVFin",
      amount: "2.51",
      splToken: "Mint1",
      memo: "4410009",
    });
    expect(toBase("2.51", 6)).toBe(BigInt(2510000));
    expect(toBase("0.0000001", 6)).toBe(BigInt(0));
  });
});
