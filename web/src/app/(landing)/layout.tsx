import { LandingFooter } from "@/components/shell/landing-footer";
import { LandingNav } from "@/components/shell/landing-nav";

/** Public pages: light only (D-76), the sticky nav and the footer. Content comes in Phase 13. */
export default function LandingLayout({ children }: { children: React.ReactNode }) {
  return (
    <div className="relative flex min-h-screen flex-col bg-background">
      <LandingNav />
      <main className="flex-1">{children}</main>
      <LandingFooter />
    </div>
  );
}
