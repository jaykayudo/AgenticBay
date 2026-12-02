import { docsNav } from "./nav";

/** Every docs page, for the sitemap. */
export const DOCS_ROUTES: string[] = docsNav.flatMap((group) =>
  group.items.map((item) => item.href)
);
