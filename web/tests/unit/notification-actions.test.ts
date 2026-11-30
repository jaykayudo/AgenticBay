import { describe, expect, it } from "vitest";

import { actionFor, registerActions } from "@/lib/notifications/actions";

describe("notification actions (D-121)", () => {
  it("prefers the stored event name", () => {
    expect(actionFor({ type: "SYSTEM", data: { event: "api_key_created" } })).toEqual({
      label: "View API keys",
      href: "/settings?tab=api-keys",
    });
  });

  it("falls back to the notification type", () => {
    expect(actionFor({ type: "ACCOUNT_SECURITY", data: {} })?.href).toBe("/settings?tab=security");
  });

  it("has no action when nothing matches", () => {
    expect(actionFor({ type: "SYSTEM", data: { event: "something_new" } })).toBeNull();
  });

  it("sends payment and delivery notices to their session (Phase 14)", () => {
    expect(
      actionFor({ type: "JOB_DELIVERED", data: { event: "job_delivered", session_id: "s1" } })
    ).toEqual({
      label: "Review delivery",
      href: "/user-dashboard/sessions/s1",
    });
    expect(actionFor({ type: "REFUND_HELD", data: { event: "refund_held" } })?.href).toBe(
      "/user-dashboard/payments"
    );
  });

  it("lets later phases register targets that use the data", () => {
    registerActions({
      job_delivered: (data) => ({
        label: "Review delivery",
        href: `/user-dashboard/jobs/${String(data.job_id)}`,
      }),
    });
    expect(
      actionFor({ type: "JOB_DELIVERED", data: { event: "job_delivered", job_id: "j1" } })
    ).toEqual({
      label: "Review delivery",
      href: "/user-dashboard/jobs/j1",
    });
  });
});
