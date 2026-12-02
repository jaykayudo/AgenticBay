import { expect, test } from "@playwright/test";

import { PASSWORD, backendEnabled, codeFor, mailCount, typeCode, uniqueEmail } from "./helpers";

test.describe("account flows", () => {
  test.skip(!backendEnabled, "needs a local backend (E2E_BACKEND=1)");
  test.describe.configure({ mode: "serial" });

  const email = uniqueEmail("reg");

  test("register, enter the code and land on sessions", async ({ page }) => {
    await page.goto("/register");
    await page.getByLabel("First name").fill("Ada");
    await page.getByLabel(/Last name/).fill("Lovelace");
    await page.getByLabel("Email").fill(email);
    await page.getByLabel("Password", { exact: true }).fill(PASSWORD);
    await page.getByRole("checkbox").check();
    await page.getByRole("button", { name: "Create account" }).click();
    await expect(page.getByRole("heading", { name: "Check your email" })).toBeVisible();
    await typeCode(page, await codeFor(email));
    await expect(page).toHaveURL(/\/user-dashboard\/sessions/);
    await expect(page.getByRole("heading", { name: "What do you need done?" })).toBeVisible();
  });

  test("registering the same email says an account exists", async ({ page }) => {
    await page.goto("/register");
    await page.getByLabel("First name").fill("Ada");
    await page.getByLabel("Email").fill(email);
    await page.getByLabel("Password", { exact: true }).fill(PASSWORD);
    await page.getByRole("checkbox").check();
    await page.getByRole("button", { name: "Create account" }).click();
    await expect(page.getByText("An account with this email exists.")).toBeVisible();
    await expect(page.getByRole("link", { name: "Sign in instead" })).toBeVisible();
  });

  test("password sign-in, profile edit and sign out", async ({ page }) => {
    await page.goto("/login");
    await page.getByLabel("Email").fill(email);
    await page.getByLabel("Password", { exact: true }).fill(PASSWORD);
    await page.getByRole("button", { name: "Sign in", exact: true }).click();
    await expect(page).toHaveURL(/\/user-dashboard\/sessions/);

    await page.goto("/profile");
    const row = page.locator("div", { hasText: /^Display name/ }).first();
    await row.getByRole("button", { name: "Edit" }).click();
    await page.getByLabel("Display name").fill("Countess Ada");
    await page.getByRole("button", { name: "Save" }).click();
    await expect(page.getByText("Countess Ada").first()).toBeVisible();

    await page.getByRole("button", { name: "Account menu" }).click();
    await page.getByRole("menuitem", { name: "Log out" }).click();
    await expect(page).toHaveURL(/\/login/);
    await page.goto("/user-dashboard/sessions");
    await expect(page).toHaveURL(/\/login\?next=/);
  });

  test("email-code sign-in", async ({ page }) => {
    await page.goto("/login");
    await page.getByLabel("Email").fill(email);
    const before = mailCount(email);
    await page.getByRole("button", { name: "Email code sign-in" }).click();
    await expect(page.getByRole("heading", { name: "Sign in with a code" })).toBeVisible();
    await typeCode(page, await codeFor(email, before));
    await expect(page).toHaveURL(/\/user-dashboard\/sessions/);
  });

  test("settings: payment limits save", async ({ page }) => {
    await page.goto("/login");
    await page.getByLabel("Email").fill(email);
    await page.getByLabel("Password", { exact: true }).fill(PASSWORD);
    await page.getByRole("button", { name: "Sign in", exact: true }).click();
    await expect(page).toHaveURL(/\/user-dashboard\/sessions/);
    await page.goto("/settings?tab=payments");
    await page.getByLabel("Daily limit").fill("50");
    await page.getByRole("button", { name: "Save changes" }).click();
    await expect(page.getByText("Payment settings saved")).toBeVisible();
    await expect(page.getByText(/up to 50 USDC a day/)).toBeVisible();
  });
});
