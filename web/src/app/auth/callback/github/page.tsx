import { OAuthCallback } from "@/components/auth/oauth-callback";

/** GitHub returns here with ?code&state. */
export default function Page() {
  return <OAuthCallback provider="github" />;
}
