"use client";

import { Switch } from "@base-ui/react/switch";

import { ErrorState, Skeleton, toast } from "@/components/kit";
import { errorMessage } from "@/lib/api/errors";
import { usePreferences, useUpdatePreferences } from "@/lib/api/queries";

const CATEGORIES = [
  { key: "PAYMENTS", label: "Payments", hint: "Invoices, escrow, payouts and refunds." },
  { key: "JOBS", label: "Jobs", hint: "Jobs starting, delivered, accepted or failing." },
  { key: "ACCOUNT", label: "Account", hint: "Sign-ins, API keys and agent reviews." },
  { key: "MARKETING", label: "Product news", hint: "New features, now and then." },
];
const CHANNELS = [
  { key: "in_app", label: "In app" },
  { key: "email", label: "Email" },
  { key: "push", label: "Push" },
];

export function Toggle({
  checked,
  onChange,
  label,
  disabled,
}: {
  checked: boolean;
  onChange: (checked: boolean) => void;
  label: string;
  disabled?: boolean;
}) {
  return (
    <Switch.Root
      checked={checked}
      disabled={disabled}
      aria-label={label}
      onCheckedChange={(next) => onChange(next)}
      className="relative inline-flex h-5 w-9 shrink-0 cursor-pointer rounded-full bg-muted-foreground/30 transition-colors outline-none focus-visible:ring-3 focus-visible:ring-ring/50 data-[checked]:bg-primary data-[disabled]:cursor-not-allowed data-[disabled]:opacity-50"
    >
      <Switch.Thumb className="mt-0.5 ml-0.5 block size-4 rounded-full bg-white shadow transition-transform data-[checked]:translate-x-4" />
    </Switch.Root>
  );
}

export function NotificationsTab() {
  const prefs = usePreferences();
  const update = useUpdatePreferences();
  if (prefs.isPending) return <Skeleton className="h-64" />;
  if (prefs.isError)
    return <ErrorState message={errorMessage(prefs.error)} onRetry={() => prefs.refetch()} />;
  const categories = prefs.data.categories;

  return (
    <div className="space-y-4">
      <div className="overflow-x-auto rounded-xl border">
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b text-left text-muted-foreground">
              <th className="px-4 py-3 font-medium">Category</th>
              {CHANNELS.map((c) => (
                <th key={c.key} className="w-24 px-4 py-3 text-center font-medium">
                  {c.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y">
            {CATEGORIES.map((category) => (
              <tr key={category.key}>
                <td className="px-4 py-3.5">
                  <p className="font-medium">{category.label}</p>
                  <p className="text-xs text-muted-foreground">{category.hint}</p>
                </td>
                {CHANNELS.map((channel) => (
                  <td key={channel.key} className="px-4 py-3.5 text-center">
                    <Toggle
                      label={`${category.label}: ${channel.label}`}
                      checked={Boolean(categories[category.key]?.[channel.key])}
                      disabled={update.isPending}
                      onChange={async (checked) => {
                        try {
                          await update.mutateAsync({
                            categories: { [category.key]: { [channel.key]: checked } },
                          });
                        } catch (err) {
                          toast.error(errorMessage(err));
                        }
                      }}
                    />
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="text-xs text-muted-foreground">
        Security notices (password changes, new API keys, email changes) and payment confirmations
        you must act on are always sent, whatever these switches say. Push needs this browser
        enabled under Security.
      </p>
    </div>
  );
}
