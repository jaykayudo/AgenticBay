import { readFileSync } from "node:fs";

import type { APIRequestContext, Page } from "@playwright/test";

export const backendEnabled = process.env.E2E_BACKEND === "1";

/** A fresh address per run so registrations never collide. */
export function uniqueEmail(tag: string): string {
  return `e2e-${tag}-${Date.now()}-${Math.floor(Math.random() * 1e4)}@example.com`;
}

/** Every console-delivered email to `email`, oldest first (the text parts). */
function mailsTo(email: string): string[] {
  const files = (process.env.E2E_MAIL_LOG ?? "").split(",").filter(Boolean);
  if (files.length === 0) throw new Error("Set E2E_MAIL_LOG to the API/worker log files.");
  const mails: string[] = [];
  for (const file of files) {
    let text = "";
    try {
      text = readFileSync(file, "utf8");
    } catch {
      continue;
    }
    for (const block of text.split("EMAIL (console delivery, not sent)").slice(1)) {
      if (block.includes(`To:      ${email}`)) mails.push(block);
    }
  }
  return mails;
}

/** How many emails `email` has had so far (pass it to `codeFor` to wait for a new one). */
export function mailCount(email: string): number {
  return mailsTo(email).length;
}

/** The 6-digit code in the first email to `email` after the first `after` ones. */
export async function codeFor(email: string, after = 0, timeoutMs = 20_000): Promise<string> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const fresh = mailsTo(email).slice(after);
    for (let i = fresh.length - 1; i >= 0; i -= 1) {
      const match = fresh[i].match(/code is: (\d{6})/);
      if (match) return match[1];
    }
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
  throw new Error(`No new code emailed to ${email} within ${timeoutMs} ms`);
}

/** The `?token=` of the `path` link in the first email to `email` after the first `after`. */
export async function linkTokenFor(
  email: string,
  path: string,
  after = 0,
  timeoutMs = 20_000
): Promise<string> {
  const deadline = Date.now() + timeoutMs;
  const pattern = new RegExp(`${path.replace(/[/]/g, "\\/")}\\?token=([\\w-]+)`);
  while (Date.now() < deadline) {
    for (const mail of mailsTo(email).slice(after)) {
      const match = mail.match(pattern);
      if (match) return match[1];
    }
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
  throw new Error(`No ${path} link emailed to ${email} within ${timeoutMs} ms`);
}

export async function typeCode(page: Page, code: string): Promise<void> {
  await page.getByLabel("Digit 1").click();
  await page.keyboard.type(code);
}

export const PASSWORD = "e2e-Correct-Horse-42!";

/** The backend the app talks to (the e2e build's NEXT_PUBLIC_API_URL). */
export const API_URL = process.env.E2E_API_URL ?? "http://localhost:8000";

/** Register through the UI and land on the dashboard; the address and password. */
export async function signUp(page: Page, tag: string): Promise<string> {
  const email = uniqueEmail(tag);
  await page.goto("/register");
  await page.getByLabel("First name").fill("Test");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password", { exact: true }).fill(PASSWORD);
  await page.getByRole("checkbox").check();
  await page.getByRole("button", { name: "Create account" }).click();
  await typeCode(page, await codeFor(email));
  await page.waitForURL(/\/user-dashboard\//);
  return email;
}

/** An access token for API calls the test makes itself (dev routes). */
export async function apiToken(request: APIRequestContext, email: string): Promise<string> {
  const response = await request.post(`${API_URL}/api/auth/password/login`, {
    data: { email, password: PASSWORD },
  });
  if (!response.ok())
    throw new Error(`login failed: ${response.status()} ${await response.text()}`);
  return ((await response.json()) as { access_token: string }).access_token;
}
