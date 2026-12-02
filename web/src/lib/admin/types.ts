/** Admin API shapes the console reads (most admin routes return untyped JSON). */

export type AdminRole = "SUPERADMIN" | "OPS" | "FINANCE";

export type AdminMe = {
  id: string;
  email: string;
  role: AdminRole;
  totpEnabled: boolean;
  lastLoginAt: string | null;
};

export type Page<T> = { items: T[]; meta: { total: number; limit: number; offset: number } };

export type SearchHit = {
  kind:
    | "user"
    | "agent"
    | "session"
    | "job"
    | "invoice"
    | "transfer"
    | "deposit"
    | "dispute"
    | "approval";
  id: string;
  label: string;
  sublabel: string | null;
};

/** Anything the backend returns as a JSON object. */
export type Json = Record<string, unknown>;
