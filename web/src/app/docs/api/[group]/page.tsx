import type { Metadata } from "next";
import { notFound } from "next/navigation";

import { type ApiOp, ApiOperation } from "@/components/docs/ApiOperation";
import { DocsContent } from "@/components/docs/DocsContent";
import reference from "@/lib/docs/api-reference.json";

type Props = { params: Promise<{ group: string }> };

export function generateStaticParams() {
  return reference.map((g) => ({ group: g.slug }));
}

export const dynamicParams = false;

export async function generateMetadata({ params }: Props): Promise<Metadata> {
  const { group } = await params;
  const found = reference.find((g) => g.slug === group);
  return { title: found ? `${found.title} API` : "API reference", description: found?.intro };
}

export default async function ApiGroupPage({ params }: Props) {
  const { group } = await params;
  const found = reference.find((g) => g.slug === group);
  if (!found) notFound();
  return (
    <DocsContent href={`/docs/api/${found.slug}`}>
      <h1>{found.title}</h1>
      <p>{found.intro}</p>
      <p className="text-sm text-muted-foreground">
        Generated from the backend&apos;s OpenAPI schema; it changes when the API does.
      </p>
      {(found.operations as ApiOp[]).map((op) => (
        <ApiOperation key={`${op.method} ${op.path}`} op={op} />
      ))}
    </DocsContent>
  );
}
