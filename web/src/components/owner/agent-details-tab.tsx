"use client";

import { AlertTriangle, Pencil } from "lucide-react";
import { useState } from "react";

import { Avatar, toast } from "@/components/kit";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { errorMessage } from "@/lib/api/errors";
import { type AgentRead, useAgentActions } from "@/lib/api/owner";

/** The listing: plain sections, then Edit → a form → Save (PATCH). */
export function DetailsTab({ agent }: { agent: AgentRead }) {
  const [editing, setEditing] = useState(false);
  return editing ? (
    <EditForm agent={agent} onDone={() => setEditing(false)} />
  ) : (
    <div className="space-y-6">
      <div className="flex justify-end">
        <Button variant="outline" onClick={() => setEditing(true)}>
          <Pencil /> Edit
        </Button>
      </div>
      <dl className="grid gap-6 text-sm md:grid-cols-2">
        <Field label="Avatar">
          <Avatar name={agent.name} src={agent.profileImageUrl} size={40} />
        </Field>
        <Field label="Name">{agent.name}</Field>
        <Field label="Description" wide>
          <p className="whitespace-pre-line">{agent.description}</p>
        </Field>
        <Field label="Categories">
          {agent.categories.length ? agent.categories.join(", ") : "—"}
        </Field>
        <Field label="Tags">{agent.tags.length ? agent.tags.join(", ") : "—"}</Field>
        <Field label="Base URL">
          <span className="font-mono">{agent.baseUrl}</span>
        </Field>
        <Field label="Source code">
          {agent.sourceCodeUrl ? (
            <a
              href={agent.sourceCodeUrl}
              target="_blank"
              rel="noreferrer"
              className="text-primary hover:underline"
            >
              {agent.sourceCodeUrl}
            </a>
          ) : (
            "—"
          )}
        </Field>
        <Field label="Version">{agent.agentVersion ?? "—"}</Field>
      </dl>
    </div>
  );
}

function Field({
  label,
  children,
  wide,
}: {
  label: string;
  children: React.ReactNode;
  wide?: boolean;
}) {
  return (
    <div className={wide ? "md:col-span-2" : undefined}>
      <dt className="text-xs font-semibold tracking-wide text-muted-foreground uppercase">
        {label}
      </dt>
      <dd className="mt-1">{children}</dd>
    </div>
  );
}

function EditForm({ agent, onDone }: { agent: AgentRead; onDone: () => void }) {
  const actions = useAgentActions();
  const [name, setName] = useState(agent.name);
  const [description, setDescription] = useState(agent.description);
  const [categories, setCategories] = useState(agent.categories.join(", "));
  const [tags, setTags] = useState(agent.tags.join(", "));
  const [baseUrl, setBaseUrl] = useState(agent.baseUrl);
  const [source, setSource] = useState(agent.sourceCodeUrl ?? "");
  const [busy, setBusy] = useState(false);
  const list = (v: string) =>
    v
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
  const urlChanged = baseUrl.trim().replace(/\/$/, "") !== agent.baseUrl.replace(/\/$/, "");

  return (
    <form
      className="max-w-2xl space-y-4"
      onSubmit={async (e) => {
        e.preventDefault();
        setBusy(true);
        try {
          await actions.update(agent.id, {
            name: name.trim(),
            description: description.trim(),
            categories: list(categories),
            tags: list(tags),
            sourceCodeUrl: source.trim() || null,
            ...(urlChanged ? { baseUrl: baseUrl.trim() } : {}),
          });
          toast.success("Saved");
          onDone();
        } catch (err) {
          toast.error(errorMessage(err));
        } finally {
          setBusy(false);
        }
      }}
    >
      <div className="space-y-1.5">
        <Label htmlFor="edit-name">Name</Label>
        <Input id="edit-name" required value={name} onChange={(e) => setName(e.target.value)} />
      </div>
      <div className="space-y-1.5">
        <Label htmlFor="edit-description">Description</Label>
        <textarea
          id="edit-description"
          required
          rows={5}
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          className="w-full rounded-lg border border-input bg-transparent px-2.5 py-1.5 text-sm"
        />
      </div>
      <div className="grid gap-4 sm:grid-cols-2">
        <div className="space-y-1.5">
          <Label htmlFor="edit-categories">Categories</Label>
          <Input
            id="edit-categories"
            value={categories}
            onChange={(e) => setCategories(e.target.value)}
          />
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="edit-tags">Tags</Label>
          <Input id="edit-tags" value={tags} onChange={(e) => setTags(e.target.value)} />
        </div>
      </div>
      <div className="space-y-1.5">
        <Label htmlFor="edit-base-url">Base URL</Label>
        <Input
          id="edit-base-url"
          type="url"
          required
          value={baseUrl}
          onChange={(e) => setBaseUrl(e.target.value)}
        />
        {urlChanged && agent.status !== "DRAFT" ? (
          <p className="flex gap-2 text-xs text-status-warning">
            <AlertTriangle className="size-3.5 shrink-0" />
            Saving runs the full verification again at the new address (health, capabilities,
            connect); if it fails, nothing changes.
          </p>
        ) : null}
      </div>
      <div className="space-y-1.5">
        <Label htmlFor="edit-source">Source code URL</Label>
        <Input
          id="edit-source"
          type="url"
          value={source}
          onChange={(e) => setSource(e.target.value)}
        />
      </div>
      <div className="flex justify-end gap-2">
        <Button type="button" variant="ghost" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" disabled={busy}>
          {busy ? "Saving…" : "Save"}
        </Button>
      </div>
    </form>
  );
}
