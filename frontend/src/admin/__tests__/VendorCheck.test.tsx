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
  stored_in_vendor_units: null,
  gap_pct: null,
  shares_per_ads: null,
  kind: null,
  reason: null,
  ...over,
});

const check = (over: Partial<Check> = {}): Check => ({
  vendor: "Massive.com",
  symbol: "PCG",
  read_on: "2026-12-05",
  listed: true,
  type: "CS",
  active: true,
  weighted_shares: 2202429703,
  threshold_pct: 1,
  shown: cmp("differs", { stored_in_vendor_units: 2680110496, gap_pct: 21.688762774580423 }),
  candidate: null,
  ...over,
});

const lines = () => screen.queryAllByTestId("vendor-line").map((n) => n.textContent);
const reading = () => screen.getByTestId("vendor-reading").textContent;

describe("VendorEvidence: the fold and its wording", () => {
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
    expect(lines()).toEqual([
      "Stored value is 477,680,793 higher.",
      "Massive.com gives no date for its count, so it may be older or newer than ours.",
    ]);
  });

  it("a stored value below the vendor's says lower", () => {
    render(
      <VendorEvidence
        v={check({ shown: cmp("differs", { stored_in_vendor_units: 2000000000, gap_pct: -9.1912 }) })}
      />,
    );
    expect(lines()[0]).toBe("Stored value is 202,429,703 lower.");
  });

  it("ADS units: says so and converts at the stored ratio", () => {
    render(
      <VendorEvidence
        v={check({
          symbol: "API",
          type: "ADRC",
          weighted_shares: 84549786,
          shown: cmp("agrees", { stored_in_vendor_units: 84549786, gap_pct: 0, shares_per_ads: 4 }),
        })}
      />,
    );
    expect(reading()).toBe("Massive.com: 84,549,786 in ADS units · read 2026-12-05 as API · ADRC, active");
    expect(lines()).toEqual([
      "At 4 shares per ADS that is 338,199,144 ordinary shares.",
      "Equals the value shown today.",
    ]);
  });

  it("the candidate agrees and the value shown differs", () => {
    render(
      <VendorEvidence
        v={check({
          symbol: "OVID",
          weighted_shares: 50173642,
          shown: cmp("differs", { stored_in_vendor_units: 49045623, gap_pct: -2.2482 }),
          candidate: cmp("agrees", { stored_in_vendor_units: 50173642, gap_pct: 0 }),
        })}
      />,
    );
    expect(lines()).toEqual([
      "Equals the candidate.",
      "Differs from the value shown today (49,045,623) by 2.2%.",
      "Massive.com gives no date for its count, so it may be older or newer than ours.",
    ]);
  });

  it("agreement inside the threshold is quiet text, and a candidate that differs says by how much", () => {
    render(
      <VendorEvidence
        v={check({
          shown: cmp("agrees", { stored_in_vendor_units: 2209000000, gap_pct: 0.2983 }),
          candidate: cmp("differs", { stored_in_vendor_units: 2500000000, gap_pct: 13.5110 }),
        })}
      />,
    );
    expect(lines()).toEqual([
      "Differs from the candidate by 13.5%.",
      "Within 1% of the value shown today.",
      "Massive.com gives no date for its count, so it may be older or newer than ours.",
    ]);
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

  it("no value shown and a candidate waiting: only the candidate is spoken of", () => {
    render(
      <VendorEvidence
        v={check({
          shown: cmp("not_comparable", { kind: "no_stored_count", reason: "there is no share count to compare" }),
          candidate: cmp("agrees", { stored_in_vendor_units: 2202429703, gap_pct: 0 }),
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

describe("GapBadge: only on a count shown that differs (WB#3)", () => {
  it("above and below, one decimal", () => {
    const { rerender } = render(<GapBadge v={check()} />);
    expect(screen.getByTestId("vendor-gap").textContent).toBe("21.7% above Massive.com");
    rerender(<GapBadge v={check({ shown: cmp("differs", { stored_in_vendor_units: 1, gap_pct: -3.249 }) })} />);
    expect(screen.getByTestId("vendor-gap").textContent).toBe("3.2% below Massive.com");
  });

  it.each<[string, Check | null]>([
    ["agrees", check({ shown: cmp("agrees", { stored_in_vendor_units: 2202429703, gap_pct: 0 }) })],
    ["not comparable", check({ shown: cmp("not_comparable", { kind: "unread", reason: "x" }) })],
    ["no count", check({ weighted_shares: null, shown: cmp("no_reading", { kind: "no_count" }) })],
    [
      "the candidate differs but the value shown agrees",
      check({
        shown: cmp("agrees", { stored_in_vendor_units: 2202429703, gap_pct: 0 }),
        candidate: cmp("differs", { stored_in_vendor_units: 1, gap_pct: -99.9 }),
      }),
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
          { security_id: ID(1), ticker: "LOW", name: "Low Corp", vendor_check: check({ symbol: "LOW", shown: cmp("differs", { stored_in_vendor_units: 50000000, gap_pct: -50 }), weighted_shares: 100000000 }) },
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

  it("empty with readings: says nothing differs, quietly, with what was checked", () => {
    serve(body({ shown: 40, agrees: 38, never_read: 2, oldest_read_on: "2026-12-05", newest_read_on: "2026-12-05" }));
    renderCard();
    expect(screen.getByTestId("vd-summary").textContent).toBe(
      "No stored share count differs from Massive.com by more than 1%",
    );
    expect(screen.getByTestId("vd-header").textContent).toContain("40 share counts shown · 38 agree · 0 differ");
    expect(screen.getByTestId("vd-header").textContent).toContain("2 never read · read 2026-12-05");
    expect(screen.queryByTestId("vd-list")).toBeNull();
    expect(screen.queryByTestId("vendor-gap")).toBeNull();
    expect(screen.getByTestId("sf-section-vendor").querySelector(".adm-loud")).toBeNull();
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
