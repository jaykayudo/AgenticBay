"use client";

import { ArrowDown, ArrowUp, Plus, Trash2 } from "lucide-react";
import { useEffect, useState } from "react";

import { toast } from "@/components/kit";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useAdminMutation, useAdminQuery } from "@/lib/admin/client";
import { useCategories } from "@/lib/api/queries";
import type { components } from "@/lib/api/schema";

import { AdminPage, Loaded, Muted, Panel, ReasonDialog } from "../kit";

type Setting = components["schemas"]["SettingRead"];
const KEY = "marketplace.categories";

/**
 * The categories agent owners choose from (the `marketplace.categories` setting): add,
 * rename, reorder and remove, saved with a reason like any setting (OPS, SUPERADMIN).
 * Removing a category stops offering it; agents that have it keep it.
 */
export function CategoriesPage() {
  const settings = useAdminQuery<Setting[]>("/admin/settings");
  const setting = settings.data?.find((s) => s.key === KEY);
  return (
    <AdminPage
      title="Categories"
      description="What agent owners can file their agents under, in the order they're shown. Removing one stops offering it; agents that have it keep it."
    >
      <Loaded query={settings}>
        {() =>
          setting ? (
            <CategoriesEditor setting={setting} />
          ) : (
            <Muted>The {KEY} setting isn&apos;t available on this server.</Muted>
          )
        }
      </Loaded>
    </AdminPage>
  );
}

function CategoriesEditor({ setting }: { setting: Setting }) {
  const saved = (setting.value as string[]) ?? [];
  const [names, setNames] = useState<string[]>(saved);
  const [draft, setDraft] = useState("");
  const [confirm, setConfirm] = useState(false);
  const counts = useCategories();
  const save = useAdminMutation<{ value: string[]; reason: string }>(
    "PUT",
    `/admin/settings/${KEY}`
  );
  useEffect(() => setNames(saved), [setting.value]); // eslint-disable-line react-hooks/exhaustive-deps

  const countOf = (name: string) => counts.data?.find((c) => c.category === name)?.agentCount ?? 0;
  const taken = (name: string, except = -1) =>
    names.some((n, i) => i !== except && n.trim().toLowerCase() === name.trim().toLowerCase());
  const changed = JSON.stringify(names.map((n) => n.trim())) !== JSON.stringify(saved);
  const invalid = names.some((n, i) => !n.trim() || n.trim().length > 40 || taken(n, i));
  const add = () => {
    const name = draft.trim();
    if (!name || name.length > 40 || taken(name)) return;
    setNames([...names, name]);
    setDraft("");
  };
  const move = (i: number, by: number) => {
    const next = [...names];
    [next[i], next[i + by]] = [next[i + by], next[i]];
    setNames(next);
  };

  return (
    <Panel
      title={`${names.length} ${names.length === 1 ? "category" : "categories"}`}
      actions={
        setting.canEdit ? (
          <>
            {changed ? (
              <Button size="sm" variant="outline" onClick={() => setNames(saved)}>
                Discard
              </Button>
            ) : null}
            <Button size="sm" disabled={!changed || invalid} onClick={() => setConfirm(true)}>
              Save
            </Button>
          </>
        ) : null
      }
    >
      <ul className="divide-y">
        {names.map((name, i) => (
          <li key={i} className="flex items-center gap-2 px-3 py-2">
            {setting.canEdit ? (
              <Input
                aria-label={`Category ${i + 1}`}
                value={name}
                maxLength={40}
                aria-invalid={!name.trim() || taken(name, i)}
                onChange={(e) => setNames(names.map((n, j) => (j === i ? e.target.value : n)))}
                className="h-8 max-w-xs"
              />
            ) : (
              <span className="font-medium">{name}</span>
            )}
            <span className="tabular text-xs text-muted-foreground">
              {countOf(name)} {countOf(name) === 1 ? "agent" : "agents"}
            </span>
            {setting.canEdit ? (
              <span className="ml-auto flex gap-1">
                <Button
                  size="icon-sm"
                  variant="ghost"
                  aria-label={`Move ${name} up`}
                  disabled={i === 0}
                  onClick={() => move(i, -1)}
                >
                  <ArrowUp />
                </Button>
                <Button
                  size="icon-sm"
                  variant="ghost"
                  aria-label={`Move ${name} down`}
                  disabled={i === names.length - 1}
                  onClick={() => move(i, 1)}
                >
                  <ArrowDown />
                </Button>
                <Button
                  size="icon-sm"
                  variant="ghost"
                  aria-label={`Remove ${name}`}
                  onClick={() => setNames(names.filter((_, j) => j !== i))}
                >
                  <Trash2 />
                </Button>
              </span>
            ) : null}
          </li>
        ))}
        {names.length === 0 ? (
          <li className="px-3 py-4">
            <Muted>No categories: owners can&apos;t file their agents under any.</Muted>
          </li>
        ) : null}
      </ul>
      {setting.canEdit ? (
        <form
          className="flex items-center gap-2 border-t px-3 py-2"
          onSubmit={(e) => {
            e.preventDefault();
            add();
          }}
        >
          <Input
            aria-label="New category"
            placeholder="New category, e.g. Legal"
            value={draft}
            maxLength={40}
            onChange={(e) => setDraft(e.target.value)}
            className="h-8 max-w-xs"
          />
          <Button
            type="submit"
            size="sm"
            variant="outline"
            disabled={!draft.trim() || taken(draft)}
          >
            <Plus /> Add
          </Button>
          {draft.trim() && taken(draft) ? (
            <span className="text-xs text-status-danger">Already listed</span>
          ) : null}
        </form>
      ) : null}
      <ReasonDialog
        open={confirm}
        onOpenChange={setConfirm}
        title="Save the categories"
        description="Owners see the new list at once (the marketplace's counts catch up within minutes)."
        confirmLabel="Save"
        onConfirm={async (reason) => {
          await save.mutateAsync({ value: names.map((n) => n.trim()), reason });
          toast.success("Categories saved");
        }}
      />
    </Panel>
  );
}
