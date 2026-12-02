"use client";

import { create } from "zustand";

/**
 * Step-up (D-60): when the API answers 403 `STEP_UP_REQUIRED`, the client asks here
 * for a fresh TOTP confirmation. The step-up modal shows the request, gets a token
 * from /admin/auth/step-up and resolves it; the client then retries the original
 * request with `X-Admin-Step-Up`. Cancelling resolves null.
 */
type Pending = { message: string; resolve: (token: string | null) => void };

type StepUpState = {
  pending: Pending | null;
  settle: (token: string | null) => void;
};

export const useStepUp = create<StepUpState>((set, get) => ({
  pending: null,
  settle: (token) => {
    get().pending?.resolve(token);
    set({ pending: null });
  },
}));

/** Ask the admin for a TOTP code; resolves the step-up token, or null if cancelled. */
export function requestStepUp(message: string): Promise<string | null> {
  return new Promise((resolve) => {
    const previous = useStepUp.getState().pending;
    previous?.resolve(null); // only one prompt at a time
    useStepUp.setState({ pending: { message, resolve } });
  });
}
