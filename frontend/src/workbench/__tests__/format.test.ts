import { describe, expect, it } from "vitest";

import type { ProvenanceOut } from "../../api/hooks";
import {
  capGap,
  capText,
  formatMarketCap,
  insiderNaLabel,
  meterValueLabel,
  originWithFiler,
  RUNWAY_NOT_APPLICABLE_REF,
  scoredCapGap,
} from "../format";

describe("formatMarketCap", () => {
  it("scales to B/M and renders '—' for missing (no fake $0)", () => {
    expect(formatMarketCap(8_000_000_000)).toBe("$8.0B");
    expect(formatMarketCap(600_000_000)).toBe("$600M");
    expect(formatMarketCap(null)).toBe("—");
    expect(formatMarketCap(undefined)).toBe("—");
  });
});

describe("meterValueLabel", () => {
  it("renders each meter and the meter-specific no-data cases", () => {
    expect(meterValueLabel("purity", { pips: 4, value: 77, provenance: [] })).toBe("77%");
    expect(meterValueLabel("runway", { pips: 2, value: 18, provenance: [] })).toBe(
      "18 mo at last quarter's pace",
    );
    // runway null = cash-generative (top pip, no months); dilution null with no reason = no dilution data
    expect(meterValueLabel("runway", { pips: 4, value: null, provenance: [] })).toBe(
      "cash-generative last quarter",
    );
    expect(meterValueLabel("dilution", { pips: null, value: null, provenance: [] })).toBe(
      "no dilution data",
    );
    expect(meterValueLabel("catalysts", { pips: 0, value: 0, provenance: [] })).toBe("0 live");
    expect(
      meterValueLabel("market cap", { pips: null, value: 2_500_000_000, provenance: [] }),
    ).toBe("$2.5B");
  });
});

describe("meterValueLabel — market cap with one input on file (the gate-3 'no save?' fix)", () => {
  const prov = (source: string) => ({ source, ref: "r", url: null, detail: {} });
  it("names the missing half instead of a bare '—'", () => {
    // a ratified shares fact, no price bars yet (the awaiting-note rides as source "computed")
    expect(
      meterValueLabel("market cap", {
        pips: null,
        value: null,
        provenance: [prov("10-q-cover"), prov("computed")],
      }),
    ).toBe("shares on file · needs price");
    // price bars, no ratified shares yet
    expect(
      meterValueLabel("market cap", { pips: null, value: null, provenance: [prov("price")] }),
    ).toBe("price on file · needs shares");
  });
  it("says the share count is withheld when the steward withheld it, with or without a price", () => {
    const held = { source: "computed", ref: "market-cap:share-count-withheld", url: null, detail: {} };
    expect(
      meterValueLabel("market cap", { pips: null, value: null, provenance: [prov("price"), held] }),
    ).toBe("share count withheld");
    expect(meterValueLabel("market cap", { pips: null, value: null, provenance: [held] })).toBe(
      "share count withheld",
    );
  });
  it("stays '—' with nothing on file, and formats normally with a value", () => {
    expect(meterValueLabel("market cap", { pips: null, value: null, provenance: [] })).toBe("—");
    expect(
      meterValueLabel("market cap", { pips: null, value: 2_500_000_000, provenance: [] }),
    ).toBe("$2.5B");
  });
});

describe("originWithFiler (origin composed with the foreign-filer tell)", () => {
  it("composes 'origin · form · no Form 4' for a foreign filer", () => {
    expect(originWithFiler("Canada", "40-F")).toBe("Canada · 40-F · no Form 4");
    expect(originWithFiler("Cayman Islands", "20-F")).toBe("Cayman Islands · 20-F · no Form 4");
  });
  it("drops the origin half when origin is unknown", () => {
    expect(originWithFiler(null, "40-F")).toBe("40-F · no Form 4");
    expect(originWithFiler("", "20-F")).toBe("20-F · no Form 4");
    expect(originWithFiler("  ", "40-F")).toBe("40-F · no Form 4");
  });
  it("leaves the origin UNCHANGED for a domestic / unknown filer (form null)", () => {
    expect(originWithFiler("US", null)).toBe("US");
    expect(originWithFiler("Shanghai", undefined)).toBe("Shanghai");
    expect(originWithFiler(null, null)).toBeNull(); // both unknown → the honest abstain (no cell)
    expect(originWithFiler("", "")).toBeNull();
  });
});

describe("insiderNaLabel (the structural insider N/A)", () => {
  it("names the regime form and the §16 exemption", () => {
    expect(insiderNaLabel("40-F")).toBe("N/A — foreign filer (40-F), no Form 4 (§16-exempt)");
    expect(insiderNaLabel("20-F")).toBe("N/A — foreign filer (20-F), no Form 4 (§16-exempt)");
  });
  it("falls back to a generic label with no form (defensive, never crashes)", () => {
    expect(insiderNaLabel(null)).toBe("N/A — foreign filer (foreign form), no Form 4 (§16-exempt)");
    expect(insiderNaLabel(undefined)).toBe(
      "N/A — foreign filer (foreign form), no Form 4 (§16-exempt)",
    );
  });
});

describe("meterValueLabel — runway with no data reads '—', never 'cash-generative last quarter'", () => {
  const fig = (pips: number | null, value: number | null, provenance: ProvenanceOut[] = []) => ({
    pips,
    value,
    provenance,
  });

  it("returns '—' when runway pips are null and not marked n/a", () => {
    expect(meterValueLabel("runway", fig(null, null))).toBe("—");
  });

  it("still returns 'cash-generative last quarter' when pips are scored with null months", () => {
    expect(meterValueLabel("runway", fig(4, null))).toBe("cash-generative last quarter");
  });

  it("still returns 'n/a' when runway is marked not-applicable", () => {
    expect(
      meterValueLabel(
        "runway",
        fig(null, null, [{ source: "computed", ref: RUNWAY_NOT_APPLICABLE_REF, url: null, detail: {} }]),
      ),
    ).toBe("n/a");
  });
});

describe("a cap the owner withholds (platform_values.market_cap)", () => {
  const flagged = {
    source: "computed",
    ref: "market-cap:price-flagged",
    url: null,
    detail: { gap: "flagged", note: "The cap is withheld: price feed stopped." },
  };
  it("reads the gap and its words from the figure; a withheld cap carries no number", () => {
    const fig = { pips: null, value: null, provenance: [flagged] };
    const gap = scoredCapGap(fig);
    expect(gap).toEqual({ gap: "flagged", note: "The cap is withheld: price feed stopped.", withheld: true });
    expect(capText(fig.value, gap)).toBe("withheld");
    expect(meterValueLabel("market cap", fig)).toBe("cap withheld");
    // the gap decides, so a number beside it would still not show
    expect(capText(50_000_000, gap)).toBe("withheld");
  });
  it("tells a missing input (unknown) from a held-back number (withheld)", () => {
    expect(capGap("no_price", "No price bars")?.withheld).toBe(false);
    expect(capText(null, capGap("no_price", null))).toBe("—");
    expect(capGap("ads_unread", null)?.withheld).toBe(true);
    expect(capGap(null, null)).toBeNull();
    expect(capText(2_500_000_000, null)).toBe("$2.5B");
  });
});
