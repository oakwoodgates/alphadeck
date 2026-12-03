import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { CallCardResponse } from "../../api/hooks";
import { MIXED_HISTORY_TAG } from "../../cockpit/dataFlags";
import { CallCard } from "../CallCard";

// The call card's trigger rows and the steward's insider history flag: a Form 4 row fired before the member's cutoff
// carries the tag (with the reason on hover); a row on or after it, a row of another source and a card read without
// the flag show none. Generic fixture: ticker ZZTRA, cutoff 2025-06-01.

const form4 = { source: "form4", ref: "0001990001-25-000001", url: null, detail: [] };

function card(triggers: Record<string, unknown>[], risks: Record<string, unknown>[] = []) {
  return {
    thesis_id: "t1",
    asof: "2025-10-01",
    state: "armed",
    verdict: "core_entry",
    conviction_grade: null,
    confirmation_grade: null,
    entry_grade: null,
    armed_security_id: null,
    expression: null,
    exit_by: null,
    arm_until: null,
    catalyst_surface: [],
    confidence: null,
    key_conviction: { turned: true, detail: "c" },
    key_confirmation: { turned: false, detail: "c" },
    triggers_fired: triggers,
    risk_signals: risks,
    missing: [],
    counter_case: "",
    safe_sleeve: null,
    armed_members: [],
    watch_members: [],
  } as unknown as CallCardResponse;
}

const row = (event_date: string, over: Record<string, unknown> = {}) => ({
  label: `Director bought (${event_date})`,
  kind: "insider",
  grade: "core",
  ticker: "ZZTRA",
  event_date,
  sources: [form4],
  ...over,
});

const FLAGGED = new Map([["ZZTRA", "2025-06-01"]]);

describe("CallCard: the insider history tag on a trigger row", () => {
  it("tags the Form 4 row fired before the cutoff, with the reason on hover", () => {
    render(<CallCard card={card([row("2025-03-10"), row("2025-09-10")])} insiderHistory={FLAGGED} />);
    const tags = screen.getAllByText(MIXED_HISTORY_TAG);
    expect(tags).toHaveLength(1);
    expect(tags[0]).toHaveAttribute("title", expect.stringContaining("before 2025-06-01"));
    expect(tags[0].closest("li, div")?.textContent).toContain("2025-03-10");
  });

  it("tags a risk row too", () => {
    render(<CallCard card={card([], [row("2025-03-10", { kind: "insider_sell" })])} insiderHistory={FLAGGED} />);
    expect(screen.getAllByText(MIXED_HISTORY_TAG)).toHaveLength(1);
  });

  it("leaves a row of another source, another ticker and a card read without the flag untagged", () => {
    const { unmount } = render(
      <CallCard
        card={card([row("2025-03-10", { sources: [{ source: "8k", ref: "x", url: null, detail: [] }] }), row("2025-03-10", { ticker: "ZZOTH" })])}
        insiderHistory={FLAGGED}
      />,
    );
    expect(screen.queryByText(MIXED_HISTORY_TAG)).toBeNull();
    unmount();
    render(<CallCard card={card([row("2025-03-10")])} />);
    expect(screen.queryByText(MIXED_HISTORY_TAG)).toBeNull();
  });
});
