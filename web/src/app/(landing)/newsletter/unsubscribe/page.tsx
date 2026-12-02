import type { Metadata } from "next";
import { Suspense } from "react";

import { UnsubscribeNewsletter } from "@/components/newsletter/newsletter-result";

export const metadata: Metadata = { title: "Unsubscribe", robots: { index: false } };

export default function Page() {
  return (
    <Suspense>
      <UnsubscribeNewsletter />
    </Suspense>
  );
}
