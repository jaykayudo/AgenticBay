"use client";

import { useState } from "react";

import { cn } from "@/lib/utils";

import { CHAT_STEPS, ChatAnimation, type ChatStepId } from "./chat-animation";

/** The full chat animation, pinned and scrubbed by scroll, with a caption per step. */
export function FlowWalkthrough() {
  const [current, setCurrent] = useState<ChatStepId>("compose");
  const index = CHAT_STEPS.findIndex((s) => s.id === current);

  return (
    <section data-pin-scope className="relative bg-background">
      <div className="mx-auto grid min-h-screen max-w-6xl items-center gap-8 px-4 py-10 sm:px-6 lg:grid-cols-[1fr_1.2fr]">
        <ol className="order-2 space-y-2 lg:order-1" aria-label="Steps">
          {CHAT_STEPS.map((step, i) => (
            <li
              key={step.id}
              aria-current={step.id === current ? "step" : undefined}
              className={cn(
                "rounded-2xl border border-transparent px-4 py-3 transition-all duration-300",
                step.id === current ? "border-border bg-card shadow-sm" : "text-muted-foreground",
                i !== index && "hidden sm:block"
              )}
            >
              <p className="flex items-center gap-3 font-display text-lg font-semibold">
                <span
                  className={cn(
                    "tabular inline-flex size-7 shrink-0 items-center justify-center rounded-full text-sm",
                    i <= index
                      ? "bg-primary text-primary-foreground"
                      : "bg-muted text-muted-foreground"
                  )}
                >
                  {i + 1}
                </span>
                {step.title}
              </p>
              <p
                className={cn(
                  "mt-1 pl-10 text-sm text-muted-foreground",
                  step.id !== current && "hidden"
                )}
              >
                {step.body}
              </p>
            </li>
          ))}
        </ol>
        <ChatAnimation mode="scroll" onStep={setCurrent} className="order-1 lg:order-2" />
      </div>
    </section>
  );
}
