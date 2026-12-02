"use client";

import { Tabs } from "@base-ui/react/tabs";
import { usePathname, useRouter, useSearchParams } from "next/navigation";

import { PageHeader } from "@/components/kit";
import { ApiKeysTab } from "@/components/settings/api-keys-tab";
import { AppearanceTab } from "@/components/settings/appearance-tab";
import { NotificationsTab } from "@/components/settings/notifications-tab";
import { PaymentsTab } from "@/components/settings/payments-tab";
import { SecurityTab } from "@/components/settings/security-tab";

const TABS = [
  { value: "notifications", label: "Notifications", Panel: NotificationsTab },
  { value: "payments", label: "Payments", Panel: PaymentsTab },
  { value: "appearance", label: "Appearance", Panel: AppearanceTab },
  { value: "security", label: "Security", Panel: SecurityTab },
  { value: "api-keys", label: "API keys", Panel: ApiKeysTab },
] as const;

/** Settings tabs, the current one kept in `?tab=`. */
export function SettingsView() {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const requested = params.get("tab");
  const tab = TABS.some((t) => t.value === requested) ? requested! : "notifications";

  return (
    <div className="space-y-6">
      <PageHeader
        title="Settings"
        description="Notifications, spending limits, appearance, security and API keys."
      />
      <Tabs.Root
        value={tab}
        onValueChange={(value) =>
          router.replace(`${pathname}?tab=${String(value)}`, { scroll: false })
        }
      >
        <Tabs.List className="relative flex gap-1 overflow-x-auto border-b">
          {TABS.map((t) => (
            <Tabs.Tab
              key={t.value}
              value={t.value}
              className="px-3 pb-2.5 text-sm font-medium whitespace-nowrap text-muted-foreground outline-none hover:text-foreground focus-visible:text-foreground data-[selected]:text-foreground"
            >
              {t.label}
            </Tabs.Tab>
          ))}
          <Tabs.Indicator className="absolute bottom-0 left-[var(--active-tab-left)] h-0.5 w-[var(--active-tab-width)] bg-primary transition-all" />
        </Tabs.List>
        {TABS.map(({ value, Panel }) => (
          <Tabs.Panel key={value} value={value} className="pt-6 outline-none">
            {tab === value ? <Panel /> : null}
          </Tabs.Panel>
        ))}
      </Tabs.Root>
    </div>
  );
}
