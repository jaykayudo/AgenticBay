import { describe, expect, it } from "vitest";

import { ApiError, errorMessage, toApiError } from "@/lib/api/errors";

describe("toApiError", () => {
  it("reads a plain detail", () => {
    const error = toApiError(400, { detail: "Bad code." });
    expect(error.message).toBe("Bad code.");
    expect(error.code).toBeNull();
  });

  it("reads a coded detail", () => {
    const error = toApiError(409, {
      detail: { code: "EMAIL_TAKEN", message: "An account exists." },
    });
    expect(error).toBeInstanceOf(ApiError);
    expect(error.code).toBe("EMAIL_TAKEN");
    expect(error.status).toBe(409);
  });

  it("maps validation errors to fields", () => {
    const error = toApiError(422, { detail: [{ loc: ["body", "email"], msg: "Enter an email" }] });
    expect(error.code).toBe("VALIDATION_ERROR");
    expect(error.fields).toEqual({ email: "Enter an email" });
    expect(error.message).toBe("Enter an email");
  });

  it("keeps Retry-After and hides server errors", () => {
    const error = toApiError(503, null, "30");
    expect(error.retryAfter).toBe(30);
    expect(errorMessage(error)).toMatch(/try again/i);
  });
});
