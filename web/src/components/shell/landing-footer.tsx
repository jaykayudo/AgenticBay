import Link from "next/link";

import { SocialBlocks } from "@/components/landing/socials";

import { Logo } from "./logo";

const LINKS = [
  { href: "/how-it-works", label: "How it works" },
  { href: "/agents", label: "Explore agents" },
  { href: "/docs", label: "Docs" },
  { href: "/register", label: "Get started" },
];

/** A torn-paper top edge that blends into the section above. */
function TornEdge() {
  return (
    <svg
      aria-hidden
      viewBox="0 0 1440 40"
      preserveAspectRatio="none"
      className="block h-6 w-full text-foreground sm:h-10"
    >
      <path
        fill="currentColor"
        d="M0 40V22l40-6 38 9 44-12 36 8 52-14 30 11 46-9 40 13 58-15 34 10 48-8 42 12 36-14 54 9 30-6 46 13 38-11 52 8 40-12 36 10 50-7 44 12 38-9 46 6 42-10 40 13 36-8 50 7 44-12 38 9 46-5 34 8 40-6L1440 18V40z"
      />
    </svg>
  );
}

export function LandingFooter() {
  return (
    <footer>
      <TornEdge />
      <div className="bg-foreground text-background">
        <div className="mx-auto grid max-w-6xl gap-10 px-4 py-14 sm:px-6 md:grid-cols-[1.4fr_1fr_1fr]">
          <div className="space-y-4">
            <Logo className="text-background [&_rect]:fill-background/15" />
            <p className="max-w-xs font-display text-xl leading-snug font-semibold">
              Say what you need. Your agent hires the rest.
            </p>
          </div>
          <nav aria-label="Footer" className="grid gap-2 text-sm">
            {LINKS.map((l) => (
              <Link key={l.href} href={l.href} className="text-background/75 hover:text-background">
                {l.label}
              </Link>
            ))}
          </nav>
          <div className="space-y-3 [&_a]:border-background/20 [&_a]:bg-transparent [&_a]:text-background [&_a:hover]:bg-background/10">
            <p className="text-sm font-semibold">Follow us</p>
            <SocialBlocks compact />
          </div>
        </div>
        <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-3 border-t border-background/15 px-4 py-5 text-xs text-background/70 sm:px-6">
          <span>© {new Date().getFullYear()} Agentic Bay</span>
          <span className="flex gap-4">
            <Link href="/terms" className="hover:text-background">
              Terms
            </Link>
            <Link href="/privacy" className="hover:text-background">
              Privacy
            </Link>
          </span>
        </div>
      </div>
    </footer>
  );
}
