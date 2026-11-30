import { redirect } from "next/navigation";

import { DOCS_HOME } from "@/lib/docs/nav";

export default function DocsIndexPage() {
  redirect(DOCS_HOME);
}
