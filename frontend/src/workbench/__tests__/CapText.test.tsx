import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { CapText } from "../CapText";
import { capGap } from "../format";

describe("CapText", () => {
  const held = capGap("flagged", "The cap is withheld: price feed stopped.");
  it("shows a withheld cap as 'withheld' with the reason on hover, never the number", () => {
    render(<CapText value={50_000_000} gap={held} />);
    const cell = screen.getByText("withheld");
    expect(cell.getAttribute("title")).toBe("The cap is withheld: price feed stopped.");
    expect(screen.queryByText("$50M")).toBeNull();
  });
  it("writes the reason out inline", () => {
    render(<CapText value={50_000_000} gap={held} inline />);
    expect(screen.getByText("The cap is withheld: price feed stopped.")).toBeTruthy();
  });
  it("shows a stated cap as its number", () => {
    render(<CapText value={50_000_000} gap={null} />);
    expect(screen.getByText("$50M")).toBeTruthy();
  });
});
