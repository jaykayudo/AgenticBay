"use client";

import { useState } from "react";

import { Row, Section } from "@/components/account/section";
import { PasswordInput, StrengthMeter } from "@/components/auth/parts";
import {
  Avatar,
  CodeInput,
  ConfirmDialog,
  ErrorState,
  Modal,
  PageHeader,
  Skeleton,
  toast,
} from "@/components/kit";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError, errorMessage } from "@/lib/api/errors";
import {
  useAuthProviders,
  useChangePassword,
  useMe,
  useSendEmailChangeCode,
  useSetPassword,
  useSignInProviders,
  useStartEmailChange,
  useStartSetPassword,
  useUnlinkProvider,
  useUpdateMe,
  useVerifyEmailChange,
} from "@/lib/api/queries";
import type { Me, ProfileUpdate } from "@/lib/api/types";
import { SOCIAL_LABELS, type SocialProvider, startSocial } from "@/lib/auth/flows";

export function ProfileView() {
  const me = useMe();
  if (me.isPending) {
    return (
      <div className="space-y-6">
        <Skeleton className="h-9 w-48" />
        <Skeleton className="h-64" />
      </div>
    );
  }
  if (me.isError)
    return <ErrorState message={errorMessage(me.error)} onRetry={() => me.refetch()} />;
  const user = me.data;
  const name = user.displayName || user.firstName || user.email;

  return (
    <div>
      <PageHeader title="Profile" description="Your personal details and how you sign in." />
      <div className="mt-8 flex items-center gap-4">
        <Avatar name={name} src={user.avatarUrl} size={64} />
        <div>
          <p className="font-display text-xl font-semibold">{name}</p>
          <p className="text-sm text-muted-foreground">
            {user.avatarUrl ? "Picture from your connected account" : "Initials from your name"}
          </p>
        </div>
      </div>
      <div className="mt-4">
        <Section
          title="Personal information"
          description="Your name appears in emails and on your profile."
        >
          <EditableRow me={user} field="firstName" label="First name" required />
          <EditableRow me={user} field="lastName" label="Last name" />
          <EditableRow me={user} field="displayName" label="Display name" />
          <EditableRow
            me={user}
            field="username"
            label="Username"
            hint="Private: only you and support see it. Lower-case letters, digits and _."
          />
        </Section>
        <Section title="Email" description="Where codes, receipts and notices go.">
          <EmailRow me={user} />
        </Section>
        <Section title="Password">
          <PasswordRow me={user} />
        </Section>
        <ConnectedAccounts me={user} />
      </div>
    </div>
  );
}

function EditableRow({
  me,
  field,
  label,
  hint,
  required,
}: {
  me: Me;
  field: keyof ProfileUpdate & keyof Me;
  label: string;
  hint?: string;
  required?: boolean;
}) {
  const update = useUpdateMe();
  const current = (me[field] as string | null) ?? "";
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState(current);
  const [error, setError] = useState<string | null>(null);

  if (!editing) {
    return (
      <Row
        label={label}
        value={current || <span className="font-normal text-muted-foreground">Not set</span>}
        hint={hint}
        action={
          <Button
            variant="ghost"
            size="sm"
            onClick={() => {
              setValue(current);
              setError(null);
              setEditing(true);
            }}
          >
            Edit
          </Button>
        }
      />
    );
  }
  return (
    <form
      className="space-y-2 px-4 py-3.5"
      onSubmit={async (e) => {
        e.preventDefault();
        if (required && !value.trim()) return setError(`Enter your ${label.toLowerCase()}.`);
        try {
          await update.mutateAsync({ [field]: value.trim() || null });
          toast.success(`${label} saved`);
          setEditing(false);
        } catch (err) {
          setError(errorMessage(err));
        }
      }}
    >
      <Label htmlFor={`edit-${field}`}>{label}</Label>
      <div className="flex flex-wrap gap-2">
        <Input
          id={`edit-${field}`}
          autoFocus
          value={value}
          aria-invalid={!!error || undefined}
          onChange={(e) => setValue(e.target.value)}
          className="h-9 max-w-sm flex-1"
        />
        <Button type="submit" disabled={update.isPending}>
          Save
        </Button>
        <Button type="button" variant="ghost" onClick={() => setEditing(false)}>
          Cancel
        </Button>
      </div>
      {hint ? <p className="text-xs text-muted-foreground">{hint}</p> : null}
      {error ? <p className="text-sm text-status-danger">{error}</p> : null}
    </form>
  );
}

