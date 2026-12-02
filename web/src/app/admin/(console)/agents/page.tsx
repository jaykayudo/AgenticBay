import type { Metadata } from "next";

import { AgentsList } from "@/components/admin/review/agents";

export const metadata: Metadata = { title: "Agents" };

export default function Page() {
  return <AgentsList />;
}
