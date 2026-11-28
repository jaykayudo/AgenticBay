"use client";

import { Laptop } from "lucide-react";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { ConfirmDialog, ErrorState, Skeleton, timeAgo, toast } from "@/components/kit";
import { Button } from "@/components/ui/button";
import { errorMessage } from "@/lib/api/errors";
import { useDevices, useLogoutAll, useRevokeDevice } from "@/lib/api/queries";
import { signOut } from "@/lib/auth/session";
import { disablePush, enablePush, pushEnabled, pushSupported } from "@/lib/notifications/push";

import { Toggle } from "./notifications-tab";

/** A short device name from the stored User-Agent. */
export function deviceName(userAgent: string | null): string {
  if (!userAgent) return "Unknown device";
  const browser = /Edg\//.test(userAgent)
    ? "Edge"
    : /Chrome\//.test(userAgent)
      ? "Chrome"
      : /Firefox\//.test(userAgent)
        ? "Firefox"
        : /Safari\//.test(userAgent)
          ? "Safari"
          : null;
  const os = /iPhone|iPad/.test(userAgent)
    ? "iOS"
    : /Android/.test(userAgent)
      ? "Android"
      : /Mac OS X/.test(userAgent)
        ? "macOS"
        : /Windows/.test(userAgent)
          ? "Windows"
          : /Linux/.test(userAgent)
            ? "Linux"
            : null;
  return [browser, os].filter(Boolean).join(" on ") || userAgent.slice(0, 40);
}

export function SecurityTab() {
  return (
    <div className="max-w-3xl space-y-10">
      <Devices />
      <PushSection />
    </div>
  );
}

function Devices() {
  const devices = useDevices();
  const revoke = useRevokeDevice();
  const logoutAll = useLogoutAll();
  const router = useRouter();
  const [confirmAll, setConfirmAll] = useState(false);

  return (
    <section className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h2 className="font-display text-lg font-semibold">Active sessions</h2>
          <p className="text-sm text-muted-foreground">Devices signed in to your account.</p>
        </div>
        <Button variant="outline" onClick={() => setConfirmAll(true)}>
          Sign out everywhere
        </Button>
      </div>
      {devices.isPending ? (
        <Skeleton className="h-32" />
      ) : devices.isError ? (
        <ErrorState message={errorMessage(devices.error)} onRetry={() => devices.refetch()} />
      ) : (
        <ul className="divide-y rounded-xl border">
          {devices.data.sessions.map((device) => (
            <li key={device.id} className="flex flex-wrap items-center gap-3 px-4 py-3.5">
              <Laptop className="size-5 text-muted-foreground" />
              <div className="min-w-0 flex-1">
                <p className="font-medium">
                  {deviceName(device.device_info)}
                  {device.is_current ? (
                    <span className="ml-2 rounded-full bg-status-success/12 px-2 py-0.5 text-xs font-semibold text-status-success">
                      This device
                    </span>
                  ) : null}
                </p>
                <p className="text-xs text-muted-foreground">
                  {device.ip_address ?? "Unknown IP"} · active {timeAgo(device.last_used_at)}
                </p>
              </div>
              {device.is_current ? null : (
                <Button
                  variant="ghost"
                  size="sm"
                  disabled={revoke.isPending}
                  onClick={async () => {
                    try {
                      await revoke.mutateAsync(device.id);
                      toast.success("Signed out that device");
                    } catch (err) {
                      toast.error(errorMessage(err));
                    }
                  }}
                >
                  Sign out
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}
      <ConfirmDialog
        open={confirmAll}
        onOpenChange={setConfirmAll}
        title="Sign out everywhere?"
        description="Every device, including this one, is signed out."
        confirmLabel="Sign out everywhere"
        destructive
        onConfirm={async () => {
          await logoutAll.mutateAsync().catch(() => undefined);
          await signOut();
          router.replace("/login");
        }}
      />
    </section>
  );
}

function PushSection() {
  const [supported, setSupported] = useState(true);
  const [enabled, setEnabled] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const ok = pushSupported();

    setSupported(ok);
    if (ok) void pushEnabled().then(setEnabled);
  }, []);

  return (
    <section className="space-y-4">
      <div>
        <h2 className="font-display text-lg font-semibold">Browser notifications</h2>
        <p className="text-sm text-muted-foreground">
          Get push notifications in this browser when you&apos;re away, for example when a job is
          delivered.
        </p>
      </div>
      <div className="flex items-center justify-between gap-4 rounded-xl border px-4 py-3.5">
        <div>
          <p className="font-medium">Push in this browser</p>
          <p className="text-xs text-muted-foreground">
            {supported
              ? enabled
                ? "On"
                : "Off"
              : "This browser doesn't support push notifications."}
          </p>
        </div>
        <Toggle
          label="Push in this browser"
          checked={enabled}
          disabled={!supported || busy}
          onChange={async (next) => {
            setBusy(true);
            try {
              if (next) await enablePush();
              else await disablePush();
              setEnabled(next);
              toast.success(next ? "Push notifications on" : "Push notifications off");
            } catch (err) {
              toast.error(errorMessage(err));
            } finally {
              setBusy(false);
            }
          }}
        />
      </div>
    </section>
  );
}
