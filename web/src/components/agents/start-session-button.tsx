"use client";

import Link from "next/link";

import { buttonVariants } from "@/components/ui/button";
import { useSession } from "@/lib/auth/session";
import { cn } from "@/lib/utils";

/** Open a session with this agent; signed out goes through register first, keeping `next`
 * (D-93: Phase 14's FE-28 connects the session to the agent). */
export function StartSessionButton({
  agentId,
  className,
  size = "default",
}: {
  agentId: string;
  className?: string;
  size?: "default" | "lg";
}) {
  const signedIn = useSession((s) => s.status === "authenticated");
  const target = `/user-dashboard/sessions?agent=${encodeURIComponent(agentId)}`;
  return (
    <Link
      href={signedIn ? target : `/register?next=${encodeURIComponent(target)}`}
      className={cn(buttonVariants({ size }), size === "lg" && "h-11 px-5 text-base", className)}
    >
      Start session
    </Link>
  );
}
