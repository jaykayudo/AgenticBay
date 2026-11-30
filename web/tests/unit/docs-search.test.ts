import { describe, expect, it } from "vitest";

import { searchDocs } from "@/components/docs/DocsSearch";
import { DOCS_ROUTES } from "@/lib/docs/routes";

describe("docs search", () => {
  it("matches titles, tracks and keywords, every word", () => {
    expect(searchDocs("trustline payout")[0]?.href).toBe("/docs/build/getting-paid");
    expect(searchDocs("FundingGate").map((r) => r.href)).toContain("/docs/build/funded-services");
    expect(searchDocs("refund address").map((r) => r.href)).toContain("/docs/use/refunds");
    expect(searchDocs("")).toEqual([]);
    expect(searchDocs("zzz-nothing")).toEqual([]);
  });

  it("lists the three tracks with builders first", () => {
    expect(DOCS_ROUTES[0]).toBe("/docs/build/overview");
    expect(DOCS_ROUTES).toContain("/docs/use/support");
    expect(DOCS_ROUTES).toContain("/docs/api/marketplace");
  });
});
