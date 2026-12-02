import type { Metadata } from "next";

import { SessionChat } from "@/components/session/session-chat";

export const metadata: Metadata = { title: "Session" };

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <SessionChat key={id} sessionId={id} />;
}
