import type { MarketplaceFilters, MarketplaceSort } from "@/lib/api/queries";

/** Everything the agents page keeps in its URL (shareable, back-button friendly). */
export type BrowseState = {
  q: string;
  filters: MarketplaceFilters;
  sort: MarketplaceSort;
  page: number;
};

const SORTS: MarketplaceSort[] = ["relevance", "rating", "jobs", "price_asc", "price_desc"];
const CHAINS = ["ARC", "SOLANA", "STELLAR"];
const DECIMAL = /^\d+(\.\d+)?$/;

export function parseBrowse(params: URLSearchParams): BrowseState {
  const decimal = (key: string) => {
    const v = params.get(key)?.trim() ?? "";
    return DECIMAL.test(v) ? v : undefined;
  };
  const rating = decimal("min_rating");
  const chain = params.get("chain")?.toUpperCase();
  const sort = params.get("sort") as MarketplaceSort | null;
  const page = Number(params.get("page") ?? "1");
  return {
    q: params.get("q")?.trim() ?? "",
    filters: {
      categories: (params.get("categories") ?? "")
        .split(",")
        .map((c) => c.trim())
        .filter(Boolean),
      min_price: decimal("min_price"),
      max_price: decimal("max_price"),
      min_rating: rating && Number(rating) > 0 && Number(rating) <= 5 ? rating : undefined,
      chain: chain && CHAINS.includes(chain) ? chain : undefined,
      funded: params.get("funded") === "true",
    },
    sort: sort && SORTS.includes(sort) ? sort : "relevance",
    page: Number.isInteger(page) && page > 0 ? page : 1,
  };
}

/** The query string for a state; defaults are left out. */
export function browseQuery(state: BrowseState): string {
  const p = new URLSearchParams();
  if (state.q) p.set("q", state.q);
  const f = state.filters;
  if (f.categories?.length) p.set("categories", f.categories.join(","));
  if (f.min_price) p.set("min_price", f.min_price);
  if (f.max_price) p.set("max_price", f.max_price);
  if (f.min_rating) p.set("min_rating", f.min_rating);
  if (f.chain) p.set("chain", f.chain);
  if (f.funded) p.set("funded", "true");
  if (state.sort !== "relevance") p.set("sort", state.sort);
  if (state.page > 1) p.set("page", String(state.page));
  return p.toString();
}

/** How many filter groups are set (shown on the mobile Filters button). */
export function activeFilterCount(f: MarketplaceFilters): number {
  return [f.categories?.length, f.min_price || f.max_price, f.min_rating, f.chain, f.funded].filter(
    Boolean
  ).length;
}

export const EMPTY_FILTERS: MarketplaceFilters = { categories: [], funded: false };
