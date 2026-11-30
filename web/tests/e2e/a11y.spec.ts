import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

/** Axe on every public page (and the kits), in both colour schemes. */
const PAGES = [
  "/",
  "/how-it-works",
  "/agents",
  "/docs/build/overview",
  "/docs/build/getting-paid",
  "/docs/use/paying",
  "/docs/api/marketplace",
  "/terms",
  "/privacy",
  "/newsletter/unsubscribe?token=x",
  "/login",
  "/register",
  "/forgot-password",
  "/kit",
  "/kit/chat",
];

for (const scheme of ["light", "dark"] as const) {
  test.describe(`${scheme} scheme`, () => {
    // Reduced motion: the static state (scroll reveals at full opacity, animations
    // on their final frame), so contrast isn't measured mid-animation.
    test.use({ colorScheme: scheme, reducedMotion: "reduce" });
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
