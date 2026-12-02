import type { Metadata } from "next";

import { TasksPage } from "@/components/admin/platform/platform";

export const metadata: Metadata = { title: "Tasks" };

export default function Page() {
  return <TasksPage />;
}
