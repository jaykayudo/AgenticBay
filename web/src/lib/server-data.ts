import { cache } from "react";

import { SERVER_API_URL } from "@/lib/config";

export type PublicAgent = {
  id: string;
  name: string;
  description: string;
  tier: string;
  avgRating: string;
  totalJobs: number;
};

/** One public agent for metadata, OG images and the sitemap (null when it can't be read). */
export const fetchPublicAgent = cache(async (id: string): Promise<PublicAgent | null> => {
  try {
    const res = await fetch(`${SERVER_API_URL}/api/marketplace/agents/${encodeURIComponent(id)}`, {
      next: { revalidate: 300 },
    });
    return res.ok ? ((await res.json()) as PublicAgent) : null;
  } catch {
    return null;
  }
});

/** Active agents' ids for the sitemap (first 500, best effort). */
export async function fetchPublicAgentIds(): Promise<{ id: string }[]> {
  const ids: { id: string }[] = [];
  try {
    for (let page = 1; page <= 5; page += 1) {
      const res = await fetch(
        `${SERVER_API_URL}/api/marketplace/agents?page=${page}&page_size=100`,
        {
          next: { revalidate: 3600 },
        }
      );
      if (!res.ok) break;
      const body = (await res.json()) as { items: { id: string }[]; meta: { hasNext: boolean } };
      ids.push(...body.items.map((a) => ({ id: a.id })));
      if (!body.meta.hasNext) break;
    }
  } catch {
    // The backend is unreachable at build time: the sitemap lists the static pages only.
  }
  return ids;
}
