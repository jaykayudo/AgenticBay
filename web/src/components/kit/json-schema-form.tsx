"use client";

import { useState } from "react";

import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

/**
 * A form for the JSON Schema subset agents publish for their inputs (research 23):
 * an object of string (incl. enum, format email/uri/date), number/integer, boolean
 * and arrays of strings, with `required`, min/max and lengths. Built here and used
 * by the job request step from Phase 14.
 */
export type JsonSchema = {
  type?: string;
  title?: string;
  description?: string;
  properties?: Record<string, JsonSchema>;
  required?: string[];
  enum?: (string | number)[];
  format?: string;
  default?: unknown;
  minimum?: number;
  maximum?: number;
  minLength?: number;
  maxLength?: number;
  items?: JsonSchema;
};

export type JsonValue = Record<string, unknown>;

/** Field errors for a value against the schema (keys are property names). */
export function validateAgainst(schema: JsonSchema, value: JsonValue): Record<string, string> {
  const errors: Record<string, string> = {};
  for (const [key, prop] of Object.entries(schema.properties ?? {})) {
    const v = value[key];
    const missing = v === undefined || v === "" || (Array.isArray(v) && v.length === 0);
    if (missing) {
      if (schema.required?.includes(key)) errors[key] = "Required";
      continue;
    }
    if (prop.type === "number" || prop.type === "integer") {
      const n = Number(v);
      if (Number.isNaN(n)) errors[key] = "Enter a number";
      else if (prop.type === "integer" && !Number.isInteger(n))
        errors[key] = "Enter a whole number";
      else if (prop.minimum !== undefined && n < prop.minimum)
        errors[key] = `At least ${prop.minimum}`;
      else if (prop.maximum !== undefined && n > prop.maximum)
        errors[key] = `At most ${prop.maximum}`;
    } else if (prop.type === "string" && typeof v === "string") {
      if (prop.minLength !== undefined && v.length < prop.minLength)
        errors[key] = `At least ${prop.minLength} characters`;
      else if (prop.maxLength !== undefined && v.length > prop.maxLength)
        errors[key] = `At most ${prop.maxLength} characters`;
      else if (prop.format === "email" && !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(v))
        errors[key] = "Enter an email";
      else if (prop.format === "uri" && !/^https?:\/\/\S+$/.test(v))
        errors[key] = "Enter a link (https://…)";
    }
  }
  return errors;
}

/** The value with numbers cast and empty optionals dropped, ready to send. */
export function normalizeValue(schema: JsonSchema, value: JsonValue): JsonValue {
  const out: JsonValue = {};
  for (const [key, prop] of Object.entries(schema.properties ?? {})) {
    const v = value[key];
    if (v === undefined || v === "") continue;
    out[key] = prop.type === "number" || prop.type === "integer" ? Number(v) : v;
  }
  return out;
}

function initialValue(schema: JsonSchema): JsonValue {
  const out: JsonValue = {};
  for (const [key, prop] of Object.entries(schema.properties ?? {})) {
    if (prop.default !== undefined) out[key] = prop.default;
  }
  return out;
}

