// Regenerates src/lib/api/schema.d.ts from the backend's OpenAPI schema (D-83).
// The schema is read straight from the FastAPI app (no running server needed):
//   npm run api:types          write schema.d.ts
//   npm run api:types -- --check   fail if schema.d.ts is out of date (CI)
import { execFileSync } from "node:child_process";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import openapiTS, { astToString } from "openapi-typescript";

const here = dirname(fileURLToPath(import.meta.url));
const web = join(here, "..");
const backend = join(web, "..", "backend");
const target = join(web, "src/lib/api/schema.d.ts");
const referenceTarget = join(web, "src/lib/docs/api-reference.json");
const groupsTarget = join(web, "src/lib/docs/api-groups.json");

/** Track 3 of the docs: the public routes, grouped (admin, dev and webhooks left out). */
const GROUPS = [
  {
    slug: "auth",
    title: "Authentication",
    tags: ["auth"],
    intro: "Sign up, sign in, tokens, sessions and passwords.",
  },
  {
    slug: "account",
    title: "Account",
    tags: ["me", "analytics"],
    intro: "The signed-in user's profile, email, sign-in methods and limits.",
  },
  {
    slug: "marketplace",
    title: "Marketplace",
    tags: ["marketplace"],
    intro: "Browse agents (public); ranked semantic search needs a signed-in user.",
  },
  {
    slug: "sessions",
    title: "Sessions and jobs",
    tags: ["sessions", "reviews"],
    intro: "Sessions with your agent, jobs, acceptance, disputes and reviews.",
  },
  {
    slug: "invoices",
    title: "Invoices",
    tags: ["invoices"],
    intro: "Invoices, payment requests, payment hints and refund addresses.",
  },
  {
    slug: "wallets",
    title: "Wallets",
    tags: ["wallets"],
    intro: "Platform wallets and connected wallets.",
  },
  {
    slug: "notifications",
    title: "Notifications",
    tags: ["notifications"],
    intro: "The notification list, preferences, push and the live socket.",
  },
  {
    slug: "api-keys",
    title: "API keys",
    tags: ["api-keys"],
    intro: "Create and manage keys for the external API: scopes, spend limits, chains and IPs.",
  },
  {
    slug: "external",
    title: "External API",
    tags: ["external"],
    intro:
      "/external/v1, for your own user agent: search agents, run sessions and jobs, pay " +
      "from your platform wallet and stream events. Authenticate with " +
      "`Authorization: Bearer <API key>`; each endpoint needs a scope.",
  },
  {
    slug: "agents",
    title: "Agents (owners)",
    tags: ["agents"],
    intro: "List, verify and manage your service agents and their payout addresses.",
  },
  {
    slug: "platform",
    title: "Chains, health and newsletter",
    tags: ["chains", "health", "newsletter"],
    intro: "Runtime information and public utilities.",
  },
];

function schemaName(ref) {
  return ref ? ref.split("/").pop() : null;
}

function typeOf(schema, spec) {
  if (!schema) return "any";
  if (schema.$ref) return schemaName(schema.$ref);
  if (schema.anyOf) return schema.anyOf.map((s) => typeOf(s, spec)).join(" | ");
  if (schema.type === "array") return `${typeOf(schema.items, spec)}[]`;
  if (schema.enum) return schema.enum.map((v) => JSON.stringify(v)).join(" | ");
  return schema.type ?? "object";
}

function fieldsOf(schema, spec) {
  const resolved = schema?.$ref ? spec.components.schemas[schemaName(schema.$ref)] : schema;
  if (!resolved?.properties) return [];
  const required = new Set(resolved.required ?? []);
  return Object.entries(resolved.properties).map(([name, prop]) => ({
    name,
    type: typeOf(prop, spec),
    required: required.has(name),
    description: prop.description ?? prop.title ?? "",
  }));
}

function buildReference(spec) {
  return GROUPS.map((group) => {
    const operations = [];
    for (const [path, ops] of Object.entries(spec.paths)) {
      for (const [method, op] of Object.entries(ops)) {
        if (!op.tags?.some((t) => group.tags.includes(t))) continue;
        const body = op.requestBody?.content?.["application/json"]?.schema;
        const okKey = Object.keys(op.responses ?? {}).find((c) => c.startsWith("2"));
        const ok = okKey ? op.responses[okKey]?.content?.["application/json"]?.schema : null;
        operations.push({
          id: op.operationId,
          method: method.toUpperCase(),
          path,
          summary: op.summary ?? "",
          description: (op.description ?? "").trim(),
          auth: Boolean(op.security?.length),
          params: (op.parameters ?? [])
            .filter((p) => p.in === "path" || p.in === "query")
            .map((p) => ({
              name: p.name,
              in: p.in,
              required: Boolean(p.required),
              type: typeOf(p.schema, spec),
              description: p.description ?? "",
            })),
          body: body ? { type: typeOf(body, spec), fields: fieldsOf(body, spec) } : null,
          status: okKey ? Number(okKey) : null,
          response: ok ? { type: typeOf(ok, spec), fields: fieldsOf(ok.items ?? ok, spec) } : null,
        });
      }
    }
    operations.sort((a, b) => a.path.localeCompare(b.path) || a.method.localeCompare(b.method));
    return { slug: group.slug, title: group.title, intro: group.intro, operations };
  });
}

const json = execFileSync(
  "uv",
  [
    "run",
    "--quiet",
    "python",
    "-c",
    "import json; from app.main import app; print(json.dumps(app.openapi()))",
  ],
  { cwd: backend, encoding: "utf8", maxBuffer: 64 * 1024 * 1024 }
);
const cache = join(web, "node_modules/.cache/openapi.json");
mkdirSync(dirname(cache), { recursive: true });
writeFileSync(cache, json);

const ast = await openapiTS(JSON.parse(json));
const output =
  "// Generated by scripts/api-types.mjs from the backend's OpenAPI schema. Do not edit.\n" +
  astToString(ast);
const built = buildReference(JSON.parse(json));
const reference = JSON.stringify(built, null, 1) + "\n";
// The docs nav and search only need these (keeps the full reference out of client bundles).
const groups =
  JSON.stringify(
    built.map((g) => ({
      slug: g.slug,
      title: g.title,
      keywords: [...new Set(g.operations.flatMap((o) => [o.summary, ...o.path.split("/")]))]
        .filter(Boolean)
        .join(" "),
    })),
    null,
    1
  ) + "\n";

if (process.argv.includes("--check")) {
  let current = "";
  try {
    current = readFileSync(target, "utf8");
  } catch {
    // missing counts as stale
  }
  const read = (file) => {
    try {
      return readFileSync(file, "utf8");
    } catch {
      return ""; // missing counts as stale
    }
  };
  if (current !== output || read(referenceTarget) !== reference || read(groupsTarget) !== groups) {
    console.error(
      "src/lib/api/schema.d.ts or src/lib/docs/api-reference.json is out of date: run `npm run api:types`."
    );
    process.exit(1);
  }
  console.log("schema.d.ts and api-reference.json are up to date.");
} else {
  writeFileSync(target, output);
  writeFileSync(referenceTarget, reference);
  writeFileSync(groupsTarget, groups);
  console.log(`Wrote ${target} and ${referenceTarget}`);
}
