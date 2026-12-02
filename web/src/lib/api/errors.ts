/** One error shape for everything the backend can answer:
 * `{detail: "text"}`, `{detail: {code, message}}`, or FastAPI's validation list. */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string | null;
  readonly fields: Record<string, string>;
  readonly retryAfter: number | null;

  constructor(
    status: number,
    message: string,
    options: {
      code?: string | null;
      fields?: Record<string, string>;
      retryAfter?: number | null;
    } = {}
  ) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = options.code ?? null;
    this.fields = options.fields ?? {};
    this.retryAfter = options.retryAfter ?? null;
  }
}

type ValidationItem = { loc?: (string | number)[]; msg?: string };

/** Build an ApiError from a parsed error body. */
export function toApiError(
  status: number,
  body: unknown,
  retryAfterHeader?: string | null
): ApiError {
  const retryAfter = retryAfterHeader ? Number(retryAfterHeader) || null : null;
  const detail = (body as { detail?: unknown } | null)?.detail;
  if (typeof detail === "string") {
    return new ApiError(status, detail, { retryAfter });
  }
  if (detail && typeof detail === "object" && !Array.isArray(detail)) {
    const { code, message } = detail as { code?: string; message?: string };
    return new ApiError(status, message ?? "Something went wrong.", { code, retryAfter });
  }
  if (Array.isArray(detail)) {
    const fields: Record<string, string> = {};
    for (const item of detail as ValidationItem[]) {
      const name = String(item.loc?.[item.loc.length - 1] ?? "form");
      fields[name] = item.msg ?? "Invalid value.";
    }
    const first = Object.values(fields)[0] ?? "Check the form.";
    return new ApiError(status, first, { code: "VALIDATION_ERROR", fields, retryAfter });
  }
  return new ApiError(
    status,
    status >= 500 ? "Something went wrong. Try again." : "Request failed.",
    {
      retryAfter,
    }
  );
}

/** A short message for any thrown value. */
export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  if (error instanceof Error) return error.message;
  return "Something went wrong.";
}
