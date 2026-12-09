import {
  type IconType,
  SiDiscord,
  SiInstagram,
  SiTelegram,
  SiX,
} from "@icons-pack/react-simple-icons";

/** Social links (the hrefs are placeholders until the accounts exist, D-113). */
export const SOCIALS: { name: string; handle: string; href: string; Icon: IconType }[] = [
  { name: "X (Twitter)", handle: "@agenticbay", href: "#", Icon: SiX },
  { name: "Discord", handle: "Community", href: "#", Icon: SiDiscord },
  { name: "Telegram", handle: "Announcements", href: "#", Icon: SiTelegram },
  { name: "Instagram", handle: "@agenticbay", href: "#", Icon: SiInstagram },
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
                  : "inline-flex size-10 items-center justify-center rounded-xl bg-foreground text-background"
              }
            >
              <s.Icon size={compact ? 16 : 20} aria-hidden />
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
