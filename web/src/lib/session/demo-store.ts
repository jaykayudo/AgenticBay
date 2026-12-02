"use client";

import { create } from "zustand";

import type { InvoiceView } from "@/components/chat/types";

/** The open session's unpaid invoices, for the demo drawer's "Simulate payment" (D-70). */
export const useDemoSession = create<{
  invoices: InvoiceView[];
  setInvoices: (invoices: InvoiceView[]) => void;
}>((set) => ({
  invoices: [],
  setInvoices: (invoices) => set({ invoices }),
}));
