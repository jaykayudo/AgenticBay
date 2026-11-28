import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it } from "vitest";

import {
  type FilterField,
  FilterForm,
  type FilterValues,
  applyFilters,
  countActive,
  readFilters,
} from "@/components/kit/filters";

const FIELDS: FilterField[] = [
  {
    key: "status",
    label: "Status",
    type: "multi",
    options: [
      { value: "A", label: "Alpha" },
      { value: "B", label: "Beta" },
    ],
  },
  { key: "chain", label: "Chain", type: "select", options: [{ value: "ARC", label: "Arc" }] },
  { key: "funded", label: "Funded", type: "toggle" },
  { key: "created", label: "Created", type: "date-range" },
];

describe("filter URL state", () => {
  it("reads only known keys, including date ranges", () => {
    const params = new URLSearchParams("status=A,B&created_from=2026-01-01&other=x");
    expect(readFilters(params, FIELDS)).toEqual({ status: "A,B", created_from: "2026-01-01" });
  });

  it("writes filters, drops cleared ones, resets the page and keeps other params", () => {
    const params = new URLSearchParams("chain=ARC&page=3&tab=jobs");
    const query = applyFilters(params, FIELDS, { status: "B", funded: "true" });
    const next = new URLSearchParams(query);
    expect(next.get("status")).toBe("B");
    expect(next.get("funded")).toBe("true");
    expect(next.has("chain")).toBe(false);
    expect(next.has("page")).toBe(false);
    expect(next.get("tab")).toBe("jobs");
  });

  it("counts a date range as one active filter", () => {
    expect(
      countActive({ created_from: "2026-01-01", created_to: "2026-02-01", chain: "ARC" }, FIELDS)
    ).toBe(2);
  });
});

function Harness() {
  const [values, setValues] = useState<FilterValues>({});
  return (
    <>
      <FilterForm fields={FIELDS} values={values} onChange={setValues} />
      <output data-testid="values">{JSON.stringify(values)}</output>
    </>
  );
}

describe("FilterForm", () => {
  it("toggles multi-select chips and picks a single option", async () => {
    render(<Harness />);
    await userEvent.click(screen.getByRole("button", { name: "Alpha" }));
    await userEvent.click(screen.getByRole("button", { name: "Beta" }));
    await userEvent.click(screen.getByRole("button", { name: "Alpha" }));
    await userEvent.click(screen.getByRole("button", { name: "Arc" }));
    expect(JSON.parse(screen.getByTestId("values").textContent!)).toEqual({
      status: "B",
      chain: "ARC",
    });
    expect(screen.getByRole("button", { name: "Beta" })).toHaveAttribute("aria-pressed", "true");
  });
});
