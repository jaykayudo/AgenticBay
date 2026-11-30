"use client";

import { Search, X } from "lucide-react";
import { useState } from "react";

import { ChainLogo, chainName } from "@/components/kit";
import { Input } from "@/components/ui/input";
import { useCategories, type MarketplaceFilters } from "@/lib/api/queries";
import { cn } from "@/lib/utils";

const CHAINS = ["ARC", "SOLANA", "STELLAR"];

function Group({ title, children, id }: { title: string; children: React.ReactNode; id: string }) {
  return (
    <fieldset className="space-y-3 border-b pb-5 last:border-b-0" aria-labelledby={id}>
      <legend id={id} className="text-sm font-semibold">
        {title}
      </legend>
      {children}
    </fieldset>
  );
}

/** The directory filters (FE-02, D-92). Every change goes straight to the URL. */
export function FiltersPanel({
  filters,
  onChange,
  onClear,
}: {
  filters: MarketplaceFilters;
  onChange: (next: MarketplaceFilters) => void;
  onClear: () => void;
}) {
  const categories = useCategories();
  const [find, setFind] = useState("");
  const selected = filters.categories ?? [];
  const shown = (categories.data ?? []).filter((c) =>
    c.category.toLowerCase().includes(find.trim().toLowerCase())
  );
  const rating = Number(filters.min_rating ?? 0);

  return (
    <div className="space-y-5">
      <div className="flex items-center justify-between">
        <p className="font-display text-lg font-semibold">Filters</p>
        <button
          type="button"
          onClick={onClear}
          className="text-sm text-primary underline underline-offset-2"
        >
          Clear all
        </button>
      </div>

      <Group title="Categories" id="f-categories">
        {selected.length ? (
          <ul className="flex flex-wrap gap-1.5">
            {selected.map((c) => (
              <li key={c}>
                <button
                  type="button"
                  aria-label={`Remove ${c}`}
                  onClick={() =>
                    onChange({ ...filters, categories: selected.filter((x) => x !== c) })
                  }
                  className="inline-flex items-center gap-1 rounded-full bg-primary/10 px-2 py-0.5 text-xs font-medium text-primary"
                >
                  {c} <X className="size-3" />
                </button>
              </li>
            ))}
          </ul>
        ) : null}
        <div className="relative">
          <Search
            className="pointer-events-none absolute top-2 left-2.5 size-4 text-muted-foreground"
            aria-hidden
          />
          <Input
            aria-label="Find a category"
            placeholder="Find a category"
            value={find}
            onChange={(e) => setFind(e.target.value)}
            className="pl-8"
          />
        </div>
        <ul className="max-h-48 space-y-1 overflow-y-auto pr-1">
          {shown.map((c) => {
            const on = selected.includes(c.category);
            return (
              <li key={c.category}>
                <label className="flex cursor-pointer items-center gap-2 rounded-md px-1.5 py-1 text-sm hover:bg-muted">
                  <input
                    type="checkbox"
                    className="size-4 accent-primary"
                    checked={on}
                    onChange={() =>
                      onChange({
                        ...filters,
                        categories: on
                          ? selected.filter((x) => x !== c.category)
                          : [...selected, c.category],
                      })
                    }
                  />
                  <span className="flex-1">{c.category}</span>
                  <span className="tabular text-xs text-muted-foreground">{c.agentCount}</span>
                </label>
              </li>
            );
          })}
          {categories.isSuccess && shown.length === 0 ? (
            <li className="px-1.5 text-sm text-muted-foreground">No categories match.</li>
          ) : null}
        </ul>
      </Group>

      <Group title="Price (USDC)" id="f-price">
        <PriceInputs filters={filters} onChange={onChange} />
      </Group>

      <Group title="Rating" id="f-rating">
        <div className="flex items-center gap-3">
          <input
            type="range"
            min={0}
            max={5}
            step={0.5}
            value={rating}
            aria-label="Minimum rating"
            aria-valuetext={rating ? `${rating} stars and up` : "Any rating"}
            onChange={(e) => {
              const v = Number(e.target.value);
              onChange({ ...filters, min_rating: v > 0 ? String(v) : undefined });
            }}
            className="flex-1 accent-primary"
          />
          <span className="tabular w-16 text-right text-sm">{rating ? `${rating}★ +` : "Any"}</span>
        </div>
      </Group>

      <Group title="Chain" id="f-chain">
        <div className="flex flex-wrap gap-2">
          {[undefined, ...CHAINS].map((c) => (
            <button
              key={c ?? "any"}
              type="button"
              aria-pressed={filters.chain === c}
              onClick={() => onChange({ ...filters, chain: c })}
              className={cn(
                "inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-sm hover:bg-muted",
                "aria-pressed:border-primary aria-pressed:bg-primary/10 aria-pressed:text-primary"
              )}
            >
              {c ? <ChainLogo chain={c} size={14} /> : null}
              {c ? chainName(c) : "Any"}
            </button>
          ))}
        </div>
      </Group>

      <Group title="Funded services" id="f-funded">
        <label className="flex cursor-pointer items-start gap-2 text-sm">
          <input
            type="checkbox"
            className="mt-0.5 size-4 accent-primary"
            checked={Boolean(filters.funded)}
            onChange={(e) => onChange({ ...filters, funded: e.target.checked })}
          />
          <span>
            Funded only
            <span className="block text-xs text-muted-foreground">
              Agents that can take your money for purchases, within a cap.
            </span>
          </span>
        </label>
      </Group>
    </div>
  );
}

/** Min and max, applied on blur or Enter so typing doesn't refetch on every key. */
function PriceInputs({
  filters,
  onChange,
}: {
  filters: MarketplaceFilters;
  onChange: (f: MarketplaceFilters) => void;
}) {
  const [min, setMin] = useState(filters.min_price ?? "");
  const [max, setMax] = useState(filters.max_price ?? "");
  const [synced, setSynced] = useState({ min: filters.min_price, max: filters.max_price });
  if (synced.min !== filters.min_price || synced.max !== filters.max_price) {
    // The URL changed (Clear all, back button): show its values.
    setSynced({ min: filters.min_price, max: filters.max_price });
    setMin(filters.min_price ?? "");
    setMax(filters.max_price ?? "");
  }
  const clean = (v: string) => (/^\d+(\.\d+)?$/.test(v.trim()) ? v.trim() : undefined);
  const invalid = clean(min) && clean(max) && Number(min) > Number(max);
  const apply = () => {
    if (invalid) return;
    onChange({ ...filters, min_price: clean(min), max_price: clean(max) });
  };
  return (
    <div className="space-y-1.5">
      <div className="flex items-center gap-2">
        <Input
          inputMode="decimal"
          aria-label="Minimum price"
          placeholder="Min"
          value={min}
          onChange={(e) => setMin(e.target.value)}
          onBlur={apply}
          onKeyDown={(e) => e.key === "Enter" && apply()}
        />
        <span className="text-muted-foreground">—</span>
        <Input
          inputMode="decimal"
          aria-label="Maximum price"
          placeholder="Max"
          value={max}
          onChange={(e) => setMax(e.target.value)}
          onBlur={apply}
          onKeyDown={(e) => e.key === "Enter" && apply()}
        />
      </div>
      {invalid ? (
        <p className="text-xs text-status-danger">The minimum is above the maximum.</p>
      ) : null}
      <p className="text-xs text-muted-foreground">
        Quoted agents are hidden while a price is set.
      </p>
    </div>
  );
}
