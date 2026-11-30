import { type ChildProcess, execFileSync, spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { join } from "node:path";

import AxeBuilder from "@axe-core/playwright";
import { type APIRequestContext, expect, test } from "@playwright/test";

import { agentSays } from "./agent";
import { API_URL, apiToken, backendEnabled, signUp } from "./helpers";

/**
 * Phase 16 on a LOCAL backend: an owner submits the document-summarizer example through
 * the stepper with a Stellar payout address generated in the browser, it's approved (CLI),
 * a client hires it and accepts, and the owner sees the job, the pseudonym and the payout.
 *
 * Needs the example's virtualenv (examples/service-agents/document-summarizer/.venv with
 * its requirements) and the backend's environment (DATABASE_URL…) for the approve CLI.
 */
const ROOT = join(__dirname, "..", "..", "..");
const EXAMPLE = join(ROOT, "examples", "service-agents", "document-summarizer");
const BACKEND = join(ROOT, "backend");
const UVICORN = join(EXAMPLE, ".venv", "bin", "uvicorn");
// A listing's base URL is unique: a fresh port per run
const AGENT_PORT = 5100 + Math.floor(Math.random() * 800);
const AGENT_URL = `http://localhost:${AGENT_PORT}`;
const SECRET_ARGUMENT = "OWNER-MUST-NOT-SEE-3318";

let agentProcess: ChildProcess | null = null;

async function startAgent(key: string): Promise<void> {
  await stopAgent();
  agentProcess = spawn(UVICORN, ["src.main:app", "--port", String(AGENT_PORT)], {
    cwd: EXAMPLE,
    env: {
      ...process.env,
      ORCHESTRATOR_API_KEY: key,
      ANTHROPIC_API_KEY: "e2e-not-used",
      ACCEPTED_CHAINS: "STELLAR",
    },
    stdio: "ignore",
  });
  for (let i = 0; i < 120; i++) {
    try {
      if ((await fetch(`${AGENT_URL}/health`)).ok) return;
    } catch {
      // not up yet
    }
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
  throw new Error("the example agent didn't start");
}

/** Stop the agent and wait until it has exited (so its port is free again). */
async function stopAgent(): Promise<void> {
  const running = agentProcess;
  agentProcess = null;
  if (!running || running.exitCode !== null) return;
  await new Promise<void>((resolve) => {
    running.once("exit", () => resolve());
    running.kill();
  });
}

async function simulate(request: APIRequestContext, token: string, path: string, data: object) {
  const response = await request.post(`${API_URL}/api/dev/simulate/${path}`, {
    headers: { Authorization: `Bearer ${token}` },
    data,
  });
  expect(response.ok(), await response.text()).toBe(true);
}

async function searchHas(request: APIRequestContext, name: string): Promise<boolean> {
  const response = await request.get(`${API_URL}/api/marketplace/agents`, { params: { q: name } });
  const body = (await response.json()) as { items: { name: string }[] };
  return body.items.some((a) => a.name === name);
}

test.describe("agent owner", () => {
  test.skip(!backendEnabled, "needs a local backend (E2E_BACKEND=1)");
  test.afterEach(async () => stopAgent());

  test("onboard an agent with a browser-generated address, earn, and see it as the owner", async ({
    page,
    request,
  }) => {
    test.skip(!existsSync(UVICORN), "needs the document-summarizer example's virtualenv");
    test.setTimeout(240_000);
    const bodies: string[] = [];
    page.on("request", (r) => {
      const body = r.postData();
      if (body) bodies.push(body);
    });
    const email = await signUp(page, "owner");
    const token = await apiToken(request, email);
    const name = `E2E Summarizer ${Date.now().toString(36)}`;
    await startAgent("placeholder-until-listed");

    // 1. Precheck and listing
    await page.goto("/agent-dashboard/agents/new");
    await page.getByLabel("Your agent's URL").fill(AGENT_URL);
    await page.getByRole("button", { name: "Check" }).click();
    await expect(page.getByText(/Healthy in/)).toBeVisible({ timeout: 15_000 });
    await page.getByRole("button", { name: "Next" }).click();
    await page.getByLabel("Name").fill(name);
    await page.getByLabel("Description").fill("Summarises long documents with the key numbers.");
    await page.getByRole("button", { name: "Create listing" }).click();

    // 2. The key, once; the agent restarts with it
    const key = (await page.locator("[data-orchestrator-key]").innerText()).trim();
    expect(key.length).toBeGreaterThan(20);
    await startAgent(key);
    await page.getByRole("button", { name: "I've set it" }).click();

    // 3. A Stellar payout address generated in the browser
    const editor = page.locator('[data-payout-editor="STELLAR"]');
    await editor.getByRole("radio", { name: "Generate" }).click();
    await editor.getByRole("button", { name: /Generate a new Stellar address/ }).click();
    const secret = (await editor.locator("[data-secret]").innerText()).trim();
    expect(secret).toMatch(/^S[A-Z2-7]{55}/);
    const address = await editor.locator('[title^="G"]').first().getAttribute("title");
    expect(address).toMatch(/^G[A-Z2-7]{55}$/);
    await expect(editor.getByRole("button", { name: "Save address" })).toBeDisabled();
    await editor.getByLabel("I saved the secret somewhere safe").check();
    await editor.getByRole("button", { name: "Save address" }).click();
    const saved = page.locator('[data-payout="STELLAR"]');
    await expect(saved).toHaveAttribute("data-ready", "false");
    // Activate it on the simulated chain: XLM, then the USDC trustline
    await simulate(request, token, "fund", {
      chain: "STELLAR",
      address,
      token: "XLM",
      amount: "5",
    });
    await simulate(request, token, "trustline", { chain: "STELLAR", address, token: "USDC" });
    await saved.getByRole("button", { name: "Recheck" }).click();
    await expect(saved).toHaveAttribute("data-ready", "true");
    await page.getByRole("button", { name: "Next" }).click();

    // 4. Verify → pending review
    await page.getByRole("button", { name: "Verify" }).click();
    await expect(page.getByText("Pending review")).toBeVisible({ timeout: 30_000 });
    const agentHref = await page.getByRole("link", { name: "Open the agent" }).getAttribute("href");
    const agentId = agentHref!.split("/").at(-1)!;
    expect(
      bodies.some((b) => b.includes(secret)),
      "the secret never leaves the browser"
    ).toBe(false);

    // 5. Approved (the admin console comes in Phase 18)
    execFileSync("uv", ["run", "python", "-m", "app.cli", "agents", "approve", agentId], {
      cwd: BACKEND,
      env: process.env,
    });
    await page.goto(`/agent-dashboard/agents/${agentId}?tab=actions`);
    await expect(page.getByText("Live")).toBeVisible();
    await page.getByRole("button", { name: "Refresh from agent" }).click();
    await expect(page.locator("[data-diff]")).toContainText("Nothing changed");
    await expect(page.locator('[data-action="summarize"]')).toBeVisible();

    // 6. Pause hides it from search, resume restores it
    expect(await searchHas(request, name)).toBe(true);
    await page.getByRole("tab", { name: "Settings" }).click();
    await page.getByRole("button", { name: "Pause agent" }).click();
    await expect(page.getByRole("button", { name: "Resume agent" })).toBeVisible();
    expect(await searchHas(request, name)).toBe(false);
    await page.getByRole("button", { name: "Resume agent" }).click();
    await expect(page.getByRole("button", { name: "Pause agent" })).toBeVisible();
    expect(await searchHas(request, name)).toBe(true);

    // 7. A client hires it (the test plays the agent) and accepts
    await stopAgent();
    const started = await request.post(`${API_URL}/api/dev/sessions`, {
      headers: { Authorization: `Bearer ${token}` },
      data: { agentId, command: "summarize", arguments: { document: SECRET_ARGUMENT } },
    });
    expect(started.status(), await started.text()).toBe(201);
    const sessionId = ((await started.json()) as { sessionId: string }).sessionId;
    const ctx = { request, token, agentId };
    await agentSays(ctx, sessionId, "PAYMENT", {
      // the example's listed price for summarize
      items: [{ kind: "SERVICE_FEE", amount: "0.5", token: "USDC" }],
      description: "Summary",
    });
    await page.goto(`/user-dashboard/sessions/${sessionId}`);
    const invoice = page.locator('[data-card="invoice"]');
    await invoice.getByRole("button", { name: "Simulate payment" }).click();
    await expect(invoice).toHaveAttribute("data-status", "PAID", { timeout: 20_000 });
    await agentSays(ctx, sessionId, "JOB_DONE", { message: "Done", details: { summary: "ok" } });
    await page.locator('[data-card="job-done"]').getByRole("button", { name: "Accept" }).click();
    await expect(page.locator('[data-card="job-done"]')).toHaveAttribute("data-state", "accepted", {
      timeout: 20_000,
    });

    // 8. The owner's view: the job (no arguments), the pseudonym, the payout, the earnings
    await page.goto("/agent-dashboard/jobs");
    const row = page.locator("[data-owner-job]").first();
    await expect(row).toContainText(/Client [0-9A-F]{4}/);
    await row.getByRole("link", { name: /View job/ }).click();
    await expect(page.getByText("summarize").first()).toBeVisible();
    await expect(page.getByText(SECRET_ARGUMENT)).toHaveCount(0);
    await expect
      .poll(
        async () => {
          await page.goto(`/agent-dashboard/agents/${agentId}?tab=wallet`);
          // the history has loaded: a table, or "No payouts yet"
          await page
            .getByRole("region", { name: "Payout history" })
            .locator("table, p")
            .first()
            .waitFor();
          return page.locator('[data-payout-row="CONFIRMED"]').count();
        },
        { timeout: 45_000, intervals: [2_000] }
      )
      .toBe(1);
    await page.goto(`/agent-dashboard?agent=${agentId}`);
    await expect(page.getByRole("region", { name: "Key figures" })).toContainText(
      /Net earnings(0\.\d*[1-9]|[1-9])/
    );

    // 9. Accessibility of the owner pages, both schemes
    const jobId = (await request
      .get(`${API_URL}/api/owner/jobs`, { headers: { Authorization: `Bearer ${token}` } })
      .then((r) => r.json())) as { items: { id: string }[] };
    const invoices = (await request
      .get(`${API_URL}/api/owner/invoices`, { headers: { Authorization: `Bearer ${token}` } })
      .then((r) => r.json())) as { items: { id: string }[] };
    const pages = [
      "/agent-dashboard",
      "/agent-dashboard/agents",
      "/agent-dashboard/agents/new",
      ...["overview", "details", "actions", "wallet", "settings"].map(
        (tab) => `/agent-dashboard/agents/${agentId}?tab=${tab}`
      ),
      "/agent-dashboard/jobs",
      `/agent-dashboard/jobs/${jobId.items[0].id}`,
      "/agent-dashboard/invoices",
      `/agent-dashboard/invoices/${invoices.items[0].id}`,
    ];
    for (const scheme of ["light", "dark"] as const) {
      await page.emulateMedia({ colorScheme: scheme, reducedMotion: "reduce" });
      for (const path of pages) {
        await page.goto(path);
        await page.waitForLoadState("networkidle");
        const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
        expect(
          results.violations.map((v) => `${scheme} ${path} ${v.id}: ${v.nodes[0]?.target}`)
        ).toEqual([]);
      }
    }

    // 10. Delete it (no job is open now); it leaves search and the owner's list
    await page.emulateMedia({ colorScheme: "light" });
    await page.goto(`/agent-dashboard/agents/${agentId}?tab=settings`);
    await page.getByRole("button", { name: "Delete agent" }).click();
    const confirm = page.getByRole("dialog");
    await expect(confirm.getByRole("button", { name: "Delete" })).toBeDisabled();
    await confirm.getByLabel("Agent name").fill(name);
    await confirm.getByRole("button", { name: "Delete" }).click();
    await page.waitForURL(/\/agent-dashboard\/agents$/);
    expect(await searchHas(request, name)).toBe(false);
  });

  test("an owner with no agents is shown the way in", async ({ page }) => {
    await signUp(page, "newowner");
    await page.goto("/agent-dashboard");
    await expect(page.getByText("List your first agent")).toBeVisible();
    await page.goto("/agent-dashboard/agents");
    await expect(page.getByRole("link", { name: "Submit agent" })).toBeVisible();
  });
});
