import type { Metadata } from "next";
import { Suspense } from "react";

import { ConfirmNewsletter } from "@/components/newsletter/newsletter-result";

export const metadata: Metadata = { title: "Confirm your subscription", robots: { index: false } };

export default function Page() {
  return (
    <Suspense>
      <ConfirmNewsletter />
    </Suspense>
  );
}
