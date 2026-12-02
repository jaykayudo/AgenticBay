import { describe, expect, it } from "vitest";

import { activeFilterCount, browseQuery, parseBrowse } from "@/components/agents/url-state";

describe("agents URL state", () => {
  it("parses every filter and drops bad values", () => {
    const state = parseBrowse(
      new URLSearchParams(
        "q=pdf&categories=Data,%20Writing&min_price=1.5&max_price=abc&min_rating=4.5&chain=solana&funded=true&sort=jobs&page=3"
      )
    );
    expect(state).toEqual({
      q: "pdf",
      filters: {
        categories: ["Data", "Writing"],
        min_price: "1.5",
        max_price: undefined,
        min_rating: "4.5",
        chain: "SOLANA",
        funded: true,
      },
      sort: "jobs",
      page: 3,
    });
  });

  it("falls back to defaults for unknown values", () => {
    const state = parseBrowse(
      new URLSearchParams("chain=BITCOIN&sort=cheapest&page=-2&min_rating=9")
    );
    expect(state.filters.chain).toBeUndefined();
    expect(state.filters.min_rating).toBeUndefined();
    expect(state.sort).toBe("relevance");
    expect(state.page).toBe(1);
  });

  it("round-trips and leaves defaults out", () => {
    const query = "categories=Data%2CCode&min_price=2&chain=ARC&funded=true&sort=rating&page=2";
    expect(browseQuery(parseBrowse(new URLSearchParams(query)))).toBe(query);
    expect(browseQuery(parseBrowse(new URLSearchParams("")))).toBe("");
  });

  it("counts filter groups, a price range as one", () => {
    expect(
      activeFilterCount({ categories: ["a", "b"], min_price: "1", max_price: "9", funded: true })
    ).toBe(3);
    expect(activeFilterCount({ categories: [] })).toBe(0);
  });
});
