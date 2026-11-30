import { type APIRequestContext, type Page, expect, test } from "@playwright/test";
import { privateKeyToAccount } from "viem/accounts";

import { API_URL, apiToken, backendEnabled, signUp } from "./helpers";

/**
 * The session chat on a LOCAL backend seeded with `demo seed-marketplace`, with
 * `sim.confirm_delay_seconds` 0. The test plays the service agent through the dev
 * routes (`/api/dev/sessions`); the user agent's model isn't needed.
 */
const TEST_KEY = "0x59c6995e998f97a5a0044966f0945389dc9e86dae88c7a8412f4603b6b78690d";
const wallet = privateKeyToAccount(TEST_KEY);

type Ctx = { request: APIRequestContext; token: string; agentId: string };

async function setup(page: Page, request: APIRequestContext, tag: string): Promise<Ctx> {
  const email = await signUp(page, tag);
  const token = await apiToken(request, email);
  const agents = await request.get(`${API_URL}/api/marketplace/agents`, {
    params: { q: "Doc Summarizer" },
  });
  const agentId = ((await agents.json()) as { items: { id: string; name: string }[] }).items.find(
    (a) => a.name === "Doc Summarizer"
  )!.id;
  return { request, token, agentId };
}

async function startJob(ctx: Ctx, prompt: string): Promise<string> {
  const response = await ctx.request.post(`${API_URL}/api/dev/sessions`, {
    headers: { Authorization: `Bearer ${ctx.token}` },
    data: {
      agentId: ctx.agentId,
      command: "run",
      arguments: { input: "q3-report.pdf" },
      initialPrompt: prompt,
    },
  });
  expect(response.status(), await response.text()).toBe(201);
  return ((await response.json()) as { sessionId: string }).sessionId;
}

async function agentSays(
  ctx: Ctx,
  sessionId: string,
  type: string,
  data: Record<string, unknown>
): Promise<void> {
  const response = await ctx.request.post(`${API_URL}/api/dev/sessions/${sessionId}/agent`, {
    headers: { Authorization: `Bearer ${ctx.token}` },
    data: { message: { type, data } },
  });
  expect(response.status(), await response.text()).toBe(204);
}

const payment = {
  items: [{ kind: "SERVICE_FEE", amount: "2.50", token: "USDC" }],
  description: "Summary",
};
/** The agent asks for payment; the user picks Arc in the chain card, then it asks again. */
async function requestPayment(page: Page, ctx: Ctx, sessionId: string): Promise<void> {
  await agentSays(ctx, sessionId, "PAYMENT", payment);
  await page.goto(`/user-dashboard/sessions/${sessionId}`);
  const choice = page.locator('[data-card="chain-choice"]');
  await choice.getByRole("button", { name: "Arc" }).click();
  await expect(choice.getByRole("button", { name: "Arc" })).toHaveAttribute("aria-pressed", "true");
  await agentSays(ctx, sessionId, "PAYMENT", payment);
  await expect(page.locator('[data-card="invoice"]')).toHaveAttribute("data-status", "PENDING");
}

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
    expect(await kinds(page)).toEqual(before);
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

async function jobOf(ctx: Ctx, sessionId: string): Promise<string> {
  const response = await ctx.request.get(`${API_URL}/api/sessions/${sessionId}`, {
    headers: { Authorization: `Bearer ${ctx.token}` },
  });
  const body = (await response.json()) as { jobs: { jobId: string }[] };
  return body.jobs[body.jobs.length - 1].jobId;
}
