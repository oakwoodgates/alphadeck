import { describe, expect, it } from "vitest";

// V2 C1: a company a runway means nothing for (a bank, insurer, broker, exchange, asset manager, lender or fund
// trust). The scored read gives its runway no pips and a `runway:not-applicable` entry with the sentence; the meter
// reads a plain "n/a" (never "—", never a warning).
import { meterValueLabel, runwayNotApplicable } from "../format";

const NOTE =
  "Runway does not apply to this kind of company (a bank, insurer, broker, exchange, asset manager, lender or fund trust): its cash moves with customer money, loans or fund flows, not with spending.";
const na = {
  pips: null,
  value: null,
  provenance: [
    { source: "10-q", ref: "https://www.sec.gov/x.htm", detail: { cash_usd: 12_000_000, quarterly_burn_usd: 3_000_000 } },
    { source: "computed", ref: "runway:not-applicable", detail: { note: NOTE } },
  ],
};

describe("runway does not apply", () => {
  it("the words: n/a and the sentence", () => {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const f = na as any;
    expect(runwayNotApplicable(f)).toBe(NOTE);
    expect(meterValueLabel("runway", f)).toBe("n/a");
    // unchanged for a runway that applies
    expect(runwayNotApplicable({ pips: 2, value: 9, provenance: [] })).toBeNull();
    expect(meterValueLabel("runway", { pips: 4, value: null, provenance: [] })).toBe("cash-generative last quarter");
  });
});
