import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

/** Axe on pages that render without a backend, in both colour schemes. */
const PAGES = ["/login", "/register", "/forgot-password", "/kit", "/"];

for (const scheme of ["light", "dark"] as const) {
  test.describe(`${scheme} scheme`, () => {
    test.use({ colorScheme: scheme });
    for (const path of PAGES) {
      test(`no axe violations on ${path}`, async ({ page }) => {
        await page.goto(path);
        await page.waitForLoadState("networkidle");
        const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
        expect(results.violations.map((v) => `${v.id}: ${v.help}`)).toEqual([]);
      });
    }
  });
}
