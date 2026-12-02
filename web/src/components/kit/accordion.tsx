"use client";

import { Accordion as BaseAccordion } from "@base-ui/react/accordion";
import { ChevronDown } from "lucide-react";

import { cn } from "@/lib/utils";

export type AccordionEntry = { id: string; title: React.ReactNode; content: React.ReactNode };

/** Collapsible sections (FAQ, details). */
export function Accordion({
  items,
  multiple = false,
  className,
}: {
  items: AccordionEntry[];
  multiple?: boolean;
  className?: string;
}) {
  return (
    <BaseAccordion.Root multiple={multiple} className={cn("divide-y rounded-xl border", className)}>
      {items.map((item) => (
        <BaseAccordion.Item key={item.id} value={item.id}>
          <BaseAccordion.Header>
            <BaseAccordion.Trigger className="group flex w-full items-center justify-between gap-4 px-4 py-3 text-left font-medium hover:bg-muted/50">
              {item.title}
              <ChevronDown className="size-4 shrink-0 transition-transform group-data-[panel-open]:rotate-180" />
            </BaseAccordion.Trigger>
          </BaseAccordion.Header>
          <BaseAccordion.Panel className="h-[var(--accordion-panel-height)] overflow-hidden text-sm text-muted-foreground transition-[height] data-[ending-style]:h-0 data-[starting-style]:h-0">
            <div className="px-4 pb-4">{item.content}</div>
          </BaseAccordion.Panel>
        </BaseAccordion.Item>
      ))}
    </BaseAccordion.Root>
  );
}
