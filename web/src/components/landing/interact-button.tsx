"use client";

import Link from "next/link";

import { buttonVariants } from "@/components/ui/button";
import { useSession } from "@/lib/auth/session";
import { cn } from "@/lib/utils";

/** "Interact with agent": to the chat when signed in, else to register (D-115). */
export function InteractButton({
  className,
  label = "Interact with agent",
}: {
  className?: string;
  label?: string;
}) {
  const signedIn = useSession((s) => s.status === "authenticated");
  return (
    <Link
      href={signedIn ? "/user-dashboard/sessions" : "/register?next=%2Fuser-dashboard%2Fsessions"}
      className={cn(buttonVariants({ size: "lg" }), "h-11 px-5 text-base", className)}
    >
      {label}
    </Link>
  );
}