function EmailRow({ me }: { me: Me }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Row
        label="Email"
        value={me.email}
        hint={me.emailVerified ? "Verified" : "Not verified"}
        action={
          <Button variant="outline" size="sm" onClick={() => setOpen(true)}>
            Change email
          </Button>
        }
      />
      {open ? <ChangeEmailModal me={me} onClose={() => setOpen(false)} /> : null}
    </>
  );
}

/** Step 1: confirm it's you (password, or a code to the current address); step 2: the new address's code. */
function ChangeEmailModal({ me, onClose }: { me: Me; onClose: () => void }) {
  const sendCode = useSendEmailChangeCode();
  const start = useStartEmailChange();
  const verify = useVerifyEmailChange();
  const [newEmail, setNewEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirmCode, setConfirmCode] = useState("");
  const [code, setCode] = useState("");
  const [step, setStep] = useState<"start" | "verify">("start");
  const [codeSent, setCodeSent] = useState(false);
  const [error, setError] = useState<string | null>(null);

  return (
    <Modal
      open
      onOpenChange={(next) => !next && onClose()}
      title={step === "start" ? "Change email" : "Confirm your new email"}
      description={
        step === "start"
          ? "We'll send a code to the new address to confirm it."
          : `Enter the code we sent to ${newEmail}.`
      }
    >
      {step === "start" ? (
        <form
          className="space-y-4"
          onSubmit={async (e) => {
            e.preventDefault();
            setError(null);
            try {
              await start.mutateAsync(
                me.hasPassword ? { newEmail, password } : { newEmail, code: confirmCode }
              );
              setStep("verify");
            } catch (err) {
              setError(errorMessage(err));
            }
          }}
        >
          <div className="space-y-1.5">
            <Label htmlFor="new-email">New email</Label>
            <Input
              id="new-email"
              type="email"
              required
              value={newEmail}
              onChange={(e) => setNewEmail(e.target.value)}
            />
          </div>
          {me.hasPassword ? (
            <div className="space-y-1.5">
              <Label htmlFor="cur-password">Current password</Label>
              <PasswordInput
                id="cur-password"
                autoComplete="current-password"
                value={password}
                onChange={setPassword}
              />
            </div>
          ) : (
            <div className="space-y-2">
              <p className="text-sm">Confirm it&apos;s you with a code sent to {me.email}.</p>
              {codeSent ? (
                <CodeInput value={confirmCode} onChange={setConfirmCode} />
              ) : (
                <Button
                  type="button"
                  variant="outline"
                  disabled={sendCode.isPending}
                  onClick={async () => {
                    try {
                      await sendCode.mutateAsync();
                      setCodeSent(true);
                    } catch (err) {
                      setError(errorMessage(err));
                    }
                  }}
                >
                  Send code to {me.email}
                </Button>
              )}
            </div>
          )}
          {error ? <p className="text-sm text-status-danger">{error}</p> : null}
          <div className="flex justify-end gap-2">
            <Button type="button" variant="ghost" onClick={onClose}>
              Cancel
            </Button>
            <Button
              type="submit"
              disabled={
                start.isPending ||
                !newEmail ||
                (me.hasPassword ? !password : confirmCode.length !== 6)
              }
            >
              Continue
            </Button>
          </div>
        </form>
      ) : (
        <form
          className="space-y-4"
          onSubmit={async (e) => {
            e.preventDefault();
            setError(null);
            try {
              await verify.mutateAsync({ newEmail, code });
              toast.success("Email changed", {
                description: `We told ${me.email} about the change.`,
              });
              onClose();
            } catch (err) {
              setError(errorMessage(err));
            }
          }}
        >
          <CodeInput value={code} onChange={setCode} autoFocus />
          {error ? <p className="text-sm text-status-danger">{error}</p> : null}
          <div className="flex justify-end gap-2">
            <Button type="button" variant="ghost" onClick={() => setStep("start")}>
              Back
            </Button>
            <Button type="submit" disabled={verify.isPending || code.length !== 6}>
              Confirm
            </Button>
          </div>
        </form>
      )}
    </Modal>
  );
}

