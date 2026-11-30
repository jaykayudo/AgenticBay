import { cn } from "@/lib/utils";

export type ApiField = { name: string; type: string; required: boolean; description: string };
export type ApiParam = ApiField & { in: string };
export type ApiOp = {
  id: string;
  method: string;
  path: string;
  summary: string;
  description: string;
  auth: boolean;
  params: ApiParam[];
  body: { type: string; fields: ApiField[] } | null;
  status: number | null;
  response: { type: string; fields: ApiField[] } | null;
};

const METHOD: Record<string, string> = {
  GET: "bg-status-info/12 text-status-info",
  POST: "bg-status-success/12 text-status-success",
  PUT: "bg-status-warning/14 text-status-warning",
  PATCH: "bg-status-warning/14 text-status-warning",
  DELETE: "bg-status-danger/12 text-status-danger",
};

function Fields({ title, fields }: { title: string; fields: ApiField[] }) {
  if (!fields.length) return null;
  return (
    <div className="mt-4">
      <p className="text-sm font-semibold">{title}</p>
      <table className="mt-2 w-full text-sm">
        <tbody>
          {fields.map((f) => (
            <tr key={f.name} className="border-t align-top">
              <td className="py-1.5 pr-3 font-mono text-xs whitespace-nowrap">
                {f.name}
                {f.required ? <span className="text-status-danger"> *</span> : null}
              </td>
              <td className="py-1.5 pr-3 font-mono text-xs text-muted-foreground">{f.type}</td>
              <td className="py-1.5 text-muted-foreground">{f.description}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** One endpoint of the generated reference (Track 3). */
export function ApiOperation({ op }: { op: ApiOp }) {
  const anchor = op.id.replace(/_/g, "-");
  const params = op.params.map((p) => ({ ...p, name: p.in === "path" ? `{${p.name}}` : p.name }));
  return (
    <section className="not-prose border-t py-8 first:border-t-0">
      <h2 id={anchor} className="scroll-mt-20 text-xl font-semibold">
        {op.summary}
      </h2>
      <p className="mt-2 flex flex-wrap items-center gap-2">
        <span
          className={cn(
            "rounded px-1.5 py-0.5 font-mono text-xs font-bold",
            METHOD[op.method] ?? "bg-muted"
          )}
        >
          {op.method}
        </span>
        <code className="font-mono text-sm break-all">{op.path}</code>
        <span className="rounded-full border px-2 py-0.5 text-xs text-muted-foreground">
          {op.auth ? "Bearer token" : "Public"}
        </span>
      </p>
      {op.description ? (
        <p className="mt-3 whitespace-pre-line text-muted-foreground">{op.description}</p>
      ) : null}
      <Fields title="Parameters" fields={params} />
      {op.body ? <Fields title={`Body · ${op.body.type}`} fields={op.body.fields} /> : null}
      {op.status ? (
        <p className="mt-4 text-sm">
          <span className="font-semibold">Response</span>{" "}
          <span className="font-mono text-xs text-muted-foreground">
            {op.status}
            {op.response ? ` · ${op.response.type}` : " · no body"}
          </span>
        </p>
      ) : null}
      {op.response ? <Fields title="" fields={op.response.fields} /> : null}
    </section>
  );
}
