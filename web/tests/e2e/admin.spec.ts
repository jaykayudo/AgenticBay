import { execFileSync } from "node:child_process";
import { createHmac } from "node:crypto";
import { resolve } from "node:path";

import AxeBuilder from "@axe-core/playwright";
import { type Browser, type Page, expect, test } from "@playwright/test";

import { API_URL, backendEnabled, typeCode } from "./helpers";

/**
 * The admin console (Phase 18) against a LOCAL backend:
 * - sign-in with TOTP enrolment and recovery codes, for each role
 * - the role × screen matrix: hidden in the navigation, "not for your role" on a
 *   direct visit, refused by the API
 * - the walkthrough: approve an agent, decide a tier review, attach an orphan
 *   deposit, retry a failed transfer, resolve a dispute, and a four-eyes approval
 *   with a TOTP step-up (you can't approve your own request)
 * - axe on every page in light and dark
 */

const BACKEND = resolve(__dirname, "../../../backend");
const PASSWORD = "e2e-admin-Password-42!";
const TAG = `${Date.now()}`;

type Role = "SUPERADMIN" | "OPS" | "FINANCE";
type Seed = {
  pendingAgent: { id: string; name: string };
  tieredAgent: { id: string; name: string };
  disputeId: string;
  depositId: string;
  invoiceId: string;
  transferId: string;
  accounts: string[];
};

const emails: Record<Role, string> = {
  SUPERADMIN: `e2e-root-${TAG}@ops.example.com`,
  OPS: `e2e-ops-${TAG}@ops.example.com`,
  FINANCE: `e2e-fin-${TAG}@ops.example.com`,
};
const secrets: Partial<Record<Role, string>> = {};
const used = new Set<string>();
let seed: Seed;

function cli(...args: string[]): string {
  return execFileSync("uv", ["run", "python", "-m", "app.cli", ...args], {
    cwd: BACKEND,
    encoding: "utf8",
    input: PASSWORD,
  });
}

function base32(secret: string): Buffer {
  const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";
  let bits = "";
  for (const char of secret.replace(/=+$/, "").toUpperCase()) {
    bits += alphabet.indexOf(char).toString(2).padStart(5, "0");
  }
  const bytes = bits.match(/.{8}/g) ?? [];
  return Buffer.from(bytes.map((b) => parseInt(b, 2)));
}

function totpAt(secret: string, counter: number): string {
  const message = Buffer.alloc(8);
  message.writeBigUInt64BE(BigInt(counter));
  const hash = createHmac("sha1", base32(secret)).update(message).digest();
  const offset = hash[hash.length - 1] & 0xf;
  const value = (hash.readUInt32BE(offset) & 0x7fffffff) % 1_000_000;
  return value.toString().padStart(6, "0");
}

/** A code the backend accepts and hasn't seen: now, or the next or previous step
 * (waiting for the next 30-second step when all three were used). */
async function freshCode(role: Role): Promise<string> {
  const secret = secrets[role];
  if (!secret) throw new Error(`${role} has no TOTP secret yet`);
  for (;;) {
    const now = Math.floor(Date.now() / 30_000);
    for (const counter of [now, now + 1, now - 1]) {
      const key = `${role}:${counter}`;
      if (!used.has(key)) {
        used.add(key);
        return totpAt(secret, counter);
      }
    }
    await new Promise((resolve) => setTimeout(resolve, 2_000));
  }
}

/** Sign in as `role` (enrolling TOTP the first time) in a fresh browser context. */
async function signIn(
  browser: Browser,
  role: Role,
  colorScheme: "light" | "dark" = "light"
): Promise<Page> {
  const context = await browser.newContext({ colorScheme });
  const page = await context.newPage();
  await page.goto("/admin/login");
  await page.getByLabel("Email").fill(emails[role]);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Continue" }).click();
  const setup = page.getByTestId("totp-secret");
  const code = page.getByLabel("Digit 1");
  await expect(setup.or(code).first()).toBeVisible();
  if (await setup.isVisible()) {
    secrets[role] = (await setup.innerText()).trim();
  }
  await typeCode(page, await freshCode(role));
  const codes = page.getByTestId("recovery-codes");
  await expect(codes.or(page.getByRole("heading", { name: "Overview" })).first()).toBeVisible();
  if (await codes.isVisible()) {
    await page.getByLabel("I've saved these codes somewhere safe").check();
    await page.getByRole("button", { name: "Continue to the console" }).click();
  }
  await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible();
  return page;
}

/** The admin access token of the page's session (through the BFF cookie). */
async function tokenOf(page: Page): Promise<string> {
  const response = await page.request.post("/bff/admin/refresh");
  return ((await response.json()) as { accessToken: string }).accessToken;
}

async function axe(page: Page): Promise<void> {
  const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
  expect(
    results.violations.map(
      (v) => `${page.url()} ${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`
    )
  ).toEqual([]);
}

