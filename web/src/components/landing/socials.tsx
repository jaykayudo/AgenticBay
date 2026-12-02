/** Placeholder social links until the accounts exist (D-113). */
export const SOCIALS = [
  { name: "X (Twitter)", handle: "@agenticbay", href: "#", mark: "𝕏" },
  { name: "Discord", handle: "Community", href: "#", mark: "D" },
  { name: "Telegram", handle: "Announcements", href: "#", mark: "T" },
  { name: "Instagram", handle: "@agenticbay", href: "#", mark: "I" },
];

export function SocialBlocks({ compact = false }: { compact?: boolean }) {
  return (
    <ul className={compact ? "flex flex-wrap gap-2" : "grid gap-3 sm:grid-cols-2 lg:grid-cols-4"}>
      {SOCIALS.map((s) => (
        <li key={s.name}>
          <a
            href={s.href}
            aria-label={s.name}
            className={
              compact
                ? "inline-flex size-9 items-center justify-center rounded-lg border bg-background font-semibold hover:bg-muted"
                : "flex items-center gap-3 rounded-2xl border bg-background p-4 transition-colors hover:border-primary/40 hover:bg-primary/5"
            }
          >
            <span
              className={
                compact
                  ? ""
                  : "inline-flex size-10 items-center justify-center rounded-xl bg-foreground text-lg font-bold text-background"
              }
            >
              {s.mark}
            </span>
            {compact ? null : (
              <span>
                <span className="block font-semibold">{s.name}</span>
                <span className="block text-sm text-muted-foreground">{s.handle}</span>
              </span>
            )}
          </a>
        </li>
      ))}
    </ul>
  );
}
