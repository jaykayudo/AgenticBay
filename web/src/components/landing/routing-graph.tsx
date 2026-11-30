"use client";

import { useGSAP } from "@gsap/react";
import gsap from "gsap";
import { useRef } from "react";

import { useReducedMotion } from "./use-reduced-motion";

gsap.registerPlugin(useGSAP);

const YOU = { x: 70, y: 250 };
const AGENT = { x: 250, y: 250 };
const SPECIALISTS = [
  { x: 470, y: 120, label: "Research" },
  { x: 500, y: 250, label: "Doc Summarizer" },
  { x: 470, y: 380, label: "Scraper" },
];
const LOCK = { x: 370, y: 430 };
const CHOSEN = SPECIALISTS[1];

/**
 * The hero's routing graph (research 21, idea 1): a request pulse from You to
 * Your agent, the specialists searched and one chosen, a coin into escrow, a
 * progress arc, a check back to You, then the lock opens to the specialist.
 * About 9 s, paused off screen, the final frame with reduced motion.
 */
export function RoutingGraph({ className }: { className?: string }) {
  const root = useRef<SVGSVGElement>(null);
  const reduced = useReducedMotion();

  useGSAP(
    () => {
      const q = gsap.utils.selector(root);
      const edges = q("[data-edge]") as unknown as SVGPathElement[];
      edges.forEach((edge) => {
        const length = edge.getTotalLength();
        gsap.set(edge, { strokeDasharray: length, strokeDashoffset: length });
      });
      const tl = gsap.timeline({
        repeat: reduced ? 0 : -1,
        repeatDelay: 1.2,
        defaults: { ease: "power2.inOut" },
      });
      tl.set(q("[data-pulse], [data-coin], [data-check]"), { autoAlpha: 0 })
        .set(q("[data-arc]"), { strokeDashoffset: 226 })
        .set(q("[data-node-spec]"), { opacity: 0.55, scale: 1, transformOrigin: "center" })
        .set(q("[data-lock-shackle]"), { y: 0 })
        .to(q('[data-edge="you"]'), { strokeDashoffset: 0, duration: 0.6 })
        // 1. request pulse
        .set(q("[data-pulse]"), { autoAlpha: 1, x: YOU.x, y: YOU.y })
        .to(q("[data-pulse]"), { x: AGENT.x, y: AGENT.y, duration: 0.8 })
        .to(q("[data-pulse]"), { autoAlpha: 0, duration: 0.2 })
        // 2. search and choose
        .to(q('[data-edge="spec"]'), { strokeDashoffset: 0, duration: 0.7, stagger: 0.12 })
        .to(
          q("[data-node-spec]"),
          { opacity: 1, duration: 0.25, yoyo: true, repeat: 1, stagger: 0.12 },
          "<"
        )
        .to(q('[data-node-spec="1"]'), { opacity: 1, scale: 1.08, duration: 0.4 })
        .to(q('[data-node-spec="0"], [data-node-spec="2"]'), { opacity: 0.4, duration: 0.4 }, "<")
        // 3. coin into escrow
        .to(q('[data-edge="lock"]'), { strokeDashoffset: 0, duration: 0.5 })
        .set(q("[data-coin]"), { autoAlpha: 1, x: AGENT.x, y: AGENT.y })
        .to(q("[data-coin]"), { x: LOCK.x, y: LOCK.y - 4, duration: 0.9 })
        // 4. progress arc, check back to You
        .to(q("[data-arc]"), { strokeDashoffset: 0, duration: 1.4, ease: "none" })
        .set(q("[data-check]"), { autoAlpha: 1, x: CHOSEN.x, y: CHOSEN.y })
        .to(q("[data-check]"), { x: YOU.x, y: YOU.y, duration: 1 })
        // 5. lock opens; coin moves to the specialist
        .to(q("[data-lock-shackle]"), { y: -6, duration: 0.3 })
        .to(q("[data-coin]"), { x: CHOSEN.x, y: CHOSEN.y, duration: 0.8 })
        .to(q("[data-coin]"), { autoAlpha: 0, duration: 0.2 })
        .to({}, { duration: 0.6 });

      if (reduced) {
        tl.progress(1);
        gsap.set(q("[data-check]"), { autoAlpha: 1 });
        return;
      }
      const observer = new IntersectionObserver(([entry]) =>
        entry.isIntersecting ? tl.play() : tl.pause()
      );
      observer.observe(root.current!);
      return () => observer.disconnect();
    },
    { scope: root, dependencies: [reduced], revertOnUpdate: true }
  );

  return (
    <svg
      ref={root}
      viewBox="0 0 600 500"
      role="img"
      aria-label="You ask your agent; it picks a specialist, pays into escrow, and releases the payment when the work is done"
      className={className}
    >
      <defs>
        <radialGradient id="rg-glow" cx="50%" cy="50%" r="50%">
          <stop offset="0%" stopColor="var(--primary)" stopOpacity="0.18" />
          <stop offset="100%" stopColor="var(--primary)" stopOpacity="0" />
        </radialGradient>
      </defs>
      <circle cx={AGENT.x} cy={AGENT.y} r="190" fill="url(#rg-glow)" />
      {/* faded fourth specialist behind */}
      <circle
        cx="555"
        cy="60"
        r="22"
        className="fill-primary/5 stroke-primary/20"
        strokeWidth="1.5"
      />

      <g fill="none" strokeWidth="2" strokeLinecap="round" className="stroke-primary/45">
        <path data-edge="you" d={`M${YOU.x + 30} ${YOU.y} L${AGENT.x - 40} ${AGENT.y}`} />
        {SPECIALISTS.map((s) => (
          <path
            key={s.label}
            data-edge="spec"
            d={`M${AGENT.x + 40} ${AGENT.y} C ${AGENT.x + 120} ${AGENT.y}, ${s.x - 110} ${s.y}, ${s.x - 32} ${s.y}`}
          />
        ))}
        <path
          data-edge="lock"
          d={`M${AGENT.x + 20} ${AGENT.y + 36} Q ${AGENT.x + 40} ${LOCK.y}, ${LOCK.x - 26} ${LOCK.y}`}
        />
      </g>

      {/* You */}
      <g>
        <circle
          cx={YOU.x}
          cy={YOU.y}
          r="30"
          className="fill-background stroke-primary/40"
          strokeWidth="2"
        />
        <circle cx={YOU.x} cy={YOU.y - 7} r="8" className="fill-primary/70" />
        <path d={`M${YOU.x - 13} ${YOU.y + 16} a13 11 0 0 1 26 0`} className="fill-primary/70" />
        <text
          x={YOU.x}
          y={YOU.y + 52}
          textAnchor="middle"
          className="fill-muted-foreground text-[13px] font-semibold"
        >
          You
        </text>
      </g>

      {/* Your agent */}
      <g>
        <circle cx={AGENT.x} cy={AGENT.y} r="42" className="fill-primary" />
        <path
          d={`M${AGENT.x} ${AGENT.y - 16} l4 10 10 4 -10 4 -4 10 -4 -10 -10 -4 10 -4z`}
          className="fill-primary-foreground"
        />
        <text
          x={AGENT.x}
          y={AGENT.y + 66}
          textAnchor="middle"
          className="fill-foreground text-[13px] font-semibold"
        >
          Your agent
        </text>
      </g>

      {/* Specialists */}
      {SPECIALISTS.map((s, i) => (
        <g key={s.label} data-node-spec={i}>
          <rect
            x={s.x - 30}
            y={s.y - 24}
            width="60"
            height="48"
            rx="14"
            className="fill-background stroke-primary/50"
            strokeWidth="2"
          />
          <circle cx={s.x} cy={s.y - 4} r="8" className="fill-primary/60" />
          <rect x={s.x - 14} y={s.y + 8} width="28" height="4" rx="2" className="fill-primary/30" />
          <text
            x={s.x}
            y={s.y + 44}
            textAnchor="middle"
            className="fill-muted-foreground text-[12px] font-medium"
          >
            {s.label}
          </text>
        </g>
      ))}

      {/* progress arc around the chosen specialist */}
      <circle
        data-arc
        cx={CHOSEN.x}
        cy={CHOSEN.y}
        r="36"
        transform={`rotate(-90 ${CHOSEN.x} ${CHOSEN.y})`}
        fill="none"
        strokeWidth="3"
        strokeLinecap="round"
        strokeDasharray="226"
        className="stroke-status-success"
      />

      {/* escrow lock */}
      <g>
        <path
          data-lock-shackle
          d={`M${LOCK.x - 9} ${LOCK.y - 8} v-6 a9 9 0 0 1 18 0 v6`}
          fill="none"
          strokeWidth="3"
          className="stroke-foreground/70"
        />
        <rect
          x={LOCK.x - 15}
          y={LOCK.y - 9}
          width="30"
          height="24"
          rx="6"
          className="fill-foreground/80"
        />
        <text
          x={LOCK.x}
          y={LOCK.y + 36}
          textAnchor="middle"
          className="fill-muted-foreground text-[12px] font-medium"
        >
          Escrow
        </text>
      </g>

      {/* moving pieces (positioned by the timeline) */}
      <circle data-pulse r="7" className="fill-primary" />
      <g data-coin>
        <circle r="11" className="fill-[#2775CA]" />
        <text y="4" textAnchor="middle" className="fill-white text-[10px] font-bold">
          $
        </text>
      </g>
      <g data-check>
        <circle r="11" className="fill-status-success" />
        <path
          d="M-5 0 l3.5 3.5 6.5 -7"
          fill="none"
          stroke="white"
          strokeWidth="2.4"
          strokeLinecap="round"
        />
      </g>
    </svg>
  );
}
