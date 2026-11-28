import type { Metadata } from "next";
import { notFound } from "next/navigation";

import { KitGallery } from "./kit-gallery";

export const metadata: Metadata = { title: "Component kit", robots: { index: false } };

/** Every kit component, for design review and the axe checks. Development only. */
export default function KitPage() {
  if (process.env.NODE_ENV === "production" && process.env.ENABLE_KIT !== "1") notFound();
  return <KitGallery />;
}
