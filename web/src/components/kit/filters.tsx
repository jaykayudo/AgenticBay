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
  | { key: string; label: string; type: "date-range"; singleDay?: boolean }
  | { key: string; label: string; type: "number-range"; unit?: string }
  | { key: string; label: string; type: "text"; placeholder?: string }
  | {
      key: string;
      label: string;
      type: "search-select";
      options: FilterOption[];
      placeholder?: string;
    };

/** Filter values as URL params: multi values are comma lists, a date range is
 * `key_from`/`key_to`, a number range `key_min`/`key_max`. */
export type FilterValues = Record<string, string>;

/** The URL params a field writes. */
export function fieldKeys(field: FilterField): string[] {
  if (field.type === "date-range") return [`${field.key}_from`, `${field.key}_to`];
  if (field.type === "number-range") return [`${field.key}_min`, `${field.key}_max`];
  return [field.key];
}

export function readFilters(params: URLSearchParams, fields: FilterField[]): FilterValues {
  const values: FilterValues = {};
  for (const field of fields) {
    const keys = fieldKeys(field);
    for (const key of keys) {
      const value = params.get(key);
      if (value) values[key] = value;
    }
  }
  return values;
}

/** How many fields have a value (shown on the button). */
export function countActive(values: FilterValues, fields: FilterField[]): number {
  return fields.filter((field) => fieldKeys(field).some((key) => values[key])).length;
}

/** The new query string: filters replaced, the page reset, other params kept. */
export function applyFilters(
  params: URLSearchParams,
  fields: FilterField[],
  values: FilterValues
): string {
  const next = new URLSearchParams(params);
  for (const field of fields) {
    for (const key of fieldKeys(field)) {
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
            <DateRange field={field} values={values} onChange={onChange} />
          ) : null}
          {field.type === "number-range" ? (
            <div className="flex items-center gap-2">
              {(["min", "max"] as const).map((end) => (
                <input
                  key={end}
                  type="number"
                  inputMode="decimal"
                  min={0}
                  step="any"
                  aria-label={`${field.label} ${end === "min" ? "minimum" : "maximum"}`}
                  placeholder={end === "min" ? "Min" : "Max"}
                  value={values[`${field.key}_${end}`] ?? ""}
                  onChange={(e) => set(`${field.key}_${end}`, e.target.value)}
                  className="h-8 w-28 rounded-lg border border-input bg-transparent px-2 text-sm"
                />
              ))}
              {field.unit ? (
                <span className="text-sm text-muted-foreground">{field.unit}</span>
              ) : null}
            </div>
          ) : null}
          {field.type === "text" ? (
            <input
              type="text"
              aria-label={field.label}
              placeholder={field.placeholder}
              value={values[field.key] ?? ""}
              onChange={(e) => set(field.key, e.target.value.trim())}
              className="h-8 w-full rounded-lg border border-input bg-transparent px-2 font-mono text-sm"
            />
          ) : null}
          {field.type === "search-select" ? (
            <SearchSelect
              label={field.label}
              options={field.options}
              placeholder={field.placeholder}
              value={values[field.key] ?? ""}
              onChange={(value) => set(field.key, value)}
            />
          ) : null}
        </fieldset>
      ))}
    </div>
  );
}

function DateRange({
  field,
  values,
  onChange,
}: {
  field: Extract<FilterField, { type: "date-range" }>;
  values: FilterValues;
  onChange: (values: FilterValues) => void;
}) {
  const fromKey = `${field.key}_from`;
  const toKey = `${field.key}_to`;
  const from = values[fromKey] ?? "";
  const to = values[toKey] ?? "";
  const single = !!from && from === to;
  const [singleDay, setSingleDay] = useState(single);
  const input = "h-8 rounded-lg border border-input bg-transparent px-2 text-sm";
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap gap-2">
        <input
          type="date"
          aria-label={singleDay ? `${field.label} day` : `${field.label} from`}
          value={from}
          onChange={(e) =>
            onChange({
              ...values,
              [fromKey]: e.target.value,
              ...(singleDay ? { [toKey]: e.target.value } : {}),
            })
          }
          className={input}
        />
        {singleDay ? null : (
          <input
            type="date"
            aria-label={`${field.label} to`}
            value={to}
            min={from || undefined}
            onChange={(e) => onChange({ ...values, [toKey]: e.target.value })}
            className={input}
          />
        )}
      </div>
      {field.singleDay ? (
        <label className="flex items-center gap-2 text-sm">
          <input
            type="checkbox"
            checked={singleDay}
            onChange={(e) => {
              setSingleDay(e.target.checked);
              if (e.target.checked) onChange({ ...values, [toKey]: from });
            }}
            className="size-4 accent-primary"
          />
          Single day
        </label>
      ) : null}
    </div>
  );
}

/** A text box that narrows a list; picking an option selects it. */
function SearchSelect({
  label,
  options,
  value,
  placeholder,
  onChange,
}: {
  label: string;
  options: FilterOption[];
  value: string;
  placeholder?: string;
  onChange: (value: string) => void;
}) {
  const selected = options.find((o) => o.value === value);
  const [query, setQuery] = useState("");
  const shown = options
    .filter((o) => o.label.toLowerCase().includes(query.trim().toLowerCase()))
    .slice(0, 8);
  return (
    <div className="space-y-2">
      {selected ? (
        <div className="flex items-center gap-2 text-sm">
          <Chip active onClick={() => onChange("")}>
            {selected.label} ✕
          </Chip>
        </div>
      ) : null}
      <input
        type="search"
        aria-label={`Search ${label.toLowerCase()}`}
        placeholder={placeholder ?? "Search…"}
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        className="h-8 w-full rounded-lg border border-input bg-transparent px-2 text-sm"
      />
      <div className="flex max-h-40 flex-wrap gap-2 overflow-y-auto">
        {shown.map((option) => (
          <Chip
            key={option.value}
            active={option.value === value}
            onClick={() => onChange(option.value === value ? "" : option.value)}
          >
            {option.label}
          </Chip>
        ))}
        {shown.length === 0 ? (
          <p className="text-sm text-muted-foreground">Nothing matches.</p>
        ) : null}
      </div>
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
