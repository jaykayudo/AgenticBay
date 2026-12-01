import type { Metadata } from "next";

import { UsersList } from "@/components/admin/support/users";

export const metadata: Metadata = { title: "Users" };

export default function Page() {
  return <UsersList />;
}
