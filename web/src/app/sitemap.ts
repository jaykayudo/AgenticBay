import type { MetadataRoute } from "next";

import { SITE_URL } from "@/lib/config";
import { DOCS_ROUTES } from "@/lib/docs/routes";
import { fetchPublicAgentIds } from "@/lib/server-data";

/** Public pages, the docs and every active agent. */
export default async function sitemap(): Promise<MetadataRoute.Sitemap> {
  const now = new Date();
  const fixed: MetadataRoute.Sitemap = [
    { url: `${SITE_URL}/`, changeFrequency: "weekly", priority: 1, lastModified: now },
    {
      url: `${SITE_URL}/how-it-works`,
      changeFrequency: "monthly",
      priority: 0.8,
      lastModified: now,
    },
    { url: `${SITE_URL}/agents`, changeFrequency: "daily", priority: 0.9, lastModified: now },
    { url: `${SITE_URL}/terms`, changeFrequency: "yearly", priority: 0.2 },
    { url: `${SITE_URL}/privacy`, changeFrequency: "yearly", priority: 0.2 },
  ];
  const docs: MetadataRoute.Sitemap = DOCS_ROUTES.map((href) => ({
    url: `${SITE_URL}${href}`,
    changeFrequency: "weekly",
    priority: 0.6,
  }));
  const agents: MetadataRoute.Sitemap = (await fetchPublicAgentIds()).map(({ id }) => ({
    url: `${SITE_URL}/agents/${id}`,
    changeFrequency: "daily",
    priority: 0.7,
  }));
  return [...fixed, ...docs, ...agents];
}