export function JsonSchemaForm({
  schema,
  onSubmit,
  submitLabel = "Continue",
  initial,
  disabled,
  locked = [],
  lockedNote = "Filled by your agent",
  serverErrors,
}: {
  schema: JsonSchema;
  onSubmit: (value: JsonValue) => void;
  submitLabel?: string;
  initial?: JsonValue;
  disabled?: boolean;
  /** Fields shown read-only with an Edit link (values another party filled in). */
  locked?: string[];
  lockedNote?: string;
  /** Per-field messages from the server (422). */
  serverErrors?: Record<string, string>;
}) {
  const [value, setValue] = useState<JsonValue>(() => ({ ...initialValue(schema), ...initial }));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [unlocked, setUnlocked] = useState<Set<string>>(() => new Set());
  const shownErrors = { ...serverErrors, ...errors };
  const set = (key: string, v: unknown) => setValue((prev) => ({ ...prev, [key]: v }));

  return (
    <form
      noValidate
      className="space-y-4"
      onSubmit={(e) => {
        e.preventDefault();
        const found = validateAgainst(schema, value);
        setErrors(found);
        if (Object.keys(found).length === 0) onSubmit(normalizeValue(schema, value));
      }}
    >
      {Object.entries(schema.properties ?? {}).map(([key, prop]) => {
        const id = `jsf-${key}`;
        const label = prop.title ?? key;
        const required = schema.required?.includes(key);
        const error = shownErrors[key];
        const isLocked = locked.includes(key) && !unlocked.has(key);
        const secret = prop.format === "password" || prop.format === "secret";
        const describedBy =
          [prop.description ? `${id}-desc` : "", error ? `${id}-err` : ""]
            .filter(Boolean)
            .join(" ") || undefined;
        const common = {
          id,
          "aria-invalid": error ? true : undefined,
          "aria-describedby": describedBy,
          disabled: disabled || isLocked,
        };
        let control: React.ReactNode;
        if (prop.type === "boolean") {
          control = (
            <input
              {...common}
              type="checkbox"
              checked={value[key] === true}
              onChange={(e) => set(key, e.target.checked)}
              className="size-4 accent-primary"
            />
          );
        } else if (prop.enum) {
          control = (
            <select
              {...common}
              value={String(value[key] ?? "")}
              onChange={(e) => set(key, e.target.value)}
              className="h-8 w-full rounded-lg border border-input bg-transparent px-2 text-sm"
            >
              <option value="">Choose…</option>
              {prop.enum.map((option) => (
                <option key={String(option)} value={String(option)}>
                  {String(option)}
                </option>
              ))}
            </select>
          );
        } else if (prop.type === "array") {
          control = (
            <Input
              {...common}
              value={Array.isArray(value[key]) ? (value[key] as string[]).join(", ") : ""}
              placeholder="Separate items with commas"
              onChange={(e) =>
                set(
                  key,
                  e.target.value
                    .split(",")
                    .map((s) => s.trim())
                    .filter(Boolean)
                )
              }
            />
          );
        } else if (prop.type === "string" && (prop.maxLength ?? 0) > 200) {
          control = (
            <textarea
              {...common}
              rows={4}
              value={String(value[key] ?? "")}
              onChange={(e) => set(key, e.target.value)}
              className="w-full rounded-lg border border-input bg-transparent px-2.5 py-1.5 text-sm"
            />
          );
        } else {
          const type =
            prop.type === "number" || prop.type === "integer"
              ? "number"
              : secret
                ? "password"
                : prop.format === "email"
                  ? "email"
                  : prop.format === "uri"
                    ? "url"
                    : prop.format === "date"
                      ? "date"
                      : "text";
          control = (
            <Input
              {...common}
              type={type}
              value={String(value[key] ?? "")}
              onChange={(e) => set(key, e.target.value)}
            />
          );
        }
        return (
          <div
            key={key}
            className={prop.type === "boolean" ? "flex items-center gap-2" : "space-y-1.5"}
          >
            {prop.type === "boolean" ? control : null}
            <Label htmlFor={id}>
              {label}
              {required ? <span className="text-status-danger"> *</span> : null}
            </Label>
            {prop.type === "boolean" ? null : control}
            {prop.description ? (
              <p id={`${id}-desc`} className="text-xs text-muted-foreground">
                {prop.description}
              </p>
            ) : null}
            {isLocked ? (
              <p className="flex items-center gap-2 text-xs text-muted-foreground">
                {lockedNote}
                <button
                  type="button"
                  className="text-primary underline underline-offset-2"
                  onClick={() => setUnlocked((prev) => new Set(prev).add(key))}
                >
                  Edit
                </button>
              </p>
            ) : null}
            {error ? (
              <p id={`${id}-err`} className="text-xs text-status-danger">
                {error}
              </p>
            ) : null}
          </div>
        );
      })}
      <button
        type="submit"
        disabled={disabled}
        className="inline-flex h-9 items-center rounded-lg bg-primary px-4 text-sm font-medium text-primary-foreground disabled:opacity-50"
      >
        {submitLabel}
      </button>
    </form>
  );
}
