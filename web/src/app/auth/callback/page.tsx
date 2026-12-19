import { OAuthCallback } from "@/components/auth/oauth-callback";

/** Google returns here with ?code&state. */
export default function Page() {
  return <OAuthCallback provider="google" />;
}
