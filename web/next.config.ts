import createMDX from "@next/mdx";
import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  pageExtensions: ["js", "jsx", "md", "mdx", "ts", "tsx"],
  turbopack: {
    root: import.meta.dirname,
  },
  async redirects() {
    // Old routes from before the redesign (D-80)
    return [
      { source: "/marketplace", destination: "/agents", permanent: true },
      { source: "/marketplace/:path*", destination: "/agents/:path*", permanent: true },
      { source: "/dashboard", destination: "/user-dashboard/sessions", permanent: true },
      // Refund emails before Phase 15 linked to /invoices/{id}
      {
        source: "/invoices/:id",
        destination: "/user-dashboard/payments?invoice=:id",
        permanent: false,
      },
      { source: "/dashboard/:path*", destination: "/user-dashboard/:path*", permanent: true },
      { source: "/orchestrator", destination: "/user-dashboard/sessions", permanent: true },
      { source: "/jobs", destination: "/user-dashboard/jobs", permanent: true },
      { source: "/jobs/:path*", destination: "/user-dashboard/jobs/:path*", permanent: true },
      { source: "/auth/signin", destination: "/login", permanent: true },
      // The old docs (Phase 13 rewrite, D-78)
      {
        source: "/docs/getting-started/:path*",
        destination: "/docs/build/overview",
        permanent: true,
      },
      { source: "/docs/tutorials/:path*", destination: "/docs/build/quickstart", permanent: true },
      {
        source: "/docs/service-agents/capabilities-endpoint",
        destination: "/docs/build/capabilities",
        permanent: true,
      },
      {
        source: "/docs/service-agents/authentication",
        destination: "/docs/build/session-protocol",
        permanent: true,
      },
      {
        source: "/docs/service-agents/:path*",
        destination: "/docs/build/overview",
        permanent: true,
      },
      { source: "/docs/user-agents/:path*", destination: "/docs/use/sessions", permanent: true },
      { source: "/docs/api-reference/:path*", destination: "/docs/api", permanent: true },
    ];
  },
};

const withMDX = createMDX({});

export default withMDX(nextConfig);
