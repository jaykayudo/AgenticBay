import AxeBuilder from "@axe-core/playwright";
import { type Page, expect, test } from "@playwright/test";
import { Keypair } from "@stellar/stellar-sdk";

import { agentSays, jobOf, requestPayment, setup, startJob } from "./agent";
import { API_URL, backendEnabled } from "./helpers";

/** Phase 15 on a LOCAL backend: jobs, the job page, Payments, analytics and the wallet. */

const currentStep = (page: Page) => page.locator('[aria-label="Progress"] li[aria-current="step"]');

async function payInSession(page: Page): Promise<void> {
  const invoice = page.locator('[data-card="invoice"]');
  await invoice.getByRole("button", { name: "Simulate payment" }).click();
  await expect(invoice).toHaveAttribute("data-status", "PAID", { timeout: 20_000 });
}

test.describe("user dashboard", () => {
  test.skip(!backendEnabled, "needs a local backend (E2E_BACKEND=1)");

  test("jobs, the job page, and paying from Payments and the job page", async ({
    page,
    request,
  }) => {
    test.setTimeout(120_000);
    const ctx = await setup(page, request, "jobs");

    // Job 1: paid from the Payments page, then delivered
    const first = await startJob(ctx, "First job");
    await requestPayment(page, ctx, first);
    await page.goto("/user-dashboard/payments");
    const row = page.locator("[data-invoice]").first();
    await expect(row).toContainText("To pay");
    await row.getByRole("button", { name: "Pay Summary" }).click();
    const dialog = page.getByRole("dialog", { name: "Pay invoice" });
    await dialog.getByRole("button", { name: "Simulate payment" }).click();
    await expect(dialog.locator('[data-card="invoice"]')).toHaveAttribute("data-status", "PAID", {
      timeout: 20_000,
    });
    await page.keyboard.press("Escape");
    await expect(row).toContainText("Paid · in escrow");
    await row.getByRole("button", { name: /Doc Summarizer/ }).click();
    await expect(row.getByText("Service fee")).toBeVisible();
    await agentSays(ctx, first, "JOB_DONE", { message: "Done", details: { summary: "18%" } });

    // Job 2: still to pay
    const second = await startJob(ctx, "Second job");
    await requestPayment(page, ctx, second);

    await page.goto("/user-dashboard/jobs");
    await expect(page.locator("li[data-job]")).toHaveCount(2);
    await page.getByRole("button", { name: "Filters" }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Completed" }).click();
    await page.getByRole("button", { name: "Apply" }).click();
    await expect(page.getByText("No jobs match these filters")).toBeVisible();
    await expect(page).toHaveURL(/status=completed/);

    // The job page: pay, then cancel with a reason
    const secondJob = await jobOf(ctx, second);
    await page.goto(`/user-dashboard/jobs/${secondJob}`);
    await expect(currentStep(page)).toContainText("Paid");
    await page
      .locator('[data-card="invoice"]')
      .getByRole("button", { name: "Simulate payment" })
      .click();
    await expect(currentStep(page)).toContainText("In progress", { timeout: 20_000 });
    await page.getByRole("button", { name: "Cancel job" }).click();
    await page.getByLabel("Why are you cancelling?").fill("Found it elsewhere");
    await page.getByRole("button", { name: "Cancel job" }).last().click();
    await agentSays(ctx, second, "CANCEL_ACK", { job_id: secondJob });
    await expect(page.locator('[aria-label="Progress"] li').last()).toContainText("Cancelled", {
      timeout: 20_000,
    });
    await expect(page.getByText("Found it elsewhere")).toBeVisible();
    await expect(page.getByRole("button", { name: "Cancel job" })).toHaveCount(0);

    // Job 1's page: accept, then review
    await page.goto(`/user-dashboard/jobs/${await jobOf(ctx, first)}`);
    await page.locator('[data-card="job-done"]').getByRole("button", { name: "Accept" }).click();
    const review = page.locator('[data-card="review-prompt"]');
    await expect(review).toContainText("How did it go?", { timeout: 20_000 });
    await review.getByRole("radio", { name: "5 stars" }).click();
    await review.getByRole("button", { name: "Post review" }).click();
    await expect(review).toContainText("Your review", { timeout: 20_000 });

    await page.goto("/user-dashboard/jobs?status=completed");
    await expect(page.locator("li[data-job]")).toHaveCount(1);
    await page.goto("/user-dashboard/jobs?status=cancelled");
    await expect(page.locator("li[data-job]")).toHaveCount(1);
    await expect(page.locator("li[data-job]")).toContainText("Cancelled");
  });

  test("analytics: the empty state, then a job's numbers", async ({ page, request }) => {
    const ctx = await setup(page, request, "analytics");
    await page.goto("/user-dashboard/analytics");
    await expect(page.getByText("Run your first job to see analytics")).toBeVisible();

    const session = await startJob(ctx, "Count me");
    await requestPayment(page, ctx, session);
    await payInSession(page);
    await agentSays(ctx, session, "JOB_DONE", { message: "Done", details: {} });

    await page.goto("/user-dashboard/analytics");
    const kpis = page.getByRole("region", { name: "Key figures" });
    await expect(kpis.getByText("Jobs", { exact: true }).locator("..")).toContainText("1");
    for (const chart of [
      "Spend over time",
      "Jobs by status",
      "Top agents by spend",
      "Spend by category",
    ]) {
      await expect(page.getByRole("region", { name: chart })).toBeVisible();
    }
    const spend = page.getByRole("region", { name: "Spend over time" });
    await spend.getByRole("button", { name: "Table" }).click();
    await expect(spend.getByRole("table")).toContainText("USDC");
    await expect(page.getByRole("region", { name: "Recent jobs" })).toContainText("Doc Summarizer");
  });

  test("wallet: Stellar activation, a deposit, a withdrawal with a memo, the history", async ({
    page,
    request,
  }) => {
    test.setTimeout(150_000);
    const ctx = await setup(page, request, "wallet");
    await page.goto("/user-dashboard/wallet");
    const stellar = page.locator('[data-chain="STELLAR"]');
    await stellar.getByRole("button", { name: "Create wallet" }).click();
    await expect(stellar).toContainText("Not activated");
    const wallets = await request.get(`${API_URL}/api/wallets`, {
      headers: { Authorization: `Bearer ${ctx.token}` },
    });
    const address = ((await wallets.json()) as { platform: { address: string }[] }).platform[0]
      .address;

    // Test XLM from the demo drawer
    await fundFromDrawer(page, address, "XLM", "5");
    await stellar
      .getByRole("button", { name: /Stellar/ })
      .first()
      .click();
    await stellar.getByRole("button", { name: "I've sent it" }).click();
    await expect(stellar).toContainText("Active", { timeout: 60_000 });

    // A deposit (simulated) shows in the total
    await page.getByRole("button", { name: "Deposit" }).click();
    await page.getByRole("button", { name: /USDC on Stellar/ }).click();
    await page.getByRole("button", { name: "Simulate deposit" }).click();
    await page.keyboard.press("Escape");
    await expect(page.getByTestId("wallet-total")).toContainText("10", { timeout: 45_000 });

    // A destination that trusts USDC, then a withdrawal with a memo
    const destination = Keypair.random().publicKey();
    await fundFromDrawer(page, destination, "XLM", "5");
    await request.post(`${API_URL}/api/dev/simulate/trustline`, {
      headers: { Authorization: `Bearer ${ctx.token}` },
      data: { chain: "STELLAR", address: destination, token: "USDC" },
    });
    await page.getByRole("button", { name: "Withdraw" }).click();
    const withdraw = page.getByRole("dialog");
    await withdraw.getByRole("button", { name: /USDC on Stellar/ }).click();
    await withdraw.getByLabel("Amount").fill("50");
    await withdraw.getByLabel("To address").fill(destination);
    await expect(withdraw.getByRole("alert")).toContainText("spendable");
    await expect(withdraw.getByRole("button", { name: "Review" })).toBeDisabled();
    await withdraw.getByLabel("Amount").fill("3");
    await withdraw.getByLabel("Memo (optional)").fill("exchange-77");
    await expect(withdraw.getByRole("button", { name: "Review" })).toBeEnabled({
      timeout: 10_000,
    });
    await withdraw.getByRole("button", { name: "Review" }).click();
    await expect(withdraw.getByText(/Send 3 USDC to/)).toBeVisible();
    await withdraw.getByRole("button", { name: "Confirm withdrawal" }).click();
    await expect(withdraw.getByText(/Sent\. It shows as Pending/)).toBeVisible();
    await withdraw.getByRole("button", { name: "Done" }).click();

    // The token page's history
    await page.goto("/user-dashboard/wallet/stellar/usdc");
    await expect(page.locator('[data-type="deposit"]')).toHaveCount(1);
    await expect(page.locator('[data-type="withdrawal"]')).toHaveCount(1);
    await page.getByRole("radio", { name: "Withdrawals" }).click();
    await expect(page.locator('[data-type="deposit"]')).toHaveCount(0);
    await page.locator('[data-type="withdrawal"]').getByRole("button").first().click();
    await expect(page.locator('[data-type="withdrawal"]')).toContainText("exchange-77");
  });
});

test.describe("dashboard accessibility", () => {
  test.skip(!backendEnabled, "needs a local backend (E2E_BACKEND=1)");
  test.use({ reducedMotion: "reduce" });

  test("no axe violations on the jobs, job, payments, analytics and wallet pages", async ({
    page,
    request,
  }) => {
    test.setTimeout(150_000);
    const ctx = await setup(page, request, "axe");
    const session = await startJob(ctx, "Check me");
    await requestPayment(page, ctx, session);
    await payInSession(page);
    await agentSays(ctx, session, "JOB_DONE", { message: "Done", details: { summary: "ok" } });
    const job = await jobOf(ctx, session);
    await page.goto("/user-dashboard/wallet");
    await page.locator('[data-chain="ARC"]').getByRole("button", { name: "Create wallet" }).click();
    await expect(page.locator('[data-chain="ARC"]')).toContainText("Active");

    const pages: [string, (() => Promise<void>)?][] = [
      ["/user-dashboard/jobs"],
      [`/user-dashboard/jobs/${job}`],
      [
        "/user-dashboard/payments",
        () => page.locator("[data-invoice]").first().getByRole("button").first().click(),
      ],
      ["/user-dashboard/analytics"],
      ["/user-dashboard/wallet"],
      ["/user-dashboard/wallet/arc/usdc"],
    ];
    for (const scheme of ["light", "dark"] as const) {
      await page.emulateMedia({ colorScheme: scheme });
      for (const [path, prepare] of pages) {
        await page.goto(path);
        await page.waitForLoadState("networkidle");
        await prepare?.();
        await page.waitForTimeout(300);
        const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
        expect(
          results.violations.map((v) => `${scheme} ${path} ${v.id}: ${v.nodes[0]?.target}`)
        ).toEqual([]);
      }
    }
  });
});

async function fundFromDrawer(page: Page, address: string, token: string, amount: string) {
  await page.getByRole("button", { name: "Demo tools" }).click();
  const drawer = page.getByRole("dialog", { name: "Demo tools" });
  const section = drawer.locator("section", { hasText: "Fund a wallet" });
  await section.getByLabel("Chain").selectOption("STELLAR");
  await section.getByLabel("Token").selectOption(token);
  await section.getByLabel("Amount").fill(amount);
  await section.getByLabel("Address").fill(address);
  await section.getByRole("button", { name: "Fund" }).click();
  await expect(page.getByText("Funded").first()).toBeVisible();
  await drawer.getByRole("button", { name: "Close" }).click();
}
