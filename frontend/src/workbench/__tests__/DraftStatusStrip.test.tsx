import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { DraftReportOut } from "../../api/hooks";
import { DraftStatusStrip } from "../DraftStatusStrip";

const counts = { placed: 3, verify: 2, ambiguous: 0, absent: 0 };

function report(over: Partial<DraftReportOut>): DraftReportOut {
  return {
    coverage: { pages_ok: 4, pages_attempted: 4, failed_terms: [] },
    capped_terms: [],
    empty_terms: [],
    tail_sweep: "ran",
    narration_needed: 5,
    narration_filled: 5,
    scope: "full",
    organize_truncated: false,
    ...over,
  };
}

describe("DraftStatusStrip — cut-off and busy runs are loud (#9)", () => {
  it("a whole run is one quiet line", () => {
    render(<DraftStatusStrip counts={counts} report={report({})} />);
    expect(screen.getByText(/Draft complete/)).toBeInTheDocument();
    expect(screen.queryByText(/Draft completed with gaps/)).toBeNull();
  });

  it("a truncated tail-sweep is a gap, in plain words", () => {
    render(<DraftStatusStrip counts={counts} report={report({ tail_sweep: "truncated" })} />);
    expect(screen.getByText(/Draft completed with gaps/)).toBeInTheDocument();
    expect(
      screen.getByText(/Tail-sweep cut off at the token limit; some names may be missing/),
    ).toBeInTheDocument();
  });

  it("a busy tail-sweep is a gap, never the quiet no-key state", () => {
    render(<DraftStatusStrip counts={counts} report={report({ tail_sweep: "busy" })} />);
    expect(screen.getByText(/Draft completed with gaps/)).toBeInTheDocument();
    expect(screen.getByText(/another discovery for this card was sweeping/)).toBeInTheDocument();
    expect(screen.queryByText(/skipped \(no key\)/)).toBeNull();
  });

  it("a cut-off organize is a gap that says every name is kept", () => {
    render(<DraftStatusStrip counts={counts} report={report({ organize_truncated: true })} />);
    expect(screen.getByText(/Organizing cut off at the token limit/)).toBeInTheDocument();
    expect(screen.getByText(/every name is kept/)).toBeInTheDocument();
  });
});
