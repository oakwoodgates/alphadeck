import { describe, expect, it } from "vitest";

import {
  BUSINESS_TYPES,
  businessTypeLabel,
  countryClass,
  exchangeClass,
  filerRegime,
  formatMarketCap,
  insiderNaLabel,
  isAcronymTerm,
  memberHasFundamentals,
  meterValueLabel,
  onFileValues,
  originWithFiler,
  provChip,
  provNotes,
  sharesAsof,
  sharesSource,
  annualSharesTitle,
  spacClass,
  staleSharesMonths,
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

describe("memberHasFundamentals — a ratified shares fact counts before a price exists", () => {
  const fig = (value: number | null = null, provenance: { source: string }[] = []) => ({
    pips: null,
    value,
    provenance,
  });
  it("counts the shares-on-file member (the funnel must move on a confirm)", () => {
    const m = {
      purity: fig(),
      runway: fig(),
      market_cap: fig(null, [{ source: "10-q-cover" }, { source: "computed" }]),
    };
    expect(memberHasFundamentals(m)).toBe(true);
  });
  it("price bars alone are NOT operator-confirmed data", () => {
    const m = { purity: fig(), runway: fig(), market_cap: fig(null, [{ source: "price" }]) };
    expect(memberHasFundamentals(m)).toBe(false);
  });
});

describe("BUSINESS_TYPES (the re-tag select's option list)", () => {
  it("every offered leaf carries a real display label (no raw-key fallback in the picker)", () => {
    for (const b of BUSINESS_TYPES) {
      expect(businessTypeLabel(b)).toBeTruthy();
      expect(businessTypeLabel(b)).not.toBe("—"); // a pickable leaf never reads as the unclassified dash
    }
    expect(BUSINESS_TYPES).toContain("spac"); // the operator-ruled leaf (A-now)
    expect(BUSINESS_TYPES).toContain("other"); // the visible tail stays pickable
  });
});

describe("isAcronymTerm (G — the collision-lens predicate)", () => {
  it("marks single all-caps tokens as collision-prone", () => {
    expect(isAcronymTerm("HBM")).toBe(true);
    expect(isAcronymTerm("DRAM")).toBe(true);
    expect(isAcronymTerm("H100")).toBe(true); // digits allowed after a leading letter
    expect(isAcronymTerm(" HBM ")).toBe(true); // authored whitespace tolerated
    // NAND is a real word AND all-caps — it clusters BY DESIGN (the v1 rule is deliberately simple;
    // judged on live data, tweaked after).
    expect(isAcronymTerm("NAND")).toBe(true);
  });
  it("never marks phrases, mixed case, or single letters", () => {
    expect(isAcronymTerm("high-bandwidth memory")).toBe(false); // spelled-out phrase
    expect(isAcronymTerm("NAND flash")).toBe(false); // two words
    expect(isAcronymTerm("Hbm")).toBe(false); // mixed case
    expect(isAcronymTerm("psilocybin")).toBe(false); // ordinary word
    expect(isAcronymTerm("A")).toBe(false); // one letter is not an acronym
    expect(isAcronymTerm("3PAR")).toBe(false); // must start with a letter (v1)
  });
});

describe("countryClass (the Country filter bucket)", () => {
  it("maps the resolve_origin output to US / foreign / unknown", () => {
    expect(countryClass("US")).toBe("us");
    expect(countryClass("us")).toBe("us"); // case-insensitive
    // any other place string is foreign — city, region, or country alike
    expect(countryClass("Shanghai")).toBe("foreign");
    expect(countryClass("Cayman Islands")).toBe("foreign");
    expect(countryClass("British Columbia, Canada")).toBe("foreign");
    // no origin (no chip) → unknown; never a guessed country
    expect(countryClass(null)).toBe("unknown");
    expect(countryClass(undefined)).toBe("unknown");
    expect(countryClass("")).toBe("unknown");
    expect(countryClass("   ")).toBe("unknown");
  });
});

describe("filerRegime (the foreign-filer regime name)", () => {
  it("maps the wire form to its §16-exempt regime, else null", () => {
    expect(filerRegime("40-F")).toBe("Canadian MJDS");
    expect(filerRegime("20-F")).toBe("FPI");
    expect(filerRegime("40-f")).toBe("Canadian MJDS"); // case-insensitive
    expect(filerRegime("10-K")).toBeNull(); // a domestic form is not a foreign regime
    expect(filerRegime(null)).toBeNull();
    expect(filerRegime(undefined)).toBeNull();
    expect(filerRegime("")).toBeNull();
  });
});

describe("originWithFiler (origin composed with the foreign-filer tell)", () => {
  it("composes 'origin · form · no Form 4' for a foreign filer", () => {
    expect(originWithFiler("Canada", "40-F")).toBe("Canada · 40-F · no Form 4");
    expect(originWithFiler("Cayman Islands", "20-F")).toBe("Cayman Islands · 20-F · no Form 4");
  });
  it("drops the origin half when origin is unknown (the bare filer chip — the ChainEditor's use)", () => {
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

describe("exchangeClass (the Exchange filter bucket)", () => {
  it("maps the five master exchange values to main / otc / other / unknown", () => {
    expect(exchangeClass("Nasdaq")).toBe("main");
    expect(exchangeClass("NYSE")).toBe("main");
    expect(exchangeClass("NASDAQ")).toBe("main"); // case-insensitive
    expect(exchangeClass("OTC")).toBe("otc");
    expect(exchangeClass("CBOE")).toBe("other"); // the only non-mainstream/non-OTC listed value
    // no exchange listed → its own unknown bucket (not folded into other)
    expect(exchangeClass(null)).toBe("unknown");
    expect(exchangeClass(undefined)).toBe("unknown");
    expect(exchangeClass("")).toBe("unknown");
  });
});

describe("spacClass (the blank-check / Type filter bucket)", () => {
  it("maps the stored SIC sector description to spac / other / unknown", () => {
    // SIC 6770's official description, verbatim from submissions `sicDescription`
    expect(spacClass("Blank Checks")).toBe("spac");
    expect(spacClass("BLANK CHECKS")).toBe("spac"); // case-insensitive
    expect(spacClass(" Blank Checks ")).toBe("spac"); // whitespace tolerated
    // any operating sector → other
    expect(spacClass("Pharmaceutical Preparations")).toBe("other");
    expect(spacClass("Services-Prepackaged Software")).toBe("other");
    // no sector loaded (un-enriched / off-universe) → unknown; never a guessed shell
    expect(spacClass(null)).toBe("unknown");
    expect(spacClass(undefined)).toBe("unknown");
    expect(spacClass("")).toBe("unknown");
    expect(spacClass("   ")).toBe("unknown");
  });
});

describe("provChip", () => {
  it("links a full-URL ref and a price ref, plain otherwise", () => {
    const filing = provChip({ source: "10-q", ref: "https://www.sec.gov/x.htm", detail: {} });
    expect(filing.url).toBe("https://www.sec.gov/x.htm");
    const price = provChip({ source: "price", ref: "price:2026-06-05", detail: {} });
    expect(price.text).toBe("price · 2026-06-05");
    expect(price.url).toBeNull();
    const plain = provChip({ source: "10-q", ref: "10-Q", detail: {} });
    expect(plain.url).toBeNull(); // a non-URL, non-price ref isn't clickable
  });
});

describe("provNotes", () => {
  it("collects distinct detail.note strings (the why-lines)", () => {
    expect(
      provNotes([
        { source: "10-q", ref: "x", detail: { note: "ENTRA1 burn composition" } },
        { source: "price", ref: "price:2026-06-05", detail: {} },
      ]),
    ).toEqual(["ENTRA1 burn composition"]);
  });
});

describe("onFileValues", () => {
  it("recovers the ratified values per fact type from the meters' provenance detail", () => {
    const map = onFileValues({
      purity: {
        pips: 3,
        value: 77,
        provenance: [
          { source: "10-k-segment", ref: "K", detail: { mix_pct: 77, segment_label: "reactors", note: "basis" } },
        ],
      },
      runway: {
        pips: 4,
        value: 60,
        provenance: [{ source: "10-q", ref: "Q", detail: { cash_usd: 1e9, quarterly_burn_usd: 5e7 } }],
      },
      market_cap: {
        pips: null,
        value: 2.5e9,
        provenance: [
          { source: "10-q-cover", ref: "SH", detail: { shares: 1e8 } },
          { source: "price", ref: "price:2026-06-01", detail: { close: 25 } },
        ],
      },
    });
    expect(map.revenue_mix).toEqual({ mix_pct: 77, segment_label: "reactors", note: "basis" });
    expect(map.shares_outstanding).toEqual({ shares: 1e8, note: undefined });
    expect(map.cash_burn).toEqual({ cash_usd: 1e9, quarterly_burn_usd: 5e7, note: undefined });
  });

  it("absent facts stay absent; price/computed provenance never counts as on file", () => {
    const map = onFileValues({
      purity: { pips: null, value: null, provenance: [] },
      runway: { pips: null, value: null, provenance: [] },
      market_cap: {
        pips: null,
        value: null,
        provenance: [{ source: "price", ref: "price:2026-06-01", detail: { close: 25 } }],
      },
    });
    expect(map.revenue_mix).toBeUndefined();
    expect(map.shares_outstanding).toBeUndefined(); // the price leg alone is NOT an operator fact
    expect(map.cash_burn).toBeUndefined();
  });

  it("a pre-threading fact (no figures in detail) still reads as on file, values undefined", () => {
    const map = onFileValues({
      purity: { pips: 3, value: 77, provenance: [{ source: "10-k-segment", ref: "K", detail: {} }] },
      runway: { pips: 4, value: 60, provenance: [{ source: "10-q", ref: "Q", detail: {} }] },
      market_cap: { pips: null, value: null, provenance: [] },
    });
    expect(map.revenue_mix?.mix_pct).toBe(77); // the figure's own value backstops purity
    expect(map.cash_burn).toEqual({ cash_usd: undefined, quarterly_burn_usd: undefined, note: undefined });
  });
});

describe("stale-shares age (the ENDV finding — display-only)", () => {
  const capWith = (shares_asof?: string) => ({
    market_cap: {
      pips: null,
      value: 1e6,
      provenance: [
        { source: "price", ref: "price:2026-07-01", detail: { close: 10 } },
        { source: "10-q-cover", ref: "Q", detail: shares_asof ? { shares: 1e6, shares_asof } : { shares: 1e6 } },
      ],
    } as never,
  });

  it("sharesAsof reads the cover date off the shares provenance (not the price leg)", () => {
    expect(sharesAsof(capWith("2023-12-28"))).toBe("2023-12-28");
    expect(sharesAsof(capWith(undefined))).toBeUndefined(); // pre-threading fact: no date
  });

  it("flags a >6-month-old count with its rounded age, stays silent for a current one", () => {
    // ENDV: a 2023 cover against a 2026 as-of → loudly stale
    expect(staleSharesMonths("2023-12-28", "2026-07-17")).toBe(31);
    // a current Q1 cover (~2.6 months) → null (honest loudness: the common case shows nothing)
    expect(staleSharesMonths("2026-04-29", "2026-07-17")).toBeNull();
    // ~5 months old is still under the ~6-month threshold → quiet
    expect(staleSharesMonths("2026-02-20", "2026-07-17")).toBeNull();
    // ~6.5 months old is past it → lights (a company on schedule files a 10-Q every quarter)
    expect(staleSharesMonths("2026-01-01", "2026-07-17")).toBe(6);
  });

  it("is null (never throws) on a missing or unparseable date", () => {
    expect(staleSharesMonths(undefined, "2026-07-17")).toBeNull();
    expect(staleSharesMonths("not-a-date", "2026-07-17")).toBeNull();
  });
});

describe("the stale-shares badge by source (V2 W5e: an annual figure has a 400-day cap)", () => {
  const capFrom = (source: string, shares_asof: string) => ({
    market_cap: {
      pips: null,
      value: 1e6,
      provenance: [
        { source: "price", ref: "p", detail: { close: 10 } },
        { source, ref: "Q", detail: { shares: 1e6, shares_asof } },
      ],
    } as never,
  });

  it("sharesSource reads the count's source off the shares provenance, not the price leg", () => {
    expect(sharesSource(capFrom("annual-cover", "2026-03-31"))).toBe("annual-cover");
    expect(sharesSource({ market_cap: { pips: null, value: null, provenance: [] } as never })).toBeUndefined();
  });

  it("an annual-cover count is quiet up to 400 days, then lights like any old count", () => {
    expect(staleSharesMonths("2026-03-31", "2026-11-14", "annual-cover")).toBeNull(); // 228 days
    expect(staleSharesMonths("2025-10-10", "2026-11-14", "annual-cover")).toBeNull(); // 400 days: at the cap
    expect(staleSharesMonths("2025-10-09", "2026-11-14", "annual-cover")).toBe(13); // 401 days: over it
  });

  it("a quarterly count keeps the six-month rule whatever its age under 400 days", () => {
    expect(staleSharesMonths("2026-03-31", "2026-11-14", "10-q-cover")).toBe(7);
    expect(staleSharesMonths("2026-03-31", "2026-11-14")).toBe(7); // no source: unchanged
  });

  it("annualSharesTitle carries the cover date, only for an annual count inside the cap", () => {
    expect(annualSharesTitle(capFrom("annual-cover", "2026-03-31"), "2026-11-14")).toBe(
      "annual figure, as of Mar 31, 2026",
    );
    expect(annualSharesTitle(capFrom("annual-cover", "2025-01-31"), "2026-11-14")).toBeNull(); // over the cap: the badge speaks
    expect(annualSharesTitle(capFrom("10-q-cover", "2026-09-30"), "2026-11-14")).toBeNull();
  });
});
