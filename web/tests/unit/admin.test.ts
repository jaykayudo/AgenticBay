import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { fromBase } from "@/components/admin/kit";
import { subtract } from "@/components/admin/support/disputes";
import { adminRequest } from "@/lib/admin/client";
import { commandsFor, filterCommands } from "@/lib/admin/commands";
import { canOpen, can, sectionsFor } from "@/lib/admin/nav";
import { useAdminSession } from "@/lib/admin/session";
import { useStepUp } from "@/lib/admin/step-up";

describe("role navigation (D-60)", () => {
  it("shows each role only its sections", () => {
    const titles = (role: "SUPERADMIN" | "OPS" | "FINANCE") =>
      sectionsFor(role).map((s) => s.title);
    expect(titles("SUPERADMIN")).toEqual([
      "Home",
      "Review",
      "Support",
      "Money",
      "Platform",
      "Admins",
    ]);
    expect(titles("OPS")).toEqual(["Home", "Review", "Support", "Platform"]);
    expect(titles("FINANCE")).toEqual(["Home", "Review", "Support", "Money", "Platform"]);
  });

  it("refuses pages outside the role, including detail pages", () => {
    expect(canOpen("OPS", "/admin/money/deposits")).toBe(false);
    expect(canOpen("OPS", "/admin/admins")).toBe(false);
    expect(canOpen("FINANCE", "/admin/admins")).toBe(false);
    expect(canOpen("FINANCE", "/admin/money/approvals")).toBe(true);
    expect(canOpen("OPS", "/admin/users/123")).toBe(true);
    expect(canOpen("OPS", "/admin/account")).toBe(true);
  });

  it("mirrors the backend's action matrix", () => {
    expect(can("OPS", "agent.review")).toBe(true);
    expect(can("FINANCE", "agent.review")).toBe(false);
    expect(can("FINANCE", "dispute.resolve")).toBe(true);
    expect(can("OPS", "dispute.resolve")).toBe(false);
    expect(can("FINANCE", "treasury.write")).toBe(false);
    expect(can(null, "dispute.note")).toBe(false);
  });

  it("offers only the role's commands, filtered by words", () => {
    const ops = commandsFor("OPS").map((c) => c.label);
    expect(ops).toContain("Approve or reject an agent…");
    expect(ops).not.toContain("Retry a failed transfer…");
    expect(ops.some((l) => l.includes("Money"))).toBe(false);
    const finance = commandsFor("FINANCE");
    expect(filterCommands(finance, "retry transfer").map((c) => c.href)).toEqual([
      "/admin/money/transfers?status=FAILED",
    ]);
  });
});

describe("amounts", () => {
  it("formats base units with the token's decimals", () => {
    expect(fromBase("1500000", "USDC")).toBe("1.5");
    expect(fromBase("1234567890", "USDC")).toBe("1,234.56789");
    expect(fromBase("5", "XLM")).toBe("0.0000005");
    expect(fromBase("42", "UNKNOWN")).toBe("42");
  });

  it("subtracts decimal strings exactly", () => {
    expect(subtract("10", "6")).toBe("4");
    expect(subtract("10", "6.25")).toBe("3.75");
    expect(subtract("0.3", "0.1")).toBe("0.2");
    expect(subtract("1", "2")).toBeNull();
    expect(subtract("1", "x")).toBeNull();
  });
});

describe("the admin client", () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    vi.stubGlobal("fetch", fetchMock);
    useAdminSession.setState({ accessToken: "access", status: "authenticated", admin: null });
  });

  afterEach(() => {
    fetchMock.mockReset();
    vi.unstubAllGlobals();
    useStepUp.setState({ pending: null });
  });

  const json = (status: number, body: unknown) =>
    new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

  it("asks for a TOTP code on STEP_UP_REQUIRED and retries with the step-up token", async () => {
    fetchMock
      .mockResolvedValueOnce(
        json(403, { detail: { code: "STEP_UP_REQUIRED", message: "Needs a code." } })
      )
      .mockResolvedValueOnce(json(200, { status: "EXECUTED" }));
    const call = adminRequest<{ status: string }>("POST", "/admin/approvals/1/approve", {
      body: {},
    });
    await vi.waitFor(() => expect(useStepUp.getState().pending?.message).toBe("Needs a code."));
    useStepUp.getState().settle("step-token");
    await expect(call).resolves.toEqual({ status: "EXECUTED" });
    const retry = fetchMock.mock.calls[1][1] as RequestInit;
    expect((retry.headers as Record<string, string>)["X-Admin-Step-Up"]).toBe("step-token");
    expect((retry.headers as Record<string, string>).Authorization).toBe("Bearer access");
  });

  it("gives up when the admin cancels the step-up", async () => {
    fetchMock.mockResolvedValueOnce(
      json(403, { detail: { code: "STEP_UP_REQUIRED", message: "Needs a code." } })
    );
    const call = adminRequest("POST", "/admin/approvals/1/approve", { body: {} });
    await vi.waitFor(() => expect(useStepUp.getState().pending).not.toBeNull());
    useStepUp.getState().settle(null);
    await expect(call).rejects.toMatchObject({ code: "STEP_UP_CANCELLED" });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("passes other refusals through without a prompt", async () => {
    fetchMock.mockResolvedValueOnce(json(403, { detail: "Your admin role can't do this." }));
    await expect(adminRequest("GET", "/admin/admins")).rejects.toMatchObject({ status: 403 });
    expect(useStepUp.getState().pending).toBeNull();
  });
});
