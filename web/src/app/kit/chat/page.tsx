import type { Metadata } from "next";
import { notFound } from "next/navigation";

import { ChatGallery } from "./chat-gallery";

export const metadata: Metadata = { title: "Chat cards", robots: { index: false } };

/** Every chat card and invoice state from fixtures (D-87). Development only. */
export default function ChatKitPage() {
  if (process.env.NODE_ENV === "production" && process.env.ENABLE_KIT !== "1") notFound();
  return <ChatGallery />;
}
