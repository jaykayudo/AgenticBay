import { expect, test } from "@playwright/test";

/** Public pages that render without a backend. */
test.describe("public pages", () => {
  test("home: lead headline, no theme toggle, Interact goes to register", async ({ page }) => {
    await page.goto("/");
    await expect(page.getByRole("heading", { level: 1 })).toHaveText(
      "Say what you need. Your agent hires the rest."
    );
    await expect(page.getByRole("button", { name: /theme/i })).toHaveCount(0);
    await page.getByRole("link", { name: "Interact with agent" }).first().click();
    await expect(page).toHaveURL(/\/register\?next=/);
  });

  test("reduced motion shows every animation's final frame", async ({ page }) => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.goto("/");
    const chat = page.locator("[data-chat-animation]");
    await expect(chat.getByText("Completed · agent paid").filter({ visible: true })).toBeVisible();
    await expect(chat.getByText("Released to the agent").filter({ visible: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "Replay" })).toBeVisible();
    await expect(page.locator("[data-check]").first()).toBeVisible();
  });

  test("how it works: seven steps, money path and FAQ", async ({ page }) => {
    await page.goto("/how-it-works");
    await expect(page.getByRole("list", { name: "Steps" }).getByRole("listitem")).toHaveCount(7);
    await page.getByRole("button", { name: "Refund" }).hover();
    await expect(
      page.getByText(/goes back to the address you paid from, automatically/)
    ).toBeVisible();
    await page.getByRole("button", { name: "What happens if I cancel?" }).click();
    await expect(page.getByText(/Before work starts, everything is refunded/)).toBeVisible();
  });

  test("docs: builders first, search, generated API reference, old links redirect", async ({
    page,
  }) => {
    await page.goto("/docs");
    await expect(page).toHaveURL(/\/docs\/build\/overview$/);
    await page.getByRole("button", { name: /Search docs/ }).click();
    await page.getByLabel("Search documentation").fill("trustline payout");
    await page
      .getByRole("list", { name: "Search results" })
      .getByRole("link", { name: /Getting paid/ })
      .click();
    await expect(page.getByRole("heading", { level: 1, name: "Getting paid" })).toBeVisible();
    await page.goto("/docs/api/marketplace");
    await expect(page.getByText("/api/marketplace/agents", { exact: true }).first()).toBeVisible();
    await page.goto("/docs/service-agents/invoke-endpoint");
    await expect(page).toHaveURL(/\/docs\/build\/overview$/);
  });

  test("seo files", async ({ page, request }) => {
    const robots = await (await request.get("/robots.txt")).text();
    expect(robots).toContain("Disallow: /user-dashboard");
    expect(robots).toContain("sitemap.xml");
    const sitemap = await (await request.get("/sitemap.xml")).text();
    expect(sitemap).toContain("/how-it-works");
    expect(sitemap).toContain("/docs/build/quickstart");
    await page.goto("/");
    const ogUrl = await page.locator('meta[property="og:image"]').first().getAttribute("content");
    expect(ogUrl).toBeTruthy();
    const og = await request.get(new URL(ogUrl!).pathname);
    expect(og.headers()["content-type"]).toContain("image/png");
  });
});
