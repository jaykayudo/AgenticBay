import { type APIRequestContext, type Page, expect } from "@playwright/test";

import { API_URL, apiToken, signUp } from "./helpers";

/**
 * Playing a service agent on a LOCAL backend seeded with `demo seed-marketplace`
 * (with `sim.confirm_delay_seconds` 0), through the dev routes (`/api/dev/sessions`):
 * the user agent's model isn't needed.
 */
export type Ctx = { request: APIRequestContext; token: string; agentId: string };

export async function setup(page: Page, request: APIRequestContext, tag: string): Promise<Ctx> {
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

export async function startJob(ctx: Ctx, prompt: string): Promise<string> {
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

export async function agentSays(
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

export const payment = {
  items: [{ kind: "SERVICE_FEE", amount: "2.50", token: "USDC" }],
  description: "Summary",
};

/** The agent asks for payment; the user picks Arc in the chain card, then it asks again. */
export async function requestPayment(page: Page, ctx: Ctx, sessionId: string): Promise<void> {
  await agentSays(ctx, sessionId, "PAYMENT", payment);
  await page.goto(`/user-dashboard/sessions/${sessionId}`);
  const arc = page.locator('[data-card="chain-choice"]').getByRole("button", { name: "Arc" });
  // The chat may still be settling (socket connecting): click again if it didn't take
  await expect(async () => {
    if ((await arc.getAttribute("aria-pressed")) !== "true") await arc.click({ timeout: 2_000 });
    await expect(arc).toHaveAttribute("aria-pressed", "true", { timeout: 3_000 });
  }).toPass({ timeout: 20_000 });
  await agentSays(ctx, sessionId, "PAYMENT", payment);
  await expect(page.locator('[data-card="invoice"]')).toHaveAttribute("data-status", "PENDING");
}

/** The session's latest job id. */
export async function jobOf(ctx: Ctx, sessionId: string): Promise<string> {
  const response = await ctx.request.get(`${API_URL}/api/sessions/${sessionId}`, {
    headers: { Authorization: `Bearer ${ctx.token}` },
  });
  const body = (await response.json()) as { jobs: { jobId: string }[] };
  return body.jobs[body.jobs.length - 1].jobId;
}
