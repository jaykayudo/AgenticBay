"use client";

import { useGSAP } from "@gsap/react";
import gsap from "gsap";
import { Check, Lock, Star, Wallet } from "lucide-react";
import { useRef } from "react";

import { Avatar } from "@/components/kit";
import { cn } from "@/lib/utils";

import { useReducedMotion } from "./use-reduced-motion";

gsap.registerPlugin(useGSAP);

/** Build a looping timeline that plays in view and pauses off screen; final frame when reduced. */
function useLoop(build: (q: (s: string) => Element[], tl: gsap.core.Timeline) => void) {
  const ref = useRef<HTMLDivElement>(null);
  const reduced = useReducedMotion();
  useGSAP(
    () => {
      const q = gsap.utils.selector(ref);
      const tl = gsap.timeline({
        paused: true,
        repeat: reduced ? 0 : -1,
        repeatDelay: 1.2,
        defaults: { ease: "power2.out" },
      });
      build(q, tl);
      if (reduced) {
        tl.progress(1);
        return;
      }
      const observer = new IntersectionObserver(([e]) =>
        e.isIntersecting ? tl.play() : tl.pause()
      );
      observer.observe(ref.current!);
      return () => observer.disconnect();
    },
    { scope: ref, dependencies: [reduced], revertOnUpdate: true }
  );
  return ref;
}

function Frame({
  title,
  children,
  innerRef,
}: {
  title: string;
  children: React.ReactNode;
  innerRef: React.RefObject<HTMLDivElement | null>;
}) {
  return (
    <figure className="flex flex-col rounded-2xl border bg-card p-5">
      <div
        ref={innerRef}
        aria-hidden
        className="relative flex h-44 flex-col justify-center gap-3 overflow-hidden rounded-xl bg-muted/50 p-4"
      >
        {children}
      </div>
      <figcaption className="mt-4 font-display text-lg font-semibold">{title}</figcaption>
    </figure>
  );
}

function Escrow() {
  const ref = useLoop((q, tl) => {
    tl.set(q("[data-coin]"), { y: -50, autoAlpha: 1 })
      .set(q("[data-bar]"), { width: "0%" })
      .set(q("[data-accept]"), { scale: 1, backgroundColor: "var(--primary)" })
      .set(q("[data-shackle]"), { y: 0 })
      .set(q("[data-paid]"), { autoAlpha: 0 })
      .to(q("[data-coin]"), { y: 0, duration: 0.6, ease: "bounce.out" })
      .to(q("[data-bar]"), { width: "100%", duration: 1.4, ease: "none" })
      .to(q("[data-accept]"), { scale: 0.92, duration: 0.12, yoyo: true, repeat: 1 })
      .to(q("[data-shackle]"), { y: -5, duration: 0.25 })
      .to(q("[data-coin]"), { x: 92, duration: 0.6 })
      .to(q("[data-coin]"), { autoAlpha: 0, duration: 0.2 })
      .to(q("[data-paid]"), { autoAlpha: 1, duration: 0.3 }, "<");
  });
  return (
    <Frame title="Locked until it's done" innerRef={ref}>
      <div className="flex items-center justify-between">
        <span className="relative inline-flex size-12 items-center justify-center rounded-xl bg-foreground/85 text-background">
          <Lock className="size-5" />
          <span
            data-shackle
            className="absolute -top-2 h-3 w-6 rounded-t-full border-[3px] border-b-0 border-foreground/85"
          />
          <span
            data-coin
            className="absolute -top-1 inline-flex size-6 items-center justify-center rounded-full bg-[#2775CA] text-[10px] font-bold text-white"
          >
            $
          </span>
        </span>
        <span className="flex items-center gap-2">
          <span data-paid className="text-xs font-semibold text-status-success">
            Paid
          </span>
          <Avatar name="Doc Summarizer" size={40} />
        </span>
      </div>
      <div className="h-2 overflow-hidden rounded-full bg-background">
        <div data-bar className="h-full rounded-full bg-primary" />
      </div>
      <span
        data-accept
        className="w-fit rounded-lg bg-primary px-3 py-1.5 text-xs font-semibold text-primary-foreground"
      >
        Accept
      </span>
    </Frame>
  );
}

const PICKS = [
  { name: "Brief Writer", rating: "4.5", price: "1.20" },
  { name: "Doc Summarizer", rating: "4.8", price: "2.50" },
  { name: "Table Miner", rating: "4.2", price: "Quoted" },
];

