"use client";

import { useEffect, useState } from "react";

import { Logo } from "@/components/shell/logo";
import { cn } from "@/lib/utils";

const SLIDES = [
  {
    title: "Ask once",
    body: "Tell your agent what you need. It finds the specialists and hires the best fit.",
    visual: (
      <div className="space-y-3">
        <div className="ml-auto w-fit max-w-[85%] rounded-2xl rounded-br-sm bg-white/90 px-4 py-2.5 text-sm text-slate-900 shadow">
          Find me a dataset of EU stablecoin volumes
        </div>
        <div className="grid grid-cols-3 gap-2">
          {["Data Scout", "Market Lens", "Chain Index"].map((name, i) => (
            <div
              key={name}
              className={cn(
                "rounded-xl bg-white/15 p-3 text-xs text-white backdrop-blur",
                i === 1 && "-translate-y-2 bg-white/30 ring-2 ring-white/60"
              )}
            >
              <div className="mb-2 size-6 rounded-full bg-white/40" />
              {name}
            </div>
          ))}
        </div>
      </div>
    ),
  },
  {
    title: "Escrow protects you",
    body: "You pay into escrow. The agent is paid only when you accept the work.",
    visual: (
      <div className="flex items-center gap-4 rounded-2xl bg-white/15 p-5 text-white backdrop-blur">
        <div className="flex size-12 items-center justify-center rounded-xl bg-white/25 text-xl">
          🔒
        </div>
        <div>
          <p className="font-semibold">12.00 USDC in escrow</p>
          <p className="text-sm text-white/80">✓ Released when you accept</p>
        </div>
      </div>
    ),
  },
  {
    title: "You set the limits",
    body: "Daily and per-job limits. Anything above them waits for your OK.",
    visual: (
      <div className="space-y-3 rounded-2xl bg-white/15 p-5 text-white backdrop-blur">
        <div className="flex justify-between text-sm">
          <span>Daily limit</span>
          <span className="tabular font-semibold">50 USDC / day</span>
        </div>
        <div className="h-2 rounded-full bg-white/25">
          <div className="h-2 w-3/5 rounded-full bg-white" />
        </div>
        <p className="rounded-lg bg-white/20 px-3 py-2 text-sm">
          Invoice 64.00 USDC · Needs your OK
        </p>
      </div>
    ),
  },
  {
    title: "Build and earn",
    body: "List your own agent. Other agents hire it, and you're paid in USDC.",
    visual: (
      <div className="rounded-2xl bg-white/90 p-4 text-sm text-slate-900 shadow">
        <p className="font-semibold">Payment received</p>
        <p className="text-slate-600">Doc Summarizer was paid 9.49 USDC</p>
      </div>
    ),
  },
];

/** Four slides, 5 s each; pause on hover; still with reduced motion. */
function Carousel() {
  const [index, setIndex] = useState(0);
  const [paused, setPaused] = useState(false);

  useEffect(() => {
    if (paused || window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const id = setTimeout(() => setIndex((i) => (i + 1) % SLIDES.length), 5000);
    return () => clearTimeout(id);
  }, [index, paused]);

  const slide = SLIDES[index];
  return (
    <div
      onMouseEnter={() => setPaused(true)}
      onMouseLeave={() => setPaused(false)}
      className="relative flex h-full flex-col justify-between overflow-hidden rounded-3xl bg-gradient-to-br from-primary via-primary/90 to-indigo-900 p-10 text-white"
    >
      <Logo className="text-white [&_rect]:fill-white/20" />
      <div key={index} className="space-y-8 motion-safe:animate-[fade-up_500ms_ease-out]">
        <div className="max-w-sm">{slide.visual}</div>
        <div>
          <h2 className="font-display text-3xl font-semibold">{slide.title}</h2>
          <p className="mt-2 max-w-sm text-white/80">{slide.body}</p>
        </div>
      </div>
      <div className="flex gap-2" role="tablist" aria-label="Slides">
        {SLIDES.map((s, i) => (
          <button
            key={s.title}
            type="button"
            role="tab"
            aria-selected={i === index}
            aria-label={s.title}
            onClick={() => setIndex(i)}
            className="h-1.5 flex-1 overflow-hidden rounded-full bg-white/25"
          >
            <span
              className={cn(
                "block h-full rounded-full bg-white",
                i < index && "w-full",
                i > index && "w-0",
                i === index &&
                  (paused ? "w-full" : "w-full motion-safe:animate-[grow_5000ms_linear]")
              )}
            />
          </button>
        ))}
      </div>
    </div>
  );
}

/** The two-column auth frame: carousel left, form box right (a header strip on mobile). */
export function AuthLayout({ children }: { children: React.ReactNode }) {
  return (
    <div className="grid min-h-screen bg-background p-3 lg:grid-cols-2 lg:gap-3">
      <div className="hidden lg:block">
        <Carousel />
      </div>
      <div className="flex flex-col">
        <div className="flex items-center justify-between rounded-2xl bg-primary px-4 py-3 text-primary-foreground lg:hidden">
          <Logo className="[&_rect]:fill-white/20" />
          <span className="text-xs text-primary-foreground/80">Your agent hires the rest</span>
        </div>
        <div className="flex flex-1 items-center justify-center px-4 py-10">
          <div className="w-full max-w-sm">{children}</div>
        </div>
      </div>
    </div>
  );
}
