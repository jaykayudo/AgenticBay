import type { Metadata } from "next";

import { CategoriesPage } from "@/components/admin/platform/categories";

export const metadata: Metadata = { title: "Categories" };

export default function Page() {
  return <CategoriesPage />;
}
