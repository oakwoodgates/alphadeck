import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";

import type { components } from "../../api/types.gen";
import { ReplacedValues } from "../ReplacedValues";

// "Replaced by a newer filing": the quiet card over a mocked read. Nothing while it loads or when nothing was
// replaced; a collapsed fold with its count; opened, each row says the steward's value, the value shown now with its
// filing, and when. Fixtures are typed by the GENERATED API types.

type Replaced = components["schemas"]["ReplacedStewardValuesOut"];
type Applied = components["schemas"]["PlatformAppliedValueOut"];

const h = vi.hoisted(() => ({
  q: { data: undefined, isError: false, error: null, isPlaceholderData: false } as Record<string, unknown>,
}));

vi.mock("../../api/hooks", () => ({
  useReplacedStewardValues: () => h.q,
}));

const ID = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`;

const applied = (over: Partial<Applied>): Applied => ({
  id: ID(90),
  source: "10-q-cover",
  source_ref: null,
  valid_from: "2026-06-30",
  recorded_at: "2026-07-01T00:00:00Z",
  ratified_by: "auto",
  vouched: null,
  note: null,
  pace: null,
  shares: null,
  ads_ratio: null,
  ads_ratio_status: null,
  ads_ratio_changes_on: null,
  ads_ratio_read_on: null,
  count_basis_date: null,
  filing_accession: null,
  filing_accepted: null,
  cash_usd: null,
  quarterly_burn_usd: null,
  currency: null,
  investments_usd: null,
  ...over,
});

const FILING = "https://www.sec.gov/Archives/edgar/data/7/0003-q3.htm";

const body = (over: Partial<Replaced> = {}): Replaced => ({
  items: [
    {
      security_id: ID(1),
      ticker: "DEVCO",
      name: "Dev Co",
      fact_type: "shares_outstanding",
      steward: applied({ shares: 30_000_000, ratified_by: "s@x.test" }),
      machine: applied({
        shares: 31_000_000,
        valid_from: "2026-09-30",
        recorded_at: "2026-11-14T03:00:00Z",
        source_ref: FILING,
      }),
    },
  ],
  total: 1,
  market_day: "2026-12-17",
  ...over,
});

function renderCard(data: Replaced | undefined, over: Record<string, unknown> = {}) {
  h.q = { data, isError: false, error: null, isPlaceholderData: false, ...over };
  return render(
    <MemoryRouter initialEntries={["/admin/facts-flags"]}>
      <ReplacedValues />
    </MemoryRouter>,
  );
}

describe("ReplacedValues: the quiet card", () => {
  it("renders nothing while it loads or when nothing was replaced", () => {
    const { container, unmount } = renderCard(undefined);
    expect(container.textContent).toBe("");
    unmount();
    expect(renderCard(body({ items: [], total: 0 })).container.textContent).toBe("");
  });

  it("is a collapsed quiet fold that opens to the steward's value, the value now shown and its filing", async () => {
    renderCard(body());
    const card = screen.getByTestId("sf-section-replaced");
    expect(card.className).toContain("adm-quiet");
    expect(card.querySelector(".adm-loud, .adm-badge")).toBeNull();
    const toggle = screen.getByTestId("rv-toggle");
    expect(toggle.textContent).toBe("1 value you set was replaced by a newer filing: show");
    expect(screen.queryByTestId("rv-list")).toBeNull();
    await userEvent.click(toggle);
    const row = screen.getByTestId("rv-row");
    expect(within(row).getByTestId("rv-type").textContent).toBe("Share count");
    expect(within(row).getByTestId("rv-was").textContent).toBe("30,000,000 shares as of 2026-06-30, by s@x.test");
    expect(within(row).getByTestId("rv-now").textContent).toContain("31,000,000 shares as of 2026-09-30");
    expect(within(row).getByTestId("rv-filing").getAttribute("href")).toBe(FILING);
    expect(within(row).getByTestId("rv-when").textContent).toBe("replaced 2026-11-14");
    expect(screen.getByTestId("rv-rule").textContent).toContain("only a pin holds it");
  });

  it("shows a failed read as an error", () => {
    renderCard(undefined, { isError: true, error: { detail: "boom" } });
    expect(screen.getByTestId("rv-error")).toBeTruthy();
  });
});
