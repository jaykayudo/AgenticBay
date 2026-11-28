/** Query keys, one place (mutations invalidate by these prefixes). */
export const keys = {
  me: ["me"] as const,
  authProviders: ["me", "auth-providers"] as const,
  limits: ["me", "limits"] as const,
  devices: ["auth", "sessions"] as const,
  apiKeys: ["api-keys"] as const,
  apiKeyLimits: ["api-keys", "limits"] as const,
  notifications: (unreadOnly: boolean) => ["notifications", { unreadOnly }] as const,
  notificationsAll: ["notifications"] as const,
  preferences: ["notifications", "preferences"] as const,
  chains: ["chains"] as const,
  meta: ["meta"] as const,
};