function PasswordRow({ me }: { me: Me }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Row
        label="Password"
        value={
          me.hasPassword ? (
            "••••••••••"
          ) : (
            <span className="font-normal text-muted-foreground">Not set</span>
          )
        }
        hint={
          me.hasPassword
            ? undefined
            : "You sign in with an email code or a connected account. Add a password to sign in with it too."
        }
        action={
          <Button variant="outline" size="sm" onClick={() => setOpen(true)}>
            {me.hasPassword ? "Change password" : "Set a password"}
          </Button>
        }
      />
      {open ? (
        me.hasPassword ? (
          <ChangePasswordModal onClose={() => setOpen(false)} />
        ) : (
          <SetPasswordModal email={me.email} onClose={() => setOpen(false)} />
        )
      ) : null}
    </>
  );
}

function ChangePasswordModal({ onClose }: { onClose: () => void }) {
  const change = useChangePassword();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [error, setError] = useState<string | null>(null);
  return (
    <Modal
      open
      onOpenChange={(o) => !o && onClose()}
      title="Change password"
      description="Your other devices are signed out."
    >
      <form
        className="space-y-4"
        onSubmit={async (e) => {
          e.preventDefault();
          setError(null);
          try {
            await change.mutateAsync({ current_password: current, new_password: next });
            toast.success("Password changed");
            onClose();
          } catch (err) {
            setError(errorMessage(err));
          }
        }}
      >
        <div className="space-y-1.5">
          <Label htmlFor="pw-current">Current password</Label>
          <PasswordInput
            id="pw-current"
            autoComplete="current-password"
            value={current}
            onChange={setCurrent}
          />
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="pw-new">New password</Label>
          <PasswordInput id="pw-new" autoComplete="new-password" value={next} onChange={setNext} />
          <StrengthMeter password={next} />
        </div>
        {error ? <p className="text-sm text-status-danger">{error}</p> : null}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" disabled={change.isPending || !current || !next}>
            Change password
          </Button>
        </div>
      </form>
    </Modal>
  );
}

