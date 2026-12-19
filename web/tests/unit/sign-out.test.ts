import { afterEach, expect, test, vi } from "vitest";

import { signOut, useSession } from "@/lib/auth/session";

afterEach(() => vi.unstubAllGlobals());

test("signing out clears the session, then loads /login as a full page", async () => {
  const fetchMock = vi.fn().mockResolvedValue(new Response(null, { status: 204 }));
  const replace = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
  vi.stubGlobal("location", { replace });
  useSession.getState().setAccessToken("token");

  await signOut();

  expect(fetchMock).toHaveBeenCalledWith("/bff/auth/logout", expect.anything());
  expect(useSession.getState().status).toBe("anonymous");
  expect(replace).toHaveBeenCalledWith("/login");
});
