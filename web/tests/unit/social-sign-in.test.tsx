import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { SocialSignIn } from "@/components/auth/parts";
import { keys } from "@/lib/api/keys";
import type { Meta } from "@/lib/api/types";

function show(signInProviders: Meta["signInProviders"]) {
  const client = new QueryClient();
  client.setQueryData<Meta>(keys.meta, { networkMode: "LOCAL", version: "1", signInProviders });
  return render(
    <QueryClientProvider client={client}>
      <SocialSignIn />
    </QueryClientProvider>
  );
}

describe("social sign-in buttons", () => {
  it("shows both when both are configured", () => {
    show(["google", "github"]);
    expect(screen.getByRole("button", { name: "Continue with Google" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Continue with GitHub" })).toBeInTheDocument();
  });

  it("hides Google when only GitHub is configured", () => {
    show(["github"]);
    expect(screen.queryByRole("button", { name: "Continue with Google" })).toBeNull();
    expect(screen.getByRole("button", { name: "Continue with GitHub" })).toBeInTheDocument();
  });

  it("shows nothing, not even the divider, when none is configured", () => {
    const { container } = show([]);
    expect(container).toBeEmptyDOMElement();
  });
});
