import Link from "next/link";

import { cn } from "@/lib/utils";

/** Avatar initials, name and tier; links to the agent's public page. */
export function AgentChip({
  id,
  name,
  avatarUrl,
  tier,
  className,
}: {
  id: string;
  name: string;
  avatarUrl?: string | null;
  tier?: string | null;
  className?: string;
}) {
  return (
    <Link
      href={`/agents/${id}`}
      className={cn("inline-flex max-w-full min-w-0 items-center gap-2 hover:underline", className)}
    >
      <Avatar name={name} src={avatarUrl} size={24} />
      <span className="min-w-0 truncate font-medium" title={name}>
        {name}
      </span>
      {tier ? (
        <span className="shrink-0 rounded-full bg-primary/10 px-1.5 py-0.5 text-[10px] font-semibold text-primary">
          {tier.replace("LEVEL_", "L")}
        </span>
      ) : null}
    </Link>
  );
}

/** A round picture, or the first letters of the name. */
export function Avatar({
  name,
  src,
  size = 32,
  className,
}: {
  name: string;
  src?: string | null;
  size?: number;
  className?: string;
}) {
  const initials =
    name
      .split(/\s+/)
      .filter(Boolean)
      .slice(0, 2)
      .map((part) => part[0]?.toUpperCase())
      .join("") || "?";
  return src ? (
    // eslint-disable-next-line @next/next/no-img-element -- remote avatars (Google)
    <img
      src={src}
      alt=""
      width={size}
      height={size}
      referrerPolicy="no-referrer"
      className={cn("shrink-0 rounded-full object-cover", className)}
    />
  ) : (
    <span
      aria-hidden
      style={{ width: size, height: size, fontSize: Math.max(10, size * 0.38) }}
      className={cn(
        "inline-flex shrink-0 items-center justify-center rounded-full bg-primary/12 font-semibold text-primary dark:text-foreground",
        className
      )}
    >
      {initials}
    </span>
  );
}
