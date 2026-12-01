"use client";

import { Search } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useId, useRef, useState } from "react";

import { useAdminQuery } from "@/lib/admin/client";
import { recordHref } from "@/lib/admin/links";
import type { SearchHit } from "@/lib/admin/types";
import { cn } from "@/lib/utils";

const KIND_LABEL: Record<SearchHit["kind"], string> = {
  user: "User",
  agent: "Agent",
  session: "Session",
  job: "Job",
  invoice: "Invoice",
  transfer: "Transfer",
  deposit: "Deposit",
  dispute: "Dispute",
  approval: "Approval",
};

function useDebounced(value: string, ms = 250): string {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setDebounced(value), ms);
    return () => clearTimeout(timer);
  }, [value, ms]);
  return debounced;
}

/** Global search (⌘/): an id, a tx hash, an email or a name goes to the record. */
export function AdminSearch() {
  const [text, setText] = useState("");
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const input = useRef<HTMLInputElement>(null);
  const router = useRouter();
  const listId = useId();
  const q = useDebounced(text.trim());
  const hits = useAdminQuery<SearchHit[]>(q.length >= 2 ? "/admin/search" : null, { q });
  const items = hits.data ?? [];

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key === "/") {
        event.preventDefault();
        input.current?.focus();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const go = (hit: SearchHit) => {
    setOpen(false);
    setText("");
    router.push(recordHref(hit.kind, hit.id));
  };

  return (
    <div className="relative w-full max-w-md">
      <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" />
      <input
        ref={input}
        type="search"
        role="combobox"
        aria-expanded={open && items.length > 0}
        aria-controls={listId}
        aria-label="Search records"
        placeholder="Search id, tx hash, email, agent…  ⌘/"
        value={text}
        onChange={(e) => {
          setText(e.target.value);
          setOpen(true);
          setActive(0);
        }}
        onFocus={() => setOpen(true)}
        onBlur={() => setTimeout(() => setOpen(false), 150)}
        onKeyDown={(e) => {
          if (e.key === "ArrowDown") setActive((i) => Math.min(i + 1, items.length - 1));
          if (e.key === "ArrowUp") setActive((i) => Math.max(i - 1, 0));
          if (e.key === "Enter" && items[active]) go(items[active]);
          if (e.key === "Escape") setOpen(false);
        }}
        className="h-8 w-full rounded-md border border-input bg-background pr-2 pl-8 text-sm outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50"
      />
      {open && q.length >= 2 ? (
        <ul
          id={listId}
          role="listbox"
          aria-label="Search results"
          className="absolute top-9 right-0 left-0 z-40 max-h-80 overflow-auto rounded-md border bg-popover p-1 shadow-lg"
        >
          {hits.isPending ? (
            <li className="px-2 py-1.5 text-muted-foreground">Searching…</li>
          ) : items.length === 0 ? (
            <li className="px-2 py-1.5 text-muted-foreground">No matching records.</li>
          ) : (
            items.map((hit, i) => (
              <li key={`${hit.kind}-${hit.id}`} role="option" aria-selected={i === active}>
                <Link
                  href={recordHref(hit.kind, hit.id)}
                  onMouseDown={(e) => e.preventDefault()}
                  onClick={() => go(hit)}
                  className={cn(
                    "flex items-center gap-2 rounded px-2 py-1.5 hover:bg-muted",
                    i === active && "bg-muted"
                  )}
                >
                  <span className="w-16 shrink-0 text-xs text-muted-foreground">
                    {KIND_LABEL[hit.kind]}
                  </span>
                  <span className="truncate">{hit.label}</span>
                  {hit.sublabel ? (
                    <span className="ml-auto truncate text-xs text-muted-foreground">
                      {hit.sublabel}
                    </span>
                  ) : null}
                </Link>
              </li>
            ))
          )}
        </ul>
      ) : null}
    </div>
  );
}
