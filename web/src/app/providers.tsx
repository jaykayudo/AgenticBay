"use client";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ReactQueryDevtools } from "@tanstack/react-query-devtools";
import { usePathname } from "next/navigation";
import { ThemeProvider } from "next-themes";
import { useEffect, useState } from "react";

import { ApiError } from "@/lib/api/errors";
import { ensureSession } from "@/lib/auth/session";

/** Dashboards follow the user's theme; every other page is light only (D-76). */
const THEMED = ["/user-dashboard", "/agent-dashboard", "/profile", "/settings", "/kit"];

function makeQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        retry: (count, error) =>
          !(error instanceof ApiError && error.status >= 400 && error.status < 500) && count < 2,
        refetchOnWindowFocus: false,
      },
    },
  });
}

export function Providers({ children }: { children: React.ReactNode }) {
  const [client] = useState(makeQueryClient);
  const pathname = usePathname();
  const themed = THEMED.some((prefix) => pathname.startsWith(prefix));

  useEffect(() => {
    void ensureSession();
  }, []);

  return (
    <ThemeProvider
      attribute="class"
      defaultTheme="system"
      enableSystem
      disableTransitionOnChange
      forcedTheme={themed ? undefined : "light"}
    >
      <QueryClientProvider client={client}>
        {children}
        {process.env.NODE_ENV === "development" ? (
          <ReactQueryDevtools initialIsOpen={false} buttonPosition="bottom-left" />
        ) : null}
      </QueryClientProvider>
    </ThemeProvider>
  );
}
