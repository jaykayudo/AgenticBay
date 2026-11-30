"use client";

import { useGSAP } from "@gsap/react";
import gsap from "gsap";
import { ScrollTrigger } from "gsap/ScrollTrigger";
import { useRef } from "react";

import { cn } from "@/lib/utils";

import { useReducedMotion } from "./use-reduced-motion";

gsap.registerPlugin(useGSAP, ScrollTrigger);

/** A section heading that goes from 0.25 to full opacity as it reaches the middle of
 * the viewport, and back as it leaves (scrubbed; research 20). */
export function RevealHeading({
  eyebrow,
  title,
  description,
  align = "left",
  className,
}: {
  eyebrow?: string;
  title: string;
  description?: string;
  align?: "left" | "center";
  className?: string;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const reduced = useReducedMotion();
  useGSAP(
    () => {
      if (reduced || !ref.current) return;
      gsap.fromTo(
        ref.current,
        { opacity: 0.25 },
        {
          opacity: 1,
          ease: "none",
          scrollTrigger: { trigger: ref.current, start: "top 85%", end: "top 50%", scrub: true },
        }
      );
      gsap.to(ref.current, {
        opacity: 0.25,
        ease: "none",
        immediateRender: false,
        scrollTrigger: { trigger: ref.current, start: "bottom 30%", end: "bottom 5%", scrub: true },
      });
    },
    { scope: ref, dependencies: [reduced], revertOnUpdate: true }
  );
  return (
    <div
      ref={ref}
      className={cn("max-w-2xl", align === "center" && "mx-auto text-center", className)}
    >
      {eyebrow ? <p className="text-sm font-semibold text-primary">{eyebrow}</p> : null}
      <h2 className="mt-2 font-display text-4xl leading-tight font-bold tracking-tight sm:text-5xl">
        {title}
      </h2>
      {description ? <p className="mt-4 text-lg text-muted-foreground">{description}</p> : null}
    </div>
  );
}
