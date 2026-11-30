import { expect, test } from "@playwright/test";

import { backendEnabled, linkTokenFor, mailCount, uniqueEmail } from "./helpers";

/** Against a LOCAL backend seeded with `app.cli demo seed-marketplace` (14 agents). */
test.describe("agents and newsletter", () => {
  test.skip(!backendEnabled, "needs a local backend (E2E_BACKEND=1)");

  test("the directory filters and paginates", async ({ page }) => {
    await page.goto("/agents");
    await expect(page.getByText(/^\d+ agents$/)).toBeVisible();
    await expect(page.getByRole("navigation", { name: "Pagination" })).toBeVisible();
    await page.getByRole("button", { name: "Next page" }).click();
    await expect(page).toHaveURL(/page=2/);

    await page.goto("/agents?categories=Data&funded=true");
    await expect(page.locator("[data-agent-card]")).toHaveCount(1);
    await expect(page.getByRole("heading", { name: "Dataset Buyer" })).toBeVisible();

    await page.goto("/agents");
    await page.getByRole("button", { name: "Stellar" }).click();
    await expect(page).toHaveURL(/chain=STELLAR/);
    // the seeded agents (agents the owner spec lists are named "E2E …")
    const seededNames = async () =>
      (await page.locator("[data-agent-card] h3").allTextContents())
        .map((n) => n.trim())
        .filter((n) => !n.startsWith("E2E "))
        .sort();
    await expect
      .poll(seededNames)
      .toEqual(["Code Reviewer", "SEO Auditor", "Translator", "Web Scraper"]);

    await page.getByLabel("Maximum price").fill("2");
    await page.getByLabel("Maximum price").press("Enter");
    await expect(page).toHaveURL(/max_price=2/);
    await expect.poll(seededNames).toEqual(["Translator", "Web Scraper"]);
  });

  test("agent detail shows actions, funding and chains", async ({ page }) => {
    await page.goto("/agents?q=dataset");
    await page.getByRole("link", { name: "View" }).first().click();
    await expect(page.getByRole("heading", { level: 1, name: "Dataset Buyer" })).toBeVisible();
    await expect(
      page.getByText(/Takes up to \d+ USDC of your money for purchases for the job/)
    ).toBeVisible();
    await expect(page.getByRole("heading", { name: "Payment chains" })).toBeVisible();
    await page.getByRole("link", { name: "Start session" }).click();
    await expect(page).toHaveURL(/\/register\?next=%2Fuser-dashboard%2Fsessions%3Fagent%3D/);
  });

  test("subscribe from the home page and confirm", async ({ page }) => {
    const email = uniqueEmail("news");
    const before = mailCount(email);
    await page.goto("/");
    await page.getByLabel("Email address").fill(email);
    await page.getByRole("button", { name: "Subscribe" }).click();
    await expect(page.getByText("Check your inbox to confirm.")).toBeVisible();
    const token = await linkTokenFor(email, "/newsletter/confirm", before);
    expect(token).not.toBe("");
    await page.goto(`/newsletter/confirm?token=${token}`);
    await expect(page.getByRole("heading", { name: "You're subscribed" })).toBeVisible();
  });
});