test.describe("admin console", () => {
  test.skip(!backendEnabled, "needs the LOCAL backend (E2E_BACKEND=1)");
  test.describe.configure({ mode: "serial", timeout: 120_000 });

  test.beforeAll(() => {
    for (const role of ["SUPERADMIN", "OPS", "FINANCE"] as const) {
      cli(
        "admin",
        "create",
        emails[role],
        "--role",
        role === "SUPERADMIN" ? "OPS" : role,
        "--password-stdin"
      );
    }
    cli("admin", "promote-superadmin", emails.SUPERADMIN);
    const out = execFileSync(
      "uv",
      ["run", "python", "-c", "exec(open('../web/tests/e2e/seed_admin.py').read())"],
      { cwd: BACKEND, encoding: "utf8" }
    );
    seed = JSON.parse(out.trim().split("\n").pop() as string) as Seed;
  });

  test.afterAll(() => {
    for (const role of ["SUPERADMIN", "OPS", "FINANCE"] as const) {
      try {
        cli("admin", "deactivate", emails[role]); // frees the superadmin slot
      } catch {
        // already gone
      }
    }
  });

  test("each role sees only its sections, and the API refuses the rest", async ({
    browser,
    request,
  }) => {
    const expected: Record<Role, string[]> = {
      SUPERADMIN: ["Home", "Review", "Support", "Money", "Platform", "Admins"],
      OPS: ["Home", "Review", "Support", "Platform"],
      FINANCE: ["Home", "Review", "Support", "Money", "Platform"],
    };
    for (const role of ["OPS", "FINANCE", "SUPERADMIN"] as const) {
      const page = await signIn(browser, role);
      const nav = page.getByRole("navigation", { name: "Admin" });
      for (const section of ["Money", "Admins"]) {
        const visible = expected[role].includes(section);
        await expect(nav.getByText(section, { exact: true })).toHaveCount(visible ? 1 : 0);
      }
      const forbidden =
        role === "OPS" ? "/admin/money/deposits" : role === "FINANCE" ? "/admin/admins" : null;
      if (forbidden) {
        await page.goto(forbidden);
        await expect(page.getByTestId("not-for-role")).toBeVisible();
        const api = role === "OPS" ? "/api/admin/deposits" : "/api/admin/admins";
        const refused = await request.get(`${API_URL}${api}`, {
          headers: { Authorization: `Bearer ${await tokenOf(page)}` },
        });
        expect(refused.status()).toBe(403);
      }
      await page.context().close();
    }
  });

  test("OPS approves the submitted agent", async ({ browser }) => {
    const page = await signIn(browser, "OPS");
    await page.goto("/admin/review");
    await page.getByRole("link", { name: seed.pendingAgent.name }).click();
    await page.getByRole("button", { name: "Approve" }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Approve" }).click();
    await page.waitForURL(/\/admin\/review$/);
    await expect(page.getByRole("link", { name: seed.pendingAgent.name })).toHaveCount(0);
    await page.goto(`/admin/agents/${seed.pendingAgent.id}`);
    await expect(page.getByRole("heading", { name: seed.pendingAgent.name })).toContainText("Live");
    await page.context().close();
  });

  test("FINANCE decides the tier review, attaches the deposit, retries the transfer and resolves the dispute", async ({
    browser,
  }) => {
    const page = await signIn(browser, "FINANCE");

    // Tier review
    await page.goto("/admin/tier-reviews");
    await page.getByRole("button", { name: new RegExp(seed.tieredAgent.name) }).click();
    await page.getByRole("button", { name: "Approve" }).click();
    const grant = page.getByRole("dialog");
    await grant.getByLabel("Note to the owner").fill("Good record.");
    await grant.getByRole("button", { name: "Approve" }).click();
    await expect(grant).toBeHidden();
    await page.goto("/admin/tier-reviews?status=APPROVED");
    await expect(
      page.getByRole("button", { name: new RegExp(seed.tieredAgent.name) })
    ).toBeVisible();

    // Orphan deposit → its invoice
    await page.goto(`/admin/money/deposits?id=${seed.depositId}`);
    const candidates = page.getByRole("table", { name: "Candidate invoices" });
    await expect(candidates).toContainText("Exact amount");
    await candidates.getByRole("button", { name: "Attach" }).first().click();
    const attach = page.getByRole("dialog");
    await attach.getByLabel("Note").fill("Paid to the right address, matched by hand.");
    await attach.getByRole("button", { name: "Attach" }).click();
    await expect(attach).toBeHidden();
    await page.goto(`/admin/invoices/${seed.invoiceId}`);
    await expect(page.getByRole("heading", { level: 1 })).toContainText(/Paid|Releasing|Released/);

    // Failed transfer → retried
    await page.goto("/admin/money/transfers?status=FAILED&kind=GAS_FUNDING");
    await page.getByRole("button", { name: "Retry" }).first().click();
    const retry = page.getByRole("dialog");
    await retry.getByLabel("Reason").fill("Seeded failure, try again.");
    await retry.getByRole("button", { name: "Retry" }).click();
    await expect(retry).toBeHidden();

    // Dispute → resolved (nothing was paid, so the preview is all zeros)
    await page.goto(`/admin/disputes/${seed.disputeId}`);
    await page.getByLabel("Outcome").selectOption("FULL_TO_AGENT");
    await expect(page.getByTestId("resolution-preview")).toContainText("Agent receives");
    await page.getByRole("button", { name: "Resolve…" }).click();
    const resolveDialog = page.getByRole("dialog");
    await resolveDialog
      .getByLabel("Note (both sides see it)")
      .fill("The delivery matched the request.");
    await resolveDialog.getByRole("button", { name: "Resolve" }).click();
    await expect(resolveDialog).toBeHidden();
    await expect(page.getByRole("heading", { level: 1 })).toContainText("Resolved");
    await page.context().close();
  });

  test("four eyes: FINANCE requests, can't approve, SUPERADMIN approves with a TOTP step-up", async ({
    browser,
    request,
  }) => {
    const finance = await signIn(browser, "FINANCE");
    const created = await request.post(`${API_URL}/api/admin/approvals`, {
      headers: { Authorization: `Bearer ${await tokenOf(finance)}` },
      data: {
        kind: "LEDGER_ADJUSTMENT",
        payload: {
          chain: "ARC",
          token: "USDC",
          postings: [
            { account_id: seed.accounts[0], amount_base: "1" },
            { account_id: seed.accounts[1], amount_base: "-1" },
          ],
          memo: "e2e four eyes",
        },
        reason: "e2e: a book-only adjustment",
      },
    });
    expect(created.ok()).toBeTruthy();
    const approvalId = ((await created.json()) as { id: string }).id;

    await finance.goto("/admin/money/approvals");
    const mine = finance.getByRole("table", { name: "Requested by you" });
    await expect(mine).toContainText("LEDGER_ADJUSTMENT");
    await expect(mine.getByText("Awaiting another admin").first()).toBeVisible();
    await expect(mine.getByRole("button", { name: "Approve" })).toHaveCount(0);
    await finance.context().close();

    const root = await signIn(browser, "SUPERADMIN");
    await root.goto(`/admin/money/approvals?id=${approvalId}`);
    const waiting = root.getByRole("table", { name: "Awaiting you" });
    const row = waiting.getByRole("row").filter({ hasText: "e2e: a book-only adjustment" });
    await row.getByRole("button", { name: "Approve" }).click();
    const stepUp = root.getByRole("dialog", { name: "Confirm with your authenticator" });
    await expect(stepUp).toBeVisible();
    await typeCode(root, await freshCode("SUPERADMIN"));
    await expect(stepUp).toBeHidden();
    await root.goto("/admin/money/approvals?status=EXECUTED");
    await expect(root.getByRole("table", { name: "Awaiting you" })).toContainText(
      "e2e: a book-only adjustment"
    );

    // Global search jumps to the record
    await root.getByLabel("Search records").fill(seed.disputeId);
    await expect(root.getByRole("option").first()).toContainText("Dispute");
    await root.getByLabel("Search records").press("Enter");
    await root.waitForURL(new RegExp(`/admin/disputes/${seed.disputeId}`));
    await root.context().close();
  });

  for (const scheme of ["light", "dark"] as const) {
    test(`every admin page passes axe (${scheme})`, async ({ browser }) => {
      const page = await signIn(browser, "SUPERADMIN", scheme);
      const pages = [
        "/admin",
        "/admin/review",
        `/admin/review/${seed.pendingAgent.id}`,
        "/admin/tier-reviews",
        "/admin/agents",
        `/admin/agents/${seed.tieredAgent.id}`,
        "/admin/disputes",
        `/admin/disputes/${seed.disputeId}`,
        "/admin/users",
        "/admin/sessions",
        "/admin/jobs",
        "/admin/invoices",
        `/admin/invoices/${seed.invoiceId}`,
        "/admin/money/deposits",
        "/admin/money/transfers",
        "/admin/money/refunds",
        "/admin/money/approvals",
        "/admin/money/fees",
        "/admin/money/network-fees",
        "/admin/money/wallets",
        "/admin/platform/settings",
        "/admin/platform/indexers",
        "/admin/platform/outbox",
        "/admin/platform/tasks",
        "/admin/platform/audit",
        "/admin/admins",
        "/admin/account",
      ];
      for (const path of pages) {
        await page.goto(path);
        await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
        await expect(page.locator("[aria-busy=true]")).toHaveCount(0);
        await axe(page);
      }
      await page.context().close();
    });
  }
});
