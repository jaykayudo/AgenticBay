"use client";

import { Menu, X } from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { buttonVariants } from "@/components/ui/button";
import { useSession } from "@/lib/auth/session";
import { cn } from "@/lib/utils";

import { Logo } from "./logo";

const LINKS = [
  { href: "/agents", label: "Agents" },
  { href: "/how-it-works", label: "How it works" },
  { href: "/docs", label: "Docs" },
];

/** Transparent over the hero, solid once the page scrolls 24 px. */
export function LandingNav() {
  const sentinel = useRef<HTMLDivElement>(null);
  const [solid, setSolid] = useState(false);
  const [open, setOpen] = useState(false);
  const status = useSession((s) => s.status);

  useEffect(() => {
    const node = sentinel.current;
    if (!node) return;
    const observer = new IntersectionObserver(([entry]) => setSolid(!entry.isIntersecting));
    observer.observe(node);
    return () => observer.disconnect();
  }, []);

  return (
    <>
      <div ref={sentinel} aria-hidden className="absolute top-0 h-6 w-px" />
      <header
        data-solid={solid || open || undefined}
        className="sticky top-0 z-40 border-b border-transparent transition-colors data-[solid]:border-border data-[solid]:bg-background/85 data-[solid]:backdrop-blur-md"
      >
        <div className="mx-auto flex h-16 max-w-6xl items-center gap-6 px-4 sm:px-6">
          <Logo />
          <nav className="hidden items-center gap-6 text-sm md:flex">
            {LINKS.map((link) => (
              <Link
                key={link.href}
                href={link.href}
                className="text-muted-foreground hover:text-foreground"
              >
                {link.label}
              </Link>
            ))}
          </nav>
          <div className="ml-auto hidden items-center gap-2 md:flex">
            {status === "authenticated" ? (
              <Link href="/user-dashboard/sessions" className={buttonVariants({ size: "lg" })}>
                Open dashboard
              </Link>
            ) : (
              <>
                <Link href="/login" className={buttonVariants({ variant: "ghost", size: "lg" })}>
                  Log in
                </Link>
                <Link href="/register" className={buttonVariants({ size: "lg" })}>
                  Get started
                </Link>
              </>
            )}
          </div>
          <button
            type="button"
            aria-label={open ? "Close menu" : "Open menu"}
            aria-expanded={open}
            onClick={() => setOpen((v) => !v)}
            className="ml-auto inline-flex size-9 items-center justify-center rounded-md md:hidden"
          >
            {open ? <X className="size-5" /> : <Menu className="size-5" />}
          </button>
        </div>
        {open ? (
          <nav className="space-y-1 border-t px-4 py-3 md:hidden">
            {LINKS.map((link) => (
              <Link
                key={link.href}
                href={link.href}
                onClick={() => setOpen(false)}
                className="block py-2"
              >
                {link.label}
              </Link>
            ))}
            <div className="flex gap-2 pt-2">
              {status === "authenticated" ? (
                <Link
                  href="/user-dashboard/sessions"
                  className={cn(buttonVariants({ size: "lg" }), "flex-1")}
                >
                  Open dashboard
                </Link>
              ) : (
                <>
                  <Link
                    href="/login"
                    className={cn(buttonVariants({ variant: "outline", size: "lg" }), "flex-1")}
                  >
                    Log in
                  </Link>
                  <Link href="/register" className={cn(buttonVariants({ size: "lg" }), "flex-1")}>
                    Get started
                  </Link>
                </>
              )}
            </div>
          </nav>
        ) : null}
      </header>
    </>
  );
}