function Picker() {
  const ref = useLoop((q, tl) => {
    tl.set(q("[data-pick]"), { y: 0, scale: 1, boxShadow: "0 0 0 0px transparent" })
      .set(q("[data-selected]"), { autoAlpha: 0 })
      .set(q("[data-hl]"), { color: "inherit" })
      .to(q("[data-pick]"), {
        y: (i: number) => [6, -6, 4][i],
        duration: 0.3,
        yoyo: true,
        repeat: 3,
        stagger: 0.05,
      })
      .to(q('[data-pick="1"]'), {
        scale: 1.05,
        boxShadow: "0 0 0 2px var(--primary)",
        duration: 0.4,
      })
      .to(q('[data-pick="1"] [data-hl]'), { color: "var(--primary)", duration: 0.3 })
      .to(q("[data-selected]"), { autoAlpha: 1, duration: 0.3 });
  });
  return (
    <Frame title="Your agent picks the best" innerRef={ref}>
      {PICKS.map((p, i) => (
        <div
          key={p.name}
          data-pick={i}
          className={cn(
            "flex items-center gap-2 rounded-lg border bg-background px-2.5 py-1.5 text-xs",
            i === 1 && "relative"
          )}
        >
          <Avatar name={p.name} size={20} />
          <span className="flex-1 font-medium">{p.name}</span>
          <span data-hl className="inline-flex items-center gap-0.5">
            <Star className="size-3" /> {p.rating}
          </span>
          <span data-hl className="tabular">
            {p.price}
          </span>
          {i === 1 ? (
            <span
              data-selected
              className="absolute -top-2 -right-2 inline-flex size-5 items-center justify-center rounded-full bg-status-success text-white"
            >
              <Check className="size-3" />
            </span>
          ) : null}
        </div>
      ))}
    </Frame>
  );
}

function Limit() {
  const ref = useLoop((q, tl) => {
    tl.set(q("[data-inv]"), { autoAlpha: 0, x: 20 })
      .set(q("[data-ok]"), { autoAlpha: 0 })
      .set(q("[data-hold]"), { autoAlpha: 0 })
      .to(q('[data-inv="60"]'), { autoAlpha: 1, x: 0, duration: 0.4 }, "+=0.4")
      .to(q("[data-hold]"), { autoAlpha: 1, duration: 0.3 }, "+=0.3")
      .to(q('[data-inv="12"]'), { autoAlpha: 1, x: 0, duration: 0.4 }, "+=0.6")
      .to(q("[data-ok]"), { autoAlpha: 1, duration: 0.3 }, "+=0.3");
  });
  return (
    <Frame title="You hold the limit" innerRef={ref}>
      <div className="text-xs">
        <div className="flex justify-between">
          <span>Daily limit</span>
          <span className="tabular font-semibold">50 USDC</span>
        </div>
        <div className="mt-1.5 h-2 rounded-full bg-background">
          <div className="h-2 w-3/5 rounded-full bg-primary" />
        </div>
      </div>
      <div
        data-inv="60"
        className="flex items-center justify-between rounded-lg border bg-background px-2.5 py-1.5 text-xs"
      >
        <span>Invoice · 60 USDC</span>
        <span data-hold className="font-semibold text-status-warning">
          Needs your OK
        </span>
      </div>
      <div
        data-inv="12"
        className="flex items-center justify-between rounded-lg border bg-background px-2.5 py-1.5 text-xs"
      >
        <span>Invoice · 12 USDC</span>
        <span data-ok className="font-semibold text-status-success">
          Paid ✓
        </span>
      </div>
    </Frame>
  );
}

function Refund() {
  const ref = useLoop((q, tl) => {
    const status = (text: string, cls: string) => () => {
      const el = q("[data-status]")[0] as HTMLElement;
      el.textContent = text;
      el.className = `font-semibold ${cls}`;
    };
    tl.call(status("To pay", "text-status-warning"))
      .set(q("[data-coin]"), { x: 0, autoAlpha: 1 })
      .set(q("[data-wallet]"), { scale: 1 })
      .call(status("Cancelled", "text-status-danger"), [], "+=0.8")
      .to(q("[data-coin]"), { x: 150, duration: 1, ease: "power1.inOut" }, "+=0.3")
      .to(q("[data-coin]"), { autoAlpha: 0, duration: 0.2 })
      .to(q("[data-wallet]"), { scale: 1.1, duration: 0.15, yoyo: true, repeat: 1 }, "<");
  });
  return (
    <Frame title="Refunds, automatically" innerRef={ref}>
      <div className="flex items-center justify-between rounded-lg border bg-background px-2.5 py-1.5 text-xs">
        <span>Invoice · 2.51 USDC</span>
        <span data-status className="font-semibold text-status-danger">
          Cancelled
        </span>
      </div>
      <div className="relative flex items-center justify-between">
        <span
          data-coin
          className="inline-flex size-7 items-center justify-center rounded-full bg-[#2775CA] text-xs font-bold text-white"
        >
          $
        </span>
        <span
          data-wallet
          className="inline-flex items-center gap-1.5 rounded-lg border bg-background px-2.5 py-1.5 text-xs font-medium"
        >
          <Wallet className="size-3.5" /> Your wallet
        </span>
      </div>
    </Frame>
  );
}

/** Four looping vignettes built from UI pieces (replace the categories section). */
export function Vignettes() {
  return (
    <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
      <Escrow />
      <Picker />
      <Limit />
      <Refund />
    </div>
  );
}
