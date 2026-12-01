import type { Metadata } from "next";

import { SessionDetailPage } from "@/components/admin/support/records-pages";

export const metadata: Metadata = { title: "Session" };

export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <SessionDetailPage sessionId={id} />;
}
