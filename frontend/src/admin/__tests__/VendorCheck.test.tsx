import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { components } from "../../api/types.gen";
import { GapBadge, VendorDisagrees, VendorEvidence } from "../VendorCheck";

// Massive.com's reference for a share count on the steward's screens: the fold's wording in every state, the gap
// badge only on a count shown that differs (WB#3), and the "Massive.com disagrees" card over a mocked read: its
// rows, its empty state and its never-read state. Every fixture is typed by the GENERATED API types, so a field the
// API does not send cannot be faked here.

type Check = components["schemas"]["VendorShareCheckOut"];
type Comparison = components["schemas"]["VendorComparisonOut"];
type Disagrees = components["schemas"]["VendorDisagreesOut"];
type FilingSearch = components["schemas"]["VendorFilingSearchOut"];

const h = vi.hoisted(() => ({
  q: { data: undefined, isError: false, error: null, isPlaceholderData: false } as Record<string, unknown>,
  calls: [] as { offset: number; limit: number }[],
}));

vi.mock("../../api/hooks", () => ({
  useVendorDisagrees: (offset: number, limit: number) => {
    h.calls.push({ offset, limit });
    return h.q;
  },
}));

const ID = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`;

const cmp = (outcome: Comparison["outcome"], over: Partial<Comparison> = {}): Comparison => ({
  outcome,
  stored_shares: null,
  shares_per_ads: null,
  split_factor: null,
  stored_in_vendor_units: null,
  gap_pct: null,
  kind: null,
  reason: null,
  ...over,
});

/** A compared count with NO conversion: the count compared is the count as stored (factor 1, not an ADS). */
const plain = (outcome: "agrees" | "differs", stored: number, gap_pct: number): Comparison =>
  cmp(outcome, { stored_shares: stored, split_factor: 1, stored_in_vendor_units: stored, gap_pct });

const check = (over: Partial<Check> = {}): Check => ({
  vendor: "Massive.com",
  symbol: "PCG",
  read_on: "2026-12-05",
  listed: true,
  type: "CS",
  active: true,
  weighted_shares: 2202429703,
  threshold_pct: 1,
  shown: plain("differs", 2680110496, 21.688762774580423),
  candidate: null,
  ...over,
});

const NO_DATE = "Massive.com gives no date for its count, so it may be older or newer than ours.";
const lines = () => screen.queryAllByTestId("vendor-line").map((n) => n.textContent);
const reading = () => screen.getByTestId("vendor-reading").textContent;

describe("VendorEvidence: the fold and its wording, no conversion (the signed-off short wording)", () => {
  it("is titled, closed by default, and opens to quiet lines", async () => {
    render(<VendorEvidence v={check()} />);
    const fold = screen.getByTestId("adm-evidence") as HTMLDetailsElement;
    expect(within(fold).getByText("Evidence · Massive.com's reference")).toBeTruthy();
    expect(fold.open).toBe(false);
    await userEvent.click(within(fold).getByText("Evidence · Massive.com's reference"));
    expect(fold.open).toBe(true);
    for (const n of [screen.getByTestId("vendor-reading"), ...screen.getAllByTestId("vendor-line")]) {
      expect(n.className).toBe("adm-sub");
    }
  });

  it("renders nothing with no reading: never an agreement that was not computed", () => {
    const { container } = render(<VendorEvidence v={null} />);
    expect(container.textContent).toBe("");
  });

  it("the stored value differs: the count unrounded, the symbol and day read, the type code, the gap in shares", () => {
    render(<VendorEvidence v={check()} />);
    expect(reading()).toBe("Massive.com: 2,202,429,703 shares · read 2026-12-05 as PCG · CS, active");
    expect(lines()).toEqual(["Stored value is 477,680,793 higher.", NO_DATE]);
  });

  it("a stored value below the vendor's says lower", () => {
    render(<VendorEvidence v={check({ shown: plain("differs", 2000000000, -9.1912) })} />);
    expect(lines()[0]).toBe("Stored value is 202,429,703 lower.");
  });

  it("the candidate agrees and the value shown differs: the count in parentheses is the count on the page", () => {
    render(
      <VendorEvidence
        v={check({
          symbol: "OVID",
          weighted_shares: 50173642,
          shown: plain("differs", 49045623, -2.2482),
          candidate: plain("agrees", 50173642, 0),
        })}
      />,
    );
    expect(lines()).toEqual([
      "Equals the candidate.",
      "Differs from the value shown today (49,045,623) by 2.2%.",
      NO_DATE,
    ]);
  });

  it("agreement inside the threshold is quiet text, and a candidate that differs says by how much", () => {
    render(
      <VendorEvidence
        v={check({ shown: plain("agrees", 2209000000, 0.2983), candidate: plain("differs", 2500000000, 13.511) })}
      />,
    );
    expect(lines()).toEqual(["Differs from the candidate by 13.5%.", "Within 1% of the value shown today.", NO_DATE]);
  });

  it("equal counts", () => {
    render(<VendorEvidence v={check({ shown: plain("agrees", 2202429703, 0) })} />);
    expect(lines()).toEqual(["Equals the value shown today."]);
  });

  it("not comparable: the backend's reason, never an agreement", () => {
    render(
      <VendorEvidence
        v={check({
          shown: cmp("not_comparable", { kind: "unread", reason: "the ADS ratio was not read from the filing." }),
        })}
      />,
    );
    expect(lines()).toEqual(["Not compared: the ADS ratio was not read from the filing."]);
    expect(screen.getByTestId("vendor-evidence").textContent).not.toMatch(/Equals|Within|agree/i);
  });

  it("a reading taken before a split or ratio change: the backend's reason through the same line", () => {
    const reason =
      "a split or ADS ratio change took effect on or after the day this reading was taken; it is compared again " +
      "after the next read";
    render(
      <VendorEvidence v={check({ shown: cmp("not_comparable", { kind: "reading_predates_change", reason }) })} />,
    );
    expect(lines()).toEqual([`Not compared: ${reason}.`]);
    expect(screen.queryByTestId("vendor-gap")).toBeNull();
  });

  it("no value shown and a candidate waiting: only the candidate is spoken of", () => {
    render(
      <VendorEvidence
        v={check({
          shown: cmp("not_comparable", { kind: "no_stored_count", reason: "there is no share count to compare" }),
          candidate: plain("agrees", 2202429703, 0),
        })}
      />,
    );
    expect(lines()).toEqual(["Equals the candidate."]);
  });

  it("no count: the symbol listed with its type, and no comparison line", () => {
    render(
      <VendorEvidence
        v={check({
          symbol: "ATEYY",
          type: "ADRC",
          weighted_shares: null,
          shown: cmp("no_reading", { kind: "no_count", reason: "the vendor lists the symbol and states no share count" }),
        })}
      />,
    );
    expect(reading()).toBe("Massive.com lists ATEYY (ADRC, active) with no share count · read 2026-12-05");
    expect(lines()).toEqual([]);
  });

  it("not listed", () => {
    render(
      <VendorEvidence
        v={check({
          symbol: "TMRC",
          listed: false,
          type: null,
          active: null,
          weighted_shares: null,
          shown: cmp("no_reading", { kind: "not_listed", reason: "the vendor does not list the symbol" }),
        })}
      />,
    );
    expect(reading()).toBe("Massive.com lists no ticker TMRC · read 2026-12-05");
    expect(lines()).toEqual([]);
  });
});

describe("VendorEvidence: a converted count is shown as converted, never as the value on the page", () => {
  const ads = (outcome: "agrees" | "differs", stored: number, ratio: number, gap_pct: number): Comparison =>
    cmp(outcome, {
      stored_shares: stored,
      shares_per_ads: ratio,
      split_factor: 1,
      stored_in_vendor_units: stored / ratio,
      gap_pct,
    });

  it("ADS units that agree: both conversions said, and what was compared", () => {
    render(
      <VendorEvidence
        v={check({ symbol: "API", type: "ADRC", weighted_shares: 84549786, shown: ads("agrees", 338199144, 4, 0) })}
      />,
    );
    expect(reading()).toBe("Massive.com: 84,549,786 in ADS units · read 2026-12-05 as API · ADRC, active");
    expect(lines()).toEqual([
      "At 4 shares per ADS that is 338,199,144 ordinary shares.",
      "Value shown today: 338,199,144 ordinary shares. Divided by 4 shares per ADS, that is 84,549,786 in ADS units.",
      "Converted, the value shown today equals Massive.com's count.",
    ]);
  });

  it("an ADS ratio with a candidate waiting: 519,018,730 is never called the value shown", () => {
    render(
      <VendorEvidence
        v={check({
          symbol: "FMS",
          type: "ADRC",
          weighted_shares: 500000000,
          shown: ads("differs", 259509365, 0.5, 3.803746),
          candidate: plain("agrees", 500000000, 0),
        })}
      />,
    );
    expect(lines()).toEqual([
      "At 0.5 shares per ADS that is 250,000,000 ordinary shares.",
      "Equals the candidate.",
      "Value shown today: 259,509,365 ordinary shares. Divided by 0.5 shares per ADS, that is 519,018,730 in ADS units.",
      "Converted, the value shown today is 19,018,730 higher than Massive.com's count (3.8%).",
      NO_DATE,
    ]);
    expect(screen.getByTestId("vendor-evidence").textContent).not.toContain("the value shown today (519,018,730)");
  });

  const split = (outcome: "agrees" | "differs", gap_pct: number): Comparison =>
    cmp(outcome, { stored_shares: 100000000, split_factor: 0.1, stored_in_vendor_units: 1000000000, gap_pct });

  it("a split-scaled count that differs: the stored count, the factor and the result, then the converted gap", () => {
    render(<VendorEvidence v={check({ symbol: "SPL", weighted_shares: 990000000, shown: split("differs", 1.010101) })} />);
    expect(reading()).toBe("Massive.com: 990,000,000 shares · read 2026-12-05 as SPL · CS, active");
    expect(lines()).toEqual([
      "Value shown today: 100,000,000 shares as filed. Multiplied by 10 for the splits listed since, that is " +
        "1,000,000,000 on today's share basis.",
      "Converted, the value shown today is 10,000,000 higher than Massive.com's count (1.01%).",
      NO_DATE,
    ]);
    expect(screen.getByTestId("vendor-evidence").textContent).not.toContain("Stored value is");
  });

  it("a split-scaled count that equals: says what was compared, never a bare Equals beside 100,000,000", () => {
    render(<VendorEvidence v={check({ symbol: "SPL", weighted_shares: 1000000000, shown: split("agrees", 0) })} />);
    expect(lines()).toEqual([
      "Value shown today: 100,000,000 shares as filed. Multiplied by 10 for the splits listed since, that is " +
        "1,000,000,000 on today's share basis.",
      "Converted, the value shown today equals Massive.com's count.",
    ]);
  });

  it("a reverse split divides, and within the threshold says so of the converted count", () => {
    render(
      <VendorEvidence
        v={check({
          weighted_shares: 2202429703,
          shown: cmp("agrees", {
            stored_shares: 22090000000,
            split_factor: 10,
            stored_in_vendor_units: 2209000000,
            gap_pct: 0.2983,
          }),
        })}
      />,
    );
    expect(lines()).toEqual([
      "Value shown today: 22,090,000,000 shares as filed. Divided by 10 for the splits listed since, that is " +
        "2,209,000,000 on today's share basis.",
      "Converted, the value shown today is within 1% of Massive.com's count.",
    ]);
  });

  it("an ADS ratio and a split together: both factors in one line", () => {
    render(
      <VendorEvidence
        v={check({
          symbol: "FMS",
          type: "ADRC",
          weighted_shares: 519018730,
          shown: cmp("agrees", {
            stored_shares: 2595093650,
            shares_per_ads: 0.5,
            split_factor: 10,
            stored_in_vendor_units: 519018730,
            gap_pct: 0,
          }),
        })}
      />,
    );
    expect(lines()).toEqual([
      "At 0.5 shares per ADS that is 259,509,365 ordinary shares on today's share basis.",
      "Value shown today: 2,595,093,650 ordinary shares as filed. Divided by 10 for the splits listed since and " +
        "divided by 0.5 shares per ADS, that is 519,018,730 in ADS units on today's share basis.",
      "Converted, the value shown today equals Massive.com's count.",
    ]);
  });

  it("a converted candidate is labeled as the candidate, converted", () => {
    render(
      <VendorEvidence
        v={check({
          weighted_shares: 990000000,
          shown: cmp("not_comparable", { kind: "no_stored_count", reason: "there is no share count to compare" }),
          candidate: split("differs", 1.010101),
        })}
      />,
    );
    expect(lines()).toEqual([
      "Candidate: 100,000,000 shares as filed. Multiplied by 10 for the splits listed since, that is 1,000,000,000 " +
        "on today's share basis.",
      "Converted, the candidate is 10,000,000 higher than Massive.com's count (1.01%).",
      NO_DATE,
    ]);
  });
});

describe("VendorEvidence: small truths", () => {
  it("an ADR whose ratio was not applied: the count is not called shares", () => {
    render(
      <VendorEvidence
        v={check({
          symbol: "ZZUR",
          type: "ADRC",
          weighted_shares: 84549786,
          shown: cmp("not_comparable", { kind: "unread", reason: "the ADS ratio is unread" }),
        })}
      />,
    );
    expect(reading()).toBe(
      "Massive.com: 84,549,786 (an ADR: this may be in ADS units, not shares) · read 2026-12-05 as ZZUR · ADRC, active",
    );
  });

  it("a gap that differs never prints as the threshold or as zero", () => {
    const { rerender } = render(
      <VendorEvidence
        v={check({ shown: plain("differs", 2225000000, 1.0248), candidate: plain("differs", 2224500000, 1.0021) })}
      />,
    );
    expect(lines().slice(0, 2)).toEqual([
      "Differs from the candidate by 1.002%.",
      "Differs from the value shown today (2,225,000,000) by 1.02%.",
    ]);
    rerender(<GapBadge v={check({ shown: plain("differs", 2225000000, 1.0248) })} />);
    expect(screen.getByTestId("vendor-gap").textContent).toBe("1.02% above Massive.com");
    // a zero threshold: any gap differs, however small
    rerender(<GapBadge v={check({ threshold_pct: 0, shown: plain("differs", 2202429800, 0.0000044) })} />);
    expect(screen.getByTestId("vendor-gap").textContent).toBe("0.000004% above Massive.com");
  });
});

describe("VendorEvidence: the filings Massive.com's number appears in", () => {
  const DOC = "https://www.sec.gov/Archives/edgar/data/12345/000001234526000123/ex99-1.htm";
  const search = (over: Partial<FilingSearch> = {}): FilingSearch => ({
    searched_text: "45,278,499",
    status: "found",
    reason: null,
    total_hits: 2,
    searched_on: "2026-12-06",
    hits: [
      { form: "6-K", filed: "2026-09-16", accession: "0000012345-26-000123", url: DOC },
      { form: "20-F", filed: "2026-03-30", accession: "0000012345-26-000050", url: DOC.replace("ex99-1", "f20f") },
    ],
    ...over,
  });
  const filings = () => screen.queryByTestId("vendor-filings");
  const links = () => screen.queryAllByTestId("vendor-filing") as HTMLAnchorElement[];

  it("shows nothing when the number was never searched", () => {
    render(<VendorEvidence v={check()} />);
    expect(filings()).toBeNull();
    render(<VendorEvidence v={check({ filing_search: null })} />);
    expect(filings()).toBeNull();
  });

  it("found: says the number appears in each filing, as links, after the comparison lines", () => {
    render(<VendorEvidence v={check({ filing_search: search() })} />);
    const block = filings() as HTMLElement;
    expect(block.textContent).toBe(
      "Massive.com's number 45,278,499 appears in: 6-K filed 2026-09-16 · 20-F filed 2026-03-30",
    );
    expect(links().map((a) => [a.textContent, a.getAttribute("href"), a.target, a.rel])).toEqual([
      ["6-K filed 2026-09-16", DOC, "_blank", "noopener noreferrer"],
      ["20-F filed 2026-03-30", DOC.replace("ex99-1", "f20f"), "_blank", "noopener noreferrer"],
    ]);
    // quiet text like every other line of the fold, after them, and no badge of its own (WB#3)
    expect(block.className).toBe("adm-sub");
    expect(block.querySelector(".adm-badge")).toBeNull();
    const fold = screen.getByTestId("adm-evidence");
    const order = Array.from(fold.querySelectorAll("[data-testid]")).map((n) => n.getAttribute("data-testid"));
    expect(order.indexOf("vendor-filings")).toBeGreaterThan(order.lastIndexOf("vendor-line"));
    // a number in a filing is never called a share count
    expect(block.textContent).not.toMatch(/share count|shares/i);
  });

  it("more hits than are listed: says how many more", () => {
    render(<VendorEvidence v={check({ filing_search: search({ total_hits: 1207 }) })} />);
    expect(filings()?.textContent).toMatch(/20-F filed 2026-03-30 and 1,205 more$/);
  });

  it("a hit with no form, no filing day or no usable link still reads true", () => {
    const hits: FilingSearch["hits"] = [
      { form: null, filed: "2026-09-16", accession: "a", url: DOC },
      { form: "8-K", filed: null, accession: "b", url: null },
      { form: "S-1", filed: "2026-01-02", accession: "c", url: "javascript:alert(1)" },
    ];
    render(<VendorEvidence v={check({ filing_search: search({ hits, total_hits: 3 }) })} />);
    expect(filings()?.textContent).toBe(
      "Massive.com's number 45,278,499 appears in: A filing filed 2026-09-16 · 8-K · S-1 filed 2026-01-02",
    );
    expect(links().map((a) => a.textContent)).toEqual(["A filing filed 2026-09-16"]); // only a safe URL is a link
  });

  it("not found", () => {
    render(<VendorEvidence v={check({ filing_search: search({ status: "not_found", total_hits: 0, hits: [] }) })} />);
    expect(filings()?.textContent).toBe("Massive.com's number was not found in the company's SEC filings.");
    expect(links()).toEqual([]);
  });

  it("not searched: the reason", () => {
    const reason = "the count is under 100,000, too short to be distinctive";
    render(
      <VendorEvidence
        v={check({ filing_search: search({ status: "not_searched", reason, total_hits: null, hits: [] }) })}
      />,
    );
    expect(filings()?.textContent).toBe(
      `Massive.com's number was not searched for in the company's SEC filings: ${reason}.`,
    );
  });

  it("adds no badge to the row: the gap badge is the count's, with or without a search", () => {
    const { container } = render(<GapBadge v={check({ filing_search: search() })} />);
    expect(container.querySelectorAll(".adm-badge").length).toBe(1);
    expect(container.textContent).toBe("21.7% above Massive.com");
  });
});

describe("GapBadge: only on a count shown that differs (WB#3)", () => {
  it("above and below, one decimal", () => {
    const { rerender } = render(<GapBadge v={check()} />);
    expect(screen.getByTestId("vendor-gap").textContent).toBe("21.7% above Massive.com");
    rerender(<GapBadge v={check({ shown: plain("differs", 2130870000, -3.249) })} />);
    expect(screen.getByTestId("vendor-gap").textContent).toBe("3.2% below Massive.com");
  });

  it("is about the value shown, and says so in its title and accessible name, without growing", () => {
    const { rerender } = render(<GapBadge v={check({ candidate: plain("agrees", 2202429703, 0) })} />);
    const badge = screen.getByTestId("vendor-gap");
    expect(badge.textContent).toBe("21.7% above Massive.com");
    const full = "The value shown today is 21.7% above Massive.com's count. This is not about the candidate that waits.";
    expect(badge.getAttribute("title")).toBe(full);
    expect(badge.getAttribute("aria-label")).toBe(full);
    rerender(
      <GapBadge
        v={check({
          weighted_shares: 990000000,
          shown: cmp("differs", {
            stored_shares: 100000000,
            split_factor: 0.1,
            stored_in_vendor_units: 1000000000,
            gap_pct: 1.010101,
          }),
        })}
      />,
    );
    expect(screen.getByTestId("vendor-gap").getAttribute("title")).toBe(
      "The value shown today, converted to Massive.com's units, is 1.01% above Massive.com's count.",
    );
  });

  it.each<[string, Check | null]>([
    ["agrees", check({ shown: plain("agrees", 2202429703, 0) })],
    ["not comparable", check({ shown: cmp("not_comparable", { kind: "unread", reason: "x" }) })],
    ["no count", check({ weighted_shares: null, shown: cmp("no_reading", { kind: "no_count" }) })],
    [
      "the candidate differs but the value shown agrees",
      check({ shown: plain("agrees", 2202429703, 0), candidate: plain("differs", 2202429, -99.9) }),
    ],
    ["no reading", null],
  ])("no badge when %s", (_name, v) => {
    render(<GapBadge v={v} />);
    expect(screen.queryByTestId("vendor-gap")).toBeNull();
  });
});

const body = (over: Partial<Disagrees> = {}): Disagrees => ({
  items: [],
  total: 0,
  shown: 0,
  agrees: 0,
  differs: 0,
  not_comparable: 0,
  no_vendor_count: 0,
  never_read: 0,
  oldest_read_on: null,
  newest_read_on: null,
  threshold_pct: 1,
  market_day: "2026-12-06",
  ...over,
});

function serve(data: Disagrees | undefined, over: Record<string, unknown> = {}) {
  h.q = { data, isError: false, error: null, isPlaceholderData: false, ...over };
}

function Where() {
  const loc = useLocation();
  return <span data-testid="where">{loc.pathname + loc.search}</span>;
}

function renderCard() {
  render(
    <MemoryRouter initialEntries={["/admin/facts-flags"]}>
      <VendorDisagrees />
      <Where />
    </MemoryRouter>,
  );
}

describe("VendorDisagrees: the card", () => {
  beforeEach(() => {
    h.calls = [];
  });

  it("lists what differs with the gap as a badge, the fold, and the header numbers", async () => {
    serve(
      body({
        items: [
          {
            security_id: ID(1),
            ticker: "LOW",
            name: "Low Corp",
            vendor_check: check({ symbol: "LOW", shown: plain("differs", 50000000, -50), weighted_shares: 100000000 }),
          },
          { security_id: ID(2), ticker: "PCG", name: "PG&E Corp", vendor_check: check() },
        ],
        total: 2,
        shown: 1650,
        agrees: 1400,
        differs: 2,
        not_comparable: 30,
        no_vendor_count: 18,
        never_read: 200,
        oldest_read_on: "2026-11-29",
        newest_read_on: "2026-12-05",
      }),
    );
    renderCard();
    expect(screen.getByTestId("vd-summary").textContent).toBe(
      "2 values Massive.com disagrees with — the stored share count differs by more than 1%",
    );
    expect(screen.getByTestId("vd-header").textContent).toContain(
      "1,650 share counts shown · 1,400 agree · 2 differ · 30 not compared · 18 with no Massive.com count · " +
        "200 never read · read 2026-11-29 to 2026-12-05",
    );
    const rows = screen.getAllByTestId("vd-row");
    expect(rows.map((r) => within(r).getByTestId("vendor-gap").textContent)).toEqual([
      "50.0% below Massive.com",
      "21.7% above Massive.com",
    ]);
    expect(within(rows[1]).getByText("Evidence · Massive.com's reference")).toBeTruthy();
    // the links open the company page; a row click opens the side panel on it (where Fix lives)
    expect(within(rows[1]).getByText("PCG").getAttribute("href")).toContain(`/admin/facts/${ID(2)}`);
    await userEvent.click(within(rows[1]).getByText("PG&E Corp"));
    expect(screen.getByTestId("where").textContent).toContain(`company=${ID(2)}`);
    expect(screen.getByTestId("where").textContent).toContain("from=vd");
    expect(h.calls[0]).toEqual({ offset: 0, limit: 25 });
  });

  it("opening a row's fold does not open the side panel", async () => {
    serve(body({ items: [{ security_id: ID(2), ticker: "PCG", name: "PG&E Corp", vendor_check: check() }], total: 1, shown: 1, differs: 1 }));
    renderCard();
    await userEvent.click(screen.getByText("Evidence · Massive.com's reference"));
    expect((screen.getByTestId("adm-evidence") as HTMLDetailsElement).open).toBe(true);
    expect(screen.getByTestId("where").textContent).toBe("/admin/facts-flags");
  });

  it("one value is singular", () => {
    serve(body({ items: [{ security_id: ID(2), ticker: "PCG", name: null, vendor_check: check() }], total: 1, shown: 1, differs: 1 }));
    renderCard();
    expect(screen.getByTestId("vd-summary").textContent).toMatch(/^1 value Massive\.com disagrees with/);
  });

  it("zero differing, every count compared: only then does it say none differs", () => {
    serve(body({ shown: 40, agrees: 40, oldest_read_on: "2026-12-05", newest_read_on: "2026-12-05" }));
    renderCard();
    expect(screen.getByTestId("vd-summary").textContent).toBe(
      "None of the 40 share counts shown differs from Massive.com by more than 1%",
    );
    expect(screen.getByTestId("vd-header").textContent).toContain("40 share counts shown · 40 agree · 0 differ");
    expect(screen.queryByTestId("vd-list")).toBeNull();
    expect(screen.queryByTestId("vendor-gap")).toBeNull();
    expect(screen.getByTestId("sf-section-vendor").querySelector(".adm-loud")).toBeNull();
  });

  it("zero differing, partial coverage: the headline says how many were compared and how many were not checked", () => {
    serve(
      body({
        shown: 1620,
        agrees: 20,
        never_read: 1570,
        no_vendor_count: 12,
        not_comparable: 18,
        oldest_read_on: "2026-12-05",
        newest_read_on: "2026-12-05",
      }),
    );
    renderCard();
    const headline = screen.getByTestId("vd-summary").textContent;
    expect(headline).toBe(
      "20 of the 1,620 share counts shown were compared and are within 1% of Massive.com's; 1,600 were not checked " +
        "(1,570 never read, 12 with no Massive.com count, 18 not compared)",
    );
    expect(headline).not.toMatch(/^No |None /);
  });

  it("zero differing, only uncomparable readings: nothing is said to agree", () => {
    serve(
      body({
        shown: 30,
        no_vendor_count: 12,
        not_comparable: 18,
        oldest_read_on: "2026-12-05",
        newest_read_on: "2026-12-05",
      }),
    );
    renderCard();
    const headline = screen.getByTestId("vd-summary").textContent;
    expect(headline).toBe(
      "None of the 30 share counts shown could be compared with Massive.com: 30 were not checked " +
        "(12 with no Massive.com count, 18 not compared)",
    );
    expect(headline).not.toMatch(/differs|within/);
  });

  it("never read: one quiet line, never zero disagreements as if checked", () => {
    serve(body({ shown: 1650, never_read: 1650 }));
    renderCard();
    const line = screen.getByTestId("vd-never-read");
    expect(line.textContent).toBe(
      "No Massive.com share count has been read yet, so no stored share count has been checked against it.",
    );
    expect(line.className).toContain("adm-quiet");
    expect(screen.queryByTestId("vd-summary")).toBeNull();
    expect(screen.queryByTestId("vd-header")).toBeNull();
    expect(screen.getByTestId("sf-section-vendor").textContent).not.toMatch(/differs|0 values/);
  });

  it("renders no card while its read is out, and the read's own error when it fails", () => {
    serve(undefined);
    renderCard();
    expect(screen.queryByTestId("sf-section-vendor")).toBeNull();
  });

  it("shows the read's error", () => {
    serve(undefined, { isError: true, error: { detail: "Steward only." } });
    renderCard();
    expect(screen.getByTestId("vd-error")).toBeTruthy();
  });
});
