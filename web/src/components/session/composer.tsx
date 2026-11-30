"use client";

import { ArrowUp, Square } from "lucide-react";
import { useState } from "react";

import { cn } from "@/lib/utils";

/** Enter sends, Shift+Enter adds a line; a stop button while the agent works. */
export function Composer({
  onSend,
  onStop,
  thinking,
  disabled,
  placeholder = "Tell your agent what you need…",
  autoFocus,
}: {
  onSend: (text: string) => void;
  onStop?: () => void;
  thinking?: boolean;
  disabled?: boolean;
  placeholder?: string;
  autoFocus?: boolean;
}) {
  const [text, setText] = useState("");
  const send = () => {
    const value = text.trim();
    if (!value || disabled) return;
    onSend(value);
    setText("");
  };
  return (
    <form
      className="flex items-end gap-2 rounded-2xl border bg-background p-2 shadow-sm focus-within:ring-3 focus-within:ring-ring/30"
      onSubmit={(e) => {
        e.preventDefault();
        send();
      }}
    >
      <label htmlFor="composer" className="sr-only">
        Message your agent
      </label>
      <textarea
        id="composer"
        rows={1}
        value={text}
        disabled={disabled}
        autoFocus={autoFocus}
        placeholder={placeholder}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            send();
          }
        }}
        className="field-sizing-content max-h-40 min-h-10 flex-1 resize-none bg-transparent px-2 py-2 text-sm outline-none disabled:cursor-not-allowed"
      />
      {thinking && onStop ? (
        <button
          type="button"
          aria-label="Stop"
          onClick={onStop}
          className="inline-flex size-10 items-center justify-center rounded-xl border hover:bg-muted"
        >
          <Square className="size-4 fill-current" />
        </button>
      ) : (
        <button
          type="submit"
          aria-label="Send"
          disabled={disabled || !text.trim()}
          className={cn(
            "inline-flex size-10 items-center justify-center rounded-xl bg-primary text-primary-foreground",
            "disabled:opacity-40"
          )}
        >
          <ArrowUp className="size-4" />
        </button>
      )}
    </form>
  );
}
