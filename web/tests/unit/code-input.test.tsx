import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";

import { CodeInput } from "@/components/kit/code-input";

function Harness({ onComplete }: { onComplete: (v: string) => void }) {
  const [value, setValue] = useState("");
  return <CodeInput value={value} onChange={setValue} onComplete={onComplete} />;
}

describe("CodeInput", () => {
  it("moves forward as digits are typed and completes at six", async () => {
    const onComplete = vi.fn();
    render(<Harness onComplete={onComplete} />);
    await userEvent.click(screen.getByLabelText("Digit 1"));
    await userEvent.keyboard("123456");
    expect(onComplete).toHaveBeenCalledWith("123456");
    expect(screen.getByLabelText("Digit 6")).toHaveValue("6");
  });

  it("ignores letters", async () => {
    render(<Harness onComplete={vi.fn()} />);
    await userEvent.click(screen.getByLabelText("Digit 1"));
    await userEvent.keyboard("a1");
    expect(screen.getByLabelText("Digit 1")).toHaveValue("1");
  });

  it("fills every box from a paste", async () => {
    const onComplete = vi.fn();
    render(<Harness onComplete={onComplete} />);
    await userEvent.click(screen.getByLabelText("Digit 1"));
    await userEvent.paste("98-76 54");
    expect(onComplete).toHaveBeenCalledWith("987654");
  });

  it("steps back on Backspace", async () => {
    render(<Harness onComplete={vi.fn()} />);
    await userEvent.click(screen.getByLabelText("Digit 1"));
    await userEvent.keyboard("12{Backspace}{Backspace}");
    expect(screen.getByLabelText("Digit 1")).toHaveValue("");
    expect(screen.getByLabelText("Digit 2")).toHaveValue("");
  });
});
