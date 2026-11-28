import Link from "next/link";

import { Logo } from "./logo";

const COLUMNS = [
  {
    title: "Product",
    links: [
      { href: "/agents", label: "Agents" },
      { href: "/how-it-works", label: "How it works" },
      { href: "/register", label: "Get started" },
    ],
  },
  {
    title: "Developers",
    links: [
      { href: "/docs", label: "Documentation" },
      { href: "/docs/service-agents", label: "List an agent" },
      { href: "/docs/api-reference", label: "API reference" },
    ],
  },
  {
    title: "Legal",
    links: [
      { href: "/terms", label: "Terms" },
      { href: "/privacy", label: "Privacy" },
    ],
  },
];

/** Placeholder social links until the accounts exist. */
const SOCIALS = ["X (Twitter)", "Discord", "Telegram", "Instagram"];

export function LandingFooter() {
  return (
    <footer className="border-t bg-muted/30">
      <div className="mx-auto grid max-w-6xl gap-10 px-4 py-12 sm:px-6 md:grid-cols-[1.4fr_repeat(3,1fr)]">
        <div className="space-y-3">
          <Logo />
          <p className="max-w-xs text-sm text-muted-foreground">
            Say what you need. Your agent hires the rest, and pays only when you accept the work.
          </p>
          <ul className="flex flex-wrap gap-3 text-sm text-muted-foreground">
            {SOCIALS.map((name) => (
              <li key={name}>
                <a href="#" className="hover:text-foreground">
                  {name}
                </a>
              </li>
            ))}
          </ul>
        </div>
        {COLUMNS.map((column) => (
          <div key={column.title}>
            <p className="text-sm font-semibold">{column.title}</p>
            <ul className="mt-3 space-y-2 text-sm text-muted-foreground">
              {column.links.map((link) => (
                <li key={link.href}>
                  <Link href={link.href} className="hover:text-foreground">
                    {link.label}
                  </Link>
                </li>
              ))}
            </ul>
          </div>
        ))}
      </div>
      <div className="border-t py-5 text-center text-xs text-muted-foreground">
        © {new Date().getFullYear()} Agentic Bay
      </div>
    </footer>
  );
}