/** No password yet: a code to the account's email, then the new password (D-95). */
function SetPasswordModal({ email, onClose }: { email: string; onClose: () => void }) {
  const startSet = useStartSetPassword();
  const setPassword = useSetPassword();
  const [sent, setSent] = useState(false);
  const [code, setCode] = useState("");
  const [password, setPw] = useState("");
  const [error, setError] = useState<string | null>(null);
  return (
    <Modal
      open
      onOpenChange={(o) => !o && onClose()}
      title="Set a password"
      description={
        sent
          ? `Enter the code we sent to ${email} and choose a password.`
          : `We'll email a code to ${email} first.`
      }
    >
      {!sent ? (
        <div className="space-y-4">
          {error ? <p className="text-sm text-status-danger">{error}</p> : null}
          <div className="flex justify-end gap-2">
            <Button variant="ghost" onClick={onClose}>
              Cancel
            </Button>
            <Button
              disabled={startSet.isPending}
              onClick={async () => {
                setError(null);
                try {
                  await startSet.mutateAsync();
                  setSent(true);
                } catch (err) {
                  setError(errorMessage(err));
                }
              }}
            >
              Send code
            </Button>
          </div>
        </div>
      ) : (
        <form
          className="space-y-4"
          onSubmit={async (e) => {
            e.preventDefault();
            setError(null);
            try {
              await setPassword.mutateAsync({ code, new_password: password });
              toast.success("Password set", { description: "You can now sign in with it." });
              onClose();
            } catch (err) {
              setError(
                err instanceof ApiError && err.code === "PASSWORD_ALREADY_SET"
                  ? "You already have a password."
                  : errorMessage(err)
              );
            }
          }}
        >
          <CodeInput value={code} onChange={setCode} autoFocus />
          <div className="space-y-1.5">
            <Label htmlFor="pw-set">New password</Label>
            <PasswordInput
              id="pw-set"
              autoComplete="new-password"
              value={password}
              onChange={setPw}
            />
            <StrengthMeter password={password} />
          </div>
          {error ? <p className="text-sm text-status-danger">{error}</p> : null}
          <div className="flex justify-end gap-2">
            <Button type="button" variant="ghost" onClick={onClose}>
              Cancel
            </Button>
            <Button
              type="submit"
              disabled={setPassword.isPending || code.length !== 6 || !password}
            >
              Set password
            </Button>
          </div>
        </form>
      )}
    </Modal>
  );
}

/** Providers that can be connected here, plus any already connected (to disconnect them). */
function ConnectedAccounts({ me }: { me: Me }) {
  const available = useSignInProviders();
  const linked = useAuthProviders().data?.providers.map((p) => p.provider) ?? [];
  const shown = (["google", "github"] as const).filter(
    (p) => available.includes(p) || linked.includes(p)
  );
  if (shown.length === 0) return null;
  return (
    <Section title="Connected accounts" description="Sign in with these as well as your email.">
      {shown.map((provider) => (
        <ProviderRow key={provider} me={me} provider={provider} />
      ))}
    </Section>
  );
}

function ProviderRow({ me, provider }: { me: Me; provider: SocialProvider }) {
  const providers = useAuthProviders();
  const unlink = useUnlinkProvider(provider);
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const label = SOCIAL_LABELS[provider];
  const linked = providers.data?.providers.find((p) => p.provider === provider);
  const otherLinked = providers.data?.providers.some((p) => p.provider !== provider) ?? false;

  if (providers.isPending) return <Skeleton className="m-4 h-10" />;
  return (
    <>
      <Row
        label={label}
        value={
          linked ? (
            (linked.email ?? "Connected")
          ) : (
            <span className="font-normal text-muted-foreground">Not connected</span>
          )
        }
        hint={
          linked
            ? `Connected ${new Date(linked.linkedAt).toLocaleDateString()}`
            : "Sign in with one click."
        }
        action={
          linked ? (
            <Button variant="outline" size="sm" onClick={() => setConfirm(true)}>
              Disconnect
            </Button>
          ) : (
            <Button
              variant="outline"
              size="sm"
              disabled={busy}
              onClick={async () => {
                setBusy(true);
                try {
                  await startSocial(provider, "link", "/profile");
                } catch (err) {
                  toast.error(errorMessage(err));
                  setBusy(false);
                }
              }}
            >
              Connect
            </Button>
          )
        }
      />
      <ConfirmDialog
        open={confirm}
        onOpenChange={setConfirm}
        title={`Disconnect ${label}?`}
        description={
          me.hasPassword || me.emailVerified
            ? "You can still sign in with your email."
            : otherLinked
              ? `You can still sign in with ${SOCIAL_LABELS[provider === "google" ? "github" : "google"]}.`
              : `${label} is your only way to sign in. Set a password first.`
        }
        confirmLabel="Disconnect"
        destructive
        onConfirm={async () => {
          try {
            await unlink.mutateAsync();
            toast.success(`${label} disconnected`);
          } catch (err) {
            toast.error(errorMessage(err));
          }
        }}
      />
    </>
  );
}
