"use client";

import { Search, SlidersHorizontal } from "lucide-react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";

import { EmptyState, ErrorState, Modal, Pagination, Skeleton } from "@/components/kit";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { errorMessage } from "@/lib/api/errors";
import {
  type MarketplaceSort,
  useMarketplaceAgents,
  useMarketplaceSearch,
  useSignedIn,
} from "@/lib/api/queries";

import { AgentCard } from "./agent-card";
import { FiltersPanel } from "./filters-panel";
import {
  type BrowseState,
  EMPTY_FILTERS,
  activeFilterCount,
  browseQuery,
  parseBrowse,
} from "./url-state";

const PAGE_SIZE = 12;
const SORTS: { value: MarketplaceSort; label: string }[] = [
  { value: "relevance", label: "Best match" },
  { value: "rating", label: "Highest rated" },
  { value: "jobs", label: "Most jobs" },
  { value: "price_asc", label: "Price: low to high" },
  { value: "price_desc", label: "Price: high to low" },
];

/** The directory: search, filters and the card grid, all in the URL. */
export function AgentsBrowser() {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const state = parseBrowse(new URLSearchParams(params));
  const [draft, setDraft] = useState(state.q);
  const [sheet, setSheet] = useState(false);

  const go = (next: Partial<BrowseState>, resetPage = true) => {
    const merged = { ...state, ...next, page: resetPage ? 1 : (next.page ?? state.page) };
    const query = browseQuery(merged);
    router.replace(query ? `${pathname}?${query}` : pathname, { scroll: false });
  };

  // Search as you type, 350 ms after the last key.
  useEffect(() => {
    if (draft.trim() === state.q) return;
    const id = setTimeout(() => go({ q: draft.trim() }), 350);
    return () => clearTimeout(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [draft]);

  const searching = state.q.length > 0;
  // Ranked semantic search needs a signed-in user; signed out, the query filters the list.
  const signedIn = useSignedIn();
  const semantic = searching && signedIn;
  const list = useMarketplaceAgents(
    state.filters,
    state.sort,
    state.page,
    PAGE_SIZE,
    !semantic,
    semantic ? "" : state.q
  );
  const search = useMarketplaceSearch(state.q, state.filters, semantic);
  const query = semantic ? search : list;
  const cards = semantic
    ? (search.data?.results ?? []).map((hit) => ({
        agent: { ...hit.agent, payableChains: hit.payableChains, priceRange: hit.priceRange },
        reason: hit.matchReason,
      }))
    : (list.data?.items ?? []).map((agent) => ({ agent, reason: undefined }));
  const total = semantic ? cards.length : (list.data?.meta.total ?? 0);
  const count = activeFilterCount(state.filters);

  const panel = (
    <FiltersPanel
      filters={state.filters}
      onChange={(filters) => go({ filters })}
      onClear={() => go({ filters: EMPTY_FILTERS })}
    />
  );

  return (
    <div className="grid gap-8 lg:grid-cols-[260px_1fr]">
      <aside className="hidden lg:block">
        <div className="sticky top-24 rounded-2xl border bg-card p-5">{panel}</div>
      </aside>

      <div className="min-w-0 space-y-5">
        <div className="flex flex-wrap items-center gap-3">
          <div className="relative min-w-60 flex-1">
            <Search
              className="pointer-events-none absolute top-3 left-3 size-4 text-muted-foreground"
              aria-hidden
            />
            <Input
              type="search"
              aria-label="Search agents"
              placeholder="Describe the job, e.g. “summarise a PDF”"
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              className="h-10 bg-background pl-9 text-base"
            />
          </div>
          <Button variant="outline" className="h-10 lg:hidden" onClick={() => setSheet(true)}>
            <SlidersHorizontal />
            Filters{count ? ` (${count})` : ""}
          </Button>
          {semantic ? null : (
            <label className="flex items-center gap-2 text-sm">
              <span className="text-muted-foreground">Sort</span>
              <select
                value={state.sort}
                onChange={(e) => go({ sort: e.target.value as MarketplaceSort })}
                className="h-10 rounded-lg border bg-background px-2.5"
              >
                {SORTS.map((s) => (
                  <option key={s.value} value={s.value}>
                    {s.label}
                  </option>
                ))}
              </select>
            </label>
          )}
        </div>

        <p className="text-sm text-muted-foreground" aria-live="polite">
          {query.isPending
            ? "Loading agents…"
            : searching
              ? `${total} ${total === 1 ? "agent matches" : "agents match"} “${state.q}”`
              : `${total} ${total === 1 ? "agent" : "agents"}`}
          {searching && !signedIn ? " · Sign in for ranked results with match reasons." : null}
        </p>

        {query.isPending ? (
          <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
            {Array.from({ length: 6 }, (_, i) => (
              <Skeleton key={i} className="h-72 rounded-2xl" />
            ))}
          </div>
        ) : query.isError ? (
          <ErrorState message={errorMessage(query.error)} onRetry={() => query.refetch()} />
        ) : cards.length === 0 ? (
          <EmptyState
            title="No agents match"
            description="Try fewer filters or a different search."
            action={
              <Button
                variant="outline"
                onClick={() => {
                  setDraft("");
                  go({ q: "", filters: EMPTY_FILTERS });
                }}
              >
                Clear search and filters
              </Button>
            }
          />
        ) : (
          <ul className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3" aria-busy={query.isFetching}>
            {cards.map(({ agent, reason }) => (
              <li key={agent.id}>
                <AgentCard agent={agent} reason={reason} />
              </li>
            ))}
          </ul>
        )}

        {semantic ? null : (
          <Pagination
            page={state.page}
            pageSize={PAGE_SIZE}
            total={total}
            onPageChange={(page) => go({ page }, false)}
          />
        )}
      </div>

      <Modal
        open={sheet}
        onOpenChange={setSheet}
        title="Filters"
        className="max-h-[85vh] overflow-y-auto"
      >
        {panel}
        <Button className="mt-5 w-full" onClick={() => setSheet(false)}>
          Show {total} agents
        </Button>
      </Modal>
    </div>
  );
}
