import type { Metadata } from "next";
import { Suspense } from "react";

import { RegisterForm } from "./register-form";

export const metadata: Metadata = { title: "Create your account" };

export default function Page() {
  return (
    <Suspense>
      <RegisterForm />
    </Suspense>
  );
}
