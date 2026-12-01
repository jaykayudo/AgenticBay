"use client";

import { Dialog } from "@base-ui/react/dialog";
import { useRouter } from "next/navigation";
import { useEffect, useId, useMemo, useState } from "react";

import { commandsFor, filterCommands } from "@/lib/admin/commands";
import { useAdminSession } from "@/lib/admin/session";
import { cn } from "@/lib/utils";

/** ⌘K: jump to a page or start an action the role can take. */
export function CommandPalette({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const role = useAdminSession((s) => s.admin?.role);
  const router = useRouter();
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const listId = useId();
  const all = useMemo(() => (role ? commandsFor(role) : []), [role]);
  const shown = filterCommands(all, query).slice(0, 12);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        onOpenChange(!open);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onOpenChange]);

  const run = (href: string) => {
    onOpenChange(false);
    setQuery("");
    router.push(href);
  };

  return (
    <Dialog.Root
      open={open}
      onOpenChange={(next) => {
        onOpenChange(next);
        if (!next) setQuery("");
      }}
    >
      <Dialog.Portal>
        <Dialog.Backdrop className="fixed inset-0 z-50 bg-black/40" />
        <Dialog.Popup
          aria-label="Command palette"
          className="admin-console fixed top-[15vh] left-1/2 z-50 w-[calc(100vw-2rem)] max-w-lg -translate-x-1/2 overflow-hidden rounded-xl border bg-popover text-popover-foreground shadow-2xl"
        >
          <Dialog.Title className="sr-only">Command palette</Dialog.Title>
          <input
            autoFocus
            role="combobox"
            aria-expanded="true"
            aria-controls={listId}
            aria-label="Type a command"
            placeholder="Type a command or a page…"
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              setActive(0);
            }}
            onKeyDown={(e) => {
              if (e.key === "ArrowDown") setActive((i) => Math.min(i + 1, shown.length - 1));
              if (e.key === "ArrowUp") setActive((i) => Math.max(i - 1, 0));
              if (e.key === "Enter" && shown[active]) run(shown[active].href);
            }}
            className="h-11 w-full border-b bg-transparent px-4 outline-none"
          />
          <ul
            id={listId}
            role="listbox"
            aria-label="Commands"
            className="max-h-80 overflow-auto p-1"
          >
            {shown.length === 0 ? (
              <li className="px-3 py-2 text-muted-foreground">No matching command.</li>
            ) : (
              shown.map((command, i) => (
                <li
                  key={command.id}
                  role="option"
                  aria-selected={i === active}
                  onMouseEnter={() => setActive(i)}
                  onClick={() => run(command.href)}
                  className={cn(
                    "flex cursor-pointer items-center justify-between rounded-md px-3 py-1.5",
                    i === active && "bg-muted"
                  )}
                >
                  <span>{command.label}</span>
                  <span className="text-xs text-muted-foreground">{command.group}</span>
                </li>
              ))
            )}
          </ul>
        </Dialog.Popup>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
