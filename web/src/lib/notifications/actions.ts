/**
 * Notification action buttons, derived on the frontend from the event name the
 * backend stores in `data.event` (D-121), falling back to the notification type.
 *
 * Each phase registers the actions whose pages it builds: this phase has the
 * profile and settings targets; Phases 14–16 add jobs, invoices, wallets and agents.
 */
export type NotificationAction = { label: string; href: string };

type Source = { type: string; data: Record<string, unknown> };
type Resolver = (data: Record<string, unknown>) => NotificationAction | null;

const str = (v: unknown) => (typeof v === "string" && v ? v : null);
const toSession =
  (label: string): Resolver =>
  (data) => {
    const session = str(data.session_id);
    return session ? { label, href: `/user-dashboard/sessions/${session}` } : null;
  };

const BY_EVENT: Record<string, Resolver> = {
  // Phase 14: the session chat holds the invoice, delivery and review cards
  invoice_generated: toSession("Pay invoice"),
  invoice_partially_paid: toSession("Pay the rest"),
  payment_needs_confirmation: toSession("Review payment"),
  job_delivered: toSession("Review delivery"),
  acceptance_window_ending: toSession("Accept or dispute"),
  job_auto_accepted: toSession("Leave a review"),
  refund_held: (data) =>
    toSession("Add a refund address")(data) ?? {
      label: "Add a refund address",
      href: "/user-dashboard/payments",
    },
  session_closed: toSession("Open session"),
  welcome: () => ({ label: "Complete your profile", href: "/profile" }),
  password_changed: () => ({ label: "Review sessions", href: "/settings?tab=security" }),
  api_key_created: () => ({ label: "View API keys", href: "/settings?tab=api-keys" }),
  api_key_revoked: () => ({ label: "View API keys", href: "/settings?tab=api-keys" }),
  api_key_rotated: () => ({ label: "View API keys", href: "/settings?tab=api-keys" }),
};

const BY_TYPE: Record<string, Resolver> = {
  ACCOUNT_SECURITY: () => ({ label: "Review sessions", href: "/settings?tab=security" }),
  WELCOME: BY_EVENT.welcome,
  API_KEY_CREATED: BY_EVENT.api_key_created,
  API_KEY_REVOKED: BY_EVENT.api_key_revoked,
  API_KEY_ROTATED: BY_EVENT.api_key_rotated,
};

/** Later phases add their targets here (e.g. `registerActions({ job_delivered: … })`). */
export function registerActions(resolvers: Record<string, Resolver>): void {
  Object.assign(BY_EVENT, resolvers);
}

export function actionFor({ type, data }: Source): NotificationAction | null {
  const event = typeof data?.event === "string" ? data.event : null;
  const resolver = (event && BY_EVENT[event]) || BY_TYPE[type];
  return resolver ? resolver(data ?? {}) : null;
}
