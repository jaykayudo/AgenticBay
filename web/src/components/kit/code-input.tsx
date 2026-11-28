"use client";

import { useRef } from "react";

import { cn } from "@/lib/utils";

/**
 * Six digit boxes for an emailed code. Typing moves forward, Backspace moves back,
 * pasting fills every box; `onComplete` fires once all boxes are filled.
 */
export function CodeInput({
  value,
  onChange,
  onComplete,
  length = 6,
  disabled,
  invalid,
  autoFocus,
}: {
  value: string;
  onChange: (value: string) => void;
  onComplete?: (value: string) => void;
  length?: number;
  disabled?: boolean;
  invalid?: boolean;
  autoFocus?: boolean;
}) {
  const refs = useRef<(HTMLInputElement | null)[]>([]);
  const digits = Array.from({ length }, (_, i) => value[i] ?? "");

  const update = (next: string, focusIndex?: number) => {
    const clean = next.replace(/\D/g, "").slice(0, length);
    onChange(clean);
    if (focusIndex !== undefined) refs.current[Math.min(focusIndex, length - 1)]?.focus();
    if (clean.length === length) onComplete?.(clean);
  };

  return (
    <div role="group" aria-label="Verification code" className="flex gap-2">
      {digits.map((digit, i) => (
        <input
          key={i}
          ref={(el) => {
            refs.current[i] = el;
          }}
          value={digit}
          inputMode="numeric"
          autoComplete={i === 0 ? "one-time-code" : "off"}
          aria-label={`Digit ${i + 1}`}
          aria-invalid={invalid || undefined}
          disabled={disabled}
          autoFocus={autoFocus && i === 0}
          maxLength={length}
          onChange={(e) => {
            const typed = e.target.value.replace(/\D/g, "");
            if (!typed) return;
            if (typed.length > 1) {
              // A paste or autofill into one box: spread it from here.
              update(value.slice(0, i) + typed, i + typed.length);
              return;
            }
            const chars = digits.slice();
            chars[i] = typed;
            update(chars.join("").slice(0, Math.max(value.length, i + 1)), i + 1);
          }}
          onKeyDown={(e) => {
            if (e.key === "Backspace") {
              e.preventDefault();
              if (digit) {
                update(value.slice(0, i) + value.slice(i + 1), i);
              } else if (i > 0) {
                update(value.slice(0, i - 1) + value.slice(i), i - 1);
              }
            } else if (e.key === "ArrowLeft" && i > 0) {
              refs.current[i - 1]?.focus();
            } else if (e.key === "ArrowRight" && i < length - 1) {
              refs.current[i + 1]?.focus();
            }
          }}
          onPaste={(e) => {
            e.preventDefault();
            update(e.clipboardData.getData("text"), length - 1);
          }}
          className={cn(
            "tabular size-11 rounded-lg border border-input bg-background text-center text-lg font-semibold outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:opacity-50 aria-invalid:border-destructive"
          )}
        />
      ))}
    </div>
  );
}
