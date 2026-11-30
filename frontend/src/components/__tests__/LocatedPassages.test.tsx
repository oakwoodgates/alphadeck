import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { LocatedPassages } from "../LocatedPassages";

const makePassage = (excerpt: string) => ({
  kind: "balance-sheet",
  anchor: "Cash and cash equivalents",
  source_ref: "https://www.sec.gov/Archives/edgar/data/901832/0001/doc.htm",
  excerpt,
});

const LONG_EXCERPT = "A".repeat(550);
const SHORT_EXCERPT = "Short excerpt under 420 characters.";

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("LocatedPassages: overflow measurement and toggle layout", () => {
  it("hides the toggle and fade mask when a >420-char passage does not visually overflow a wide card", () => {
    vi.spyOn(HTMLElement.prototype, "scrollHeight", "get").mockReturnValue(66);
    vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(105);

    render(<LocatedPassages passages={[makePassage(LONG_EXCERPT)]} />);

    const excerpt = screen.getByText(LONG_EXCERPT);
    expect(excerpt).toHaveClass("excerpt", "capped");
    expect(excerpt).not.toHaveClass("clamped");
    expect(screen.queryByRole("button", { name: /show the full passage/i })).toBeNull();
  });

  it("shows a self-aligned .located-toggle button when a passage overflows, and expands/collapses reversibly", async () => {
    vi.spyOn(HTMLElement.prototype, "scrollHeight", "get").mockReturnValue(240);
    vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(105);
    const user = userEvent.setup();

    render(<LocatedPassages passages={[makePassage(SHORT_EXCERPT)]} />);

    const excerpt = screen.getByText(SHORT_EXCERPT);
    expect(excerpt).toHaveClass("excerpt", "capped", "clamped");

    const toggle = screen.getByRole("button", { name: /\+ show the full passage/ });
    expect(toggle).toHaveClass("wb-mini", "ghost", "located-toggle");

    // Expand: unclips and keeps toggle visible so user can collapse back (WB#1)
    await user.click(toggle);
    expect(excerpt).toHaveClass("excerpt");
    expect(excerpt).not.toHaveClass("clamped");
    expect(excerpt).not.toHaveClass("capped");
    const collapse = screen.getByRole("button", { name: /− collapse the passage/ });
    expect(collapse).toHaveClass("located-toggle");

    // Collapse back
    await user.click(collapse);
    expect(excerpt).toHaveClass("excerpt", "capped", "clamped");
    expect(screen.getByRole("button", { name: /\+ show the full passage/ })).toBeInTheDocument();
  });

  it("falls back to the >420-char threshold in jsdom when layout metrics are both 0", () => {
    // jsdom defaults scrollHeight and clientHeight to 0
    const { rerender } = render(<LocatedPassages passages={[makePassage(LONG_EXCERPT)]} />);
    expect(screen.getByText(LONG_EXCERPT)).toHaveClass("clamped");
    expect(screen.getByRole("button", { name: /\+ show the full passage/ })).toHaveClass("located-toggle");

    rerender(<LocatedPassages passages={[makePassage(SHORT_EXCERPT)]} />);
    expect(screen.getByText(SHORT_EXCERPT)).not.toHaveClass("clamped");
    expect(screen.queryByRole("button", { name: /show the full passage/i })).toBeNull();
  });

  it("re-measures overflow when ResizeObserver fires on width changes", () => {
    let scrollH = 66;
    const clientH = 105;
    vi.spyOn(HTMLElement.prototype, "scrollHeight", "get").mockImplementation(() => scrollH);
    vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockImplementation(() => clientH);

    let onResize: ResizeObserverCallback | null = null;
    class FakeResizeObserver {
      constructor(cb: ResizeObserverCallback) {
        onResize = cb;
      }
      observe() {}
      unobserve() {}
      disconnect() {}
    }
    vi.stubGlobal("ResizeObserver", FakeResizeObserver);

    render(<LocatedPassages passages={[makePassage(LONG_EXCERPT)]} />);
    expect(screen.queryByRole("button", { name: /show the full passage/i })).toBeNull();

    // Narrow viewport causes wrapping past max-height
    scrollH = 220;
    act(() => {
      onResize?.([], {} as ResizeObserver);
    });
    expect(screen.getByText(LONG_EXCERPT)).toHaveClass("clamped");
    expect(screen.getByRole("button", { name: /\+ show the full passage/ })).toBeInTheDocument();

    // Widen viewport again: no-op button disappears cleanly
    scrollH = 66;
    act(() => {
      onResize?.([], {} as ResizeObserver);
    });
    expect(screen.getByText(LONG_EXCERPT)).not.toHaveClass("clamped");
    expect(screen.queryByRole("button", { name: /show the full passage/i })).toBeNull();
  });
});
