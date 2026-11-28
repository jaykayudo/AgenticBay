"use client";

import { SlidersHorizontal } from "lucide-react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";

import { Button } from "@/components/ui/button";

import { Modal } from "./dialog";

export type FilterOption = { value: string; label: string };
export type FilterField =
  | { key: string; label: string; type: "select"; options: FilterOption[] }
  | { key: string; label: string; type: "multi"; options: FilterOption[] }
  | { key: string; label: string; type: "toggle" }
  | { key: string; label: string; type: "date-range" };

/** Filter values as URL params: multi values are comma lists, a date range is `key_from`/`key_to`. */
export type FilterValues = Record<string, string>;

export function readFilters(params: URLSearchParams, fields: FilterField[]): FilterValues {
  const values: FilterValues = {};
  for (const field of fields) {
    const keys =
      field.type === "date-range" ? [`${field.key}_from`, `${field.key}_to`] : [field.key];
    for (const key of keys) {
      const value = params.get(key);
      if (value) values[key] = value;
    }
  }
  return values;
}

/** How many fields have a value (shown on the button). */
export function countActive(values: FilterValues, fields: FilterField[]): number {
  return fields.filter((field) =>
    field.type === "date-range"
      ? values[`${field.key}_from`] || values[`${field.key}_to`]
      : values[field.key]
  ).length;
}

/** The new query string: filters replaced, the page reset, other params kept. */
export function applyFilters(
  params: URLSearchParams,
  fields: FilterField[],
  values: FilterValues
): string {
  const next = new URLSearchParams(params);
  for (const field of fields) {
    const keys =
      field.type === "date-range" ? [`${field.key}_from`, `${field.key}_to`] : [field.key];
    for (const key of keys) {
      if (values[key]) next.set(key, values[key]);
      else next.delete(key);
    }
  }
  next.delete("page");
  return next.toString();
}

/** The filter form; also usable without the URL (tests, the kit page). */
export function FilterForm({
  fields,
  values,
  onChange,
}: {
  fields: FilterField[];
  values: FilterValues;
  onChange: (values: FilterValues) => void;
}) {
  const set = (key: string, value: string) => onChange({ ...values, [key]: value });
  return (
    <div className="space-y-5">
      {fields.map((field) => (
        <fieldset key={field.key} className="space-y-2">
          <legend className="text-sm font-medium">{field.label}</legend>
          {field.type === "select" ? (
            <div className="flex flex-wrap gap-2">
              {[{ value: "", label: "Any" }, ...field.options].map((option) => (
                <Chip
                  key={option.value || "any"}
                  active={(values[field.key] ?? "") === option.value}
                  onClick={() => set(field.key, option.value)}
                >
                  {option.label}
                </Chip>
              ))}
            </div>
          ) : null}
          {field.type === "multi" ? (
            <div className="flex flex-wrap gap-2">
              {field.options.map((option) => {
                const selected = (values[field.key] ?? "").split(",").filter(Boolean);
                const on = selected.includes(option.value);
                return (
                  <Chip
                    key={option.value}
                    active={on}
                    onClick={() =>
                      set(
                        field.key,
                        (on
                          ? selected.filter((v) => v !== option.value)
                          : [...selected, option.value]
                        ).join(",")
                      )
                    }
                  >
                    {option.label}
                  </Chip>
                );
              })}
            </div>
          ) : null}
          {field.type === "toggle" ? (
            <label className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={values[field.key] === "true"}
                onChange={(e) => set(field.key, e.target.checked ? "true" : "")}
                className="size-4 accent-primary"
              />
              Only show these
            </label>
          ) : null}
          {field.type === "date-range" ? (
            <div className="flex gap-2">
              <input
                type="date"
                aria-label={`${field.label} from`}
                value={values[`${field.key}_from`] ?? ""}
                onChange={(e) => set(`${field.key}_from`, e.target.value)}
                className="h-8 rounded-lg border border-input bg-transparent px-2 text-sm"
              />
              <input
                type="date"
                aria-label={`${field.label} to`}
                value={values[`${field.key}_to`] ?? ""}
                onChange={(e) => set(`${field.key}_to`, e.target.value)}
                className="h-8 rounded-lg border border-input bg-transparent px-2 text-sm"
              />
            </div>
          ) : null}
        </fieldset>
      ))}
    </div>
  );
}

function Chip({
  active,
  onClick,
  children,
}: {
  active: boolean;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      aria-pressed={active}
      onClick={onClick}
      className="rounded-full border px-3 py-1 text-sm transition-colors hover:bg-muted aria-pressed:border-primary aria-pressed:bg-primary/10 aria-pressed:text-primary"
    >
      {children}
    </button>
  );
}

/** "Filters (2)": opens the modal; Apply writes the values into the URL. */
export function FilterButton({ fields }: { fields: FilterField[] }) {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const current = readFilters(new URLSearchParams(params), fields);
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState<FilterValues>(current);
  const active = countActive(current, fields);

  const go = (values: FilterValues) => {
    const query = applyFilters(new URLSearchParams(params), fields, values);
    router.replace(query ? `${pathname}?${query}` : pathname, { scroll: false });
    setOpen(false);
  };

  return (
    <>
      <Button
        variant="outline"
        onClick={() => {
          setDraft(current);
          setOpen(true);
        }}
      >
        <SlidersHorizontal />
        Filters{active ? ` (${active})` : ""}
      </Button>
      <Modal
        open={open}
        onOpenChange={setOpen}
        title="Filters"
        footer={
          <>
            <Button variant="ghost" onClick={() => go({})}>
              Clear all
            </Button>
            <Button onClick={() => go(draft)}>Apply</Button>
          </>
        }
      >
        <FilterForm fields={fields} values={draft} onChange={setDraft} />
      </Modal>
    </>
  );
}
