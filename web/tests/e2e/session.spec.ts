import { type Page, expect, test } from "@playwright/test";
import { privateKeyToAccount } from "viem/accounts";

import { agentSays, jobOf, requestPayment, setup, startJob } from "./agent";
import { backendEnabled } from "./helpers";

const TEST_KEY = "0x59c6995e998f97a5a0044966f0945389dc9e86dae88c7a8412f4603b6b78690d";
const wallet = privateKeyToAccount(TEST_KEY);

const kinds = (page: Page) =>
  page.locator("[data-kind]").evaluateAll((els) => els.map((e) => e.getAttribute("data-kind")));

test.describe("session chat", () => {
  test.skip(!backendEnabled, "needs a local backend (E2E_BACKEND=1)");

  test("pay by transfer, answer a form, accept, and reload to the same cards", async ({
    page,
    request,
  }) => {
    const ctx = await setup(page, request, "chat");
    const sessionId = await startJob(ctx, "Summarise my report");
    await requestPayment(page, ctx, sessionId);
    await expect(page.getByText("Summarise my report")).toBeVisible();
    await expect(page.getByText("Connected to Doc Summarizer")).toBeVisible();
    const invoice = page.locator('[data-card="invoice"]');
    await invoice.getByRole("button", { name: "Simulate payment" }).click();
    await expect(invoice).toHaveAttribute("data-status", "PAID", { timeout: 15_000 });
    await expect(invoice.getByText("Held in escrow until you accept")).toBeVisible();

    // The agent asks for details mid-job
    await agentSays(ctx, sessionId, "INPUT_REQUIRED", {
      request_id: "opts",
      message: "How long, and in which language?",
      fields: {
        type: "object",
        required: ["words", "language"],
        properties: {
          words: { type: "integer", title: "Summary length (words)", minimum: 50, maximum: 2000 },
          language: { type: "string", title: "Language" },
          password: { type: "string", title: "Password", format: "password" },
        },
      },
    });
    const form = page.locator('[data-card="input-required"]');
    await expect(form.getByText("How long, and in which language?")).toBeVisible();
    await form.getByLabel(/Summary length/).fill("120");
    await form.getByLabel(/Language/).fill("French");
    await form.getByLabel(/Password/).fill("hunter2");
    await form.getByRole("button", { name: "Send" }).click();
    await expect(form).toHaveAttribute("data-status", "ANSWERED");
    const sent = page.locator('[data-kind="inputs_provided"]');
    await expect(sent.getByText("French")).toBeVisible();
    await expect(sent.getByText("••••")).toBeVisible();
    await expect(page.getByText("hunter2")).toHaveCount(0);

    // Delivery and acceptance
    await agentSays(ctx, sessionId, "JOB_DONE", {
      message: "Here is the summary.",
      details: { summary: "Revenue grew 18%." },
    });
    const done = page.locator('[data-card="job-done"]');
    await expect(done.getByText("Revenue grew 18%.")).toBeVisible();
    await done.getByRole("button", { name: "Accept" }).click();
    await expect(done).toHaveAttribute("data-state", "accepted", { timeout: 15_000 });

    const before = await kinds(page);
    await page.reload();
    await expect(page.locator('[data-card="job-done"]')).toHaveAttribute("data-state", "accepted");
    // Same cards in the same order; settlement may have added some after them meanwhile
    expect((await kinds(page)).slice(0, before.length)).toEqual(before);
  });

  test("pay with a connected wallet", async ({ page, request }) => {
    await page.exposeFunction("__testSign", (message: string) => wallet.signMessage({ message }));
    await page.addInitScript((address: string) => {
      const w = window as unknown as {
        ethereum: unknown;
        __testSign: (m: string) => Promise<string>;
      };
      const decode = (hex: string) =>
        new TextDecoder().decode(
          new Uint8Array((hex.slice(2).match(/../g) ?? []).map((b) => parseInt(b, 16)))
        );
      w.ethereum = {
        request: async ({ method, params }: { method: string; params?: unknown[] }) => {
          if (method === "eth_requestAccounts" || method === "eth_accounts") return [address];
          if (method === "personal_sign") return w.__testSign(decode(String(params?.[0])));
          if (method === "wallet_switchEthereumChain") return null;
          throw new Error(`unsupported ${method}`);
        },
      };
    }, wallet.address);

    const ctx = await setup(page, request, "wallet");
    const sessionId = await startJob(ctx, "Summarise with my wallet");
    await requestPayment(page, ctx, sessionId);
    const invoice = page.locator('[data-card="invoice"]');
    await invoice.getByRole("button", { name: "Connect wallet" }).click();
    await expect(invoice.getByRole("button", { name: "Pay invoice" })).toBeVisible();
    await invoice.getByRole("button", { name: "Pay invoice" }).click();
    await expect(invoice).toHaveAttribute("data-status", "PAID", { timeout: 15_000 });
    await expect(invoice.getByText(/Refund address: 0x/)).toBeVisible();
  });

  test("cancel with a reason, and dispute a delivery", async ({ page, request }) => {
    const ctx = await setup(page, request, "cancel");
    const sessionId = await startJob(ctx, "Cancel me");
    await requestPayment(page, ctx, sessionId);
    const invoice = page.locator('[data-card="invoice"]');
    await invoice.getByRole("button", { name: "Simulate payment" }).click();
    await expect(invoice).toHaveAttribute("data-status", "PAID", { timeout: 15_000 });
    await agentSays(ctx, sessionId, "PROGRESS", { progress: 30, message: "Reading" });

    await page.getByRole("button", { name: "Cancel job" }).click();
    await page.getByLabel("Why are you cancelling?").fill("Found it elsewhere");
    await page.getByRole("button", { name: "Cancel job" }).last().click();
    await expect(page.getByText(/cancel requested/i).first()).toBeVisible();
    await agentSays(ctx, sessionId, "CANCEL_ACK", { job_id: await jobOf(ctx, sessionId) });
    await expect(page.getByText(/cancelled · refund service fee/i)).toBeVisible({
      timeout: 15_000,
    });

    // A second session: deliver, then dispute
    const second = await startJob(ctx, "Dispute me");
    await requestPayment(page, ctx, second);
    await page
      .locator('[data-card="invoice"]')
      .getByRole("button", { name: "Simulate payment" })
      .click();
    await expect(page.locator('[data-card="invoice"]')).toHaveAttribute("data-status", "PAID", {
      timeout: 15_000,
    });
    await agentSays(ctx, second, "JOB_DONE", { message: "Done", details: {} });
    await page.locator('[data-card="job-done"]').getByRole("button", { name: "Dispute" }).click();
    await page.getByLabel("Describe the problem").fill("The summary misses the tables.");
    await page.getByRole("button", { name: "Open dispute" }).click();
    await expect(page.locator('[data-card="job-done"]')).toHaveAttribute("data-state", "disputed", {
      timeout: 15_000,
    });
  });
});
