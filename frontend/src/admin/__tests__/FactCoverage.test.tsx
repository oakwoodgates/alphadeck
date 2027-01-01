import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation, useNavigationType } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { PlatformCoverageItemOut, PlatformCoverageOut, PlatformCoverageValueOut } from "../../api/hooks";
import { FactCoverage, coverageWords, restsOnWords } from "../FactCoverage";

// Fact Coverage over a mocked coverage read, typed against the generated wire shape (PlatformCoverageOut, the object
// GET /admin/platform-values/coverage returns in backend/tests/app/test_admin_platform_values_coverage_api.py). The
// gates: closed until opened, so nothing is read before it is asked for; the totals line states how many companies
// the counts rest on; a state pill filters on the server and one more click takes the filter off (WB#1); a column
// header sorts on the server; every row links to the company page; nothing is loud (#7) and nothing writes.

interface Call {
  offset: number;
  state: string | null;
  value: string;
  sort: string;
  order: string | null;
  limit: number;
}

const h = vi.hoisted(() => ({
  calls: [] as Call[],
  page: (() => ({ data: undefined, isError: false, error: null })) as (c: Call) => Record<string, unknown>,
  recent: [] as { securityId: string; at: number }[],
}));

vi.mock("../../api/hooks", () => ({
  PLATFORM_COVERAGE_PAGE: 50,
  useRecentCompanyWrites: () => h.recent,
  usePlatformCoverage: (
    offset: number,
    state: string | null = null,
    value = "any",
    sort = "cards",
    order: string | null = null,
    _enabled = true,
    limit = 50,
  ) => {
    const c = { offset, state, value, sort, order, limit };
    h.calls.push(c);
    return h.page(c);
  },
}));

const value = (over: Partial<PlatformCoverageValueOut>): PlatformCoverageValueOut => ({
  state: "no_value",
  reason: null,
  pending: false,
  pinned: false,
  ratifier: null,
  ratified_by: null,
  valid_from: null,
  age_days: null,
  open_flags: 0,
  open_findings: 0,
  ...over,
});

const item = (over: Partial<PlatformCoverageItemOut>): PlatformCoverageItemOut => ({
  security_id: "00000000-0000-0000-0000-000000000001",
  ticker: "AAA",
  name: "Alpha Example Corp",
  cards: 3,
  pen_only: false,
  shares: value({
    state: "valid_from_filing",
    ratifier: "machine",
    ratified_by: "machine:xbrl-cover",
    valid_from: "2026-11-02",
    age_days: 30,
  }),
  cash_burn: value({}),
  ...over,
});

const COUNTS = {
  no_value: 1,
  from_filing: 2,
  awaiting_steward: 0,
  verified: 1,
  pending: 1,
  open_flags: 2,
  open_findings: 0,
};

const readout = (
  over: Partial<PlatformCoverageOut> = {},
): PlatformCoverageOut & { items: PlatformCoverageItemOut[] } => ({
  items: [
    item({}),
    item({
      security_id: "00000000-0000-0000-0000-000000000002",
      ticker: "BBB",
      name: "Beta Example Inc",
      cards: 1,
      pen_only: true,
      shares: value({
        state: "valid_steward",
        ratifier: "steward",
        ratified_by: "steward@example.com",
        valid_from: "2026-12-01",
        age_days: 1,
        pending: true,
        open_flags: 2,
      }),
    }),
  ],
  total: 2,
  totals: { companies: 4, pen_only: 1, shares_outstanding: COUNTS, cash_burn: { ...COUNTS, open_flags: 0 } },
  market_day: "2026-12-02",
  ...over,
});

function Where() {
  const loc = useLocation();
  const nav = useNavigationType();
  return (
    <span data-testid="where" data-nav={nav}>
      {loc.pathname + loc.search}
    </span>
  );
}

const mount = (entry = "/admin/facts-flags") =>
  render(
    <MemoryRouter initialEntries={[entry]}>
      <FactCoverage />
      <Where />
    </MemoryRouter>,
  );

const search = () => new URLSearchParams(screen.getByTestId("where").textContent?.split("?")[1] ?? "");

describe("FactCoverage (the card under Shared facts)", () => {
  beforeEach(() => {
    h.calls = [];
    h.recent = [];
    h.page = () => ({ data: readout(), isError: false, error: null });
  });

  it("is closed until opened: nothing is read before it is asked for, and hide takes it back", async () => {
    const u = userEvent.setup();
    mount();
    expect(screen.getByTestId("adm-fact-coverage")).toHaveTextContent("Nothing here is owed");
    expect(h.calls).toHaveLength(0);
    expect(screen.queryByTestId("fc-table")).toBeNull();
    await u.click(screen.getByTestId("fc-toggle"));
    expect(h.calls[0]).toEqual({ offset: 0, state: null, value: "any", sort: "cards", order: "desc", limit: 25 });
    // the open state rides the URL, replacing the entry (a view dial, not a navigation)
    expect(search().get("fc.open")).toBe("1");
    expect(screen.getByTestId("where")).toHaveAttribute("data-nav", "REPLACE");
    expect(screen.getByTestId("fc-table")).toBeInTheDocument();
    await u.click(screen.getByTestId("fc-toggle"));
    expect(screen.queryByTestId("fc-table")).toBeNull();
  });

  it("states what the counts rest on, shows the state totals, and is never loud", async () => {
    const u = userEvent.setup();
    mount();
    await u.click(screen.getByTestId("fc-toggle"));
    expect(screen.getByTestId("fc-rests-on")).toHaveTextContent(
      "Rests on 4 companies on at least one live card, 1 of them only in a Discovered pen. Ages count to 2026-12-02.",
    );
    const pills = screen.getByTestId("fc-pills-shares_outstanding");
    expect(within(pills).getByTestId("fc-pill-shares_outstanding-from_filing")).toHaveTextContent("from the filing 2");
    expect(within(pills).getByTestId("fc-pill-shares_outstanding-awaiting_steward")).toHaveTextContent(
      "awaiting you 0",
    );
    expect(screen.getByTestId("fc-pills-cash_burn")).toBeInTheDocument();
    expect(document.querySelector(".adm-loud")).toBeNull();
    expect(restsOnWords(1, 0)).toBe("1 company on at least one live card");
  });

  it("words each value with its state, who set it, its age, a waiting filing and its open flags", async () => {
    const u = userEvent.setup();
    mount();
    await u.click(screen.getByTestId("fc-toggle"));
    const rows = screen.getAllByTestId("fc-row");
    expect(rows).toHaveLength(2);
    expect(within(rows[0]).getByTestId("fc-shares")).toHaveTextContent("dated 2026-11-02, 30 days old");
    expect(within(rows[0]).getByTestId("fc-cash-burn").textContent).toBe(coverageWords(value({})));
    const second = within(rows[1]).getByTestId("fc-shares");
    expect(second).toHaveTextContent("dated 2026-12-01, 1 day old");
    expect(second).toHaveTextContent("a newer filing waits");
    expect(second).toHaveTextContent("2");
    expect(rows[1]).toHaveTextContent("pen only");
    // every row links to the company page, where the decisions are made, carrying this view to come back to
    const href = within(rows[0]).getByRole("link", { name: "AAA" }).getAttribute("href") ?? "";
    expect(href.split("?")[0]).toBe("/admin/facts/00000000-0000-0000-0000-000000000001");
    expect(new URLSearchParams(href.split("?")[1]).get("back")).toBe("/admin/facts-flags?fc.open=1");
  });

  it("counts open audit findings apart from the flags from users (0228)", () => {
    expect(coverageWords(value({ open_flags: 1, open_findings: 2 }))).toContain("1 flag from a user · 2 audit findings");
    expect(coverageWords(value({ open_findings: 1 }))).toContain("1 audit finding");
    expect(coverageWords(value({ open_findings: 1 }))).not.toContain("user");
  });

  it("a state pill filters on the server and a second click takes the filter off (WB#1)", async () => {
    const u = userEvent.setup();
    mount();
    await u.click(screen.getByTestId("fc-toggle"));
    const pill = screen.getByTestId("fc-pill-cash_burn-no_value");
    await u.click(pill);
    expect(h.calls.at(-1)).toMatchObject({ offset: 0, state: "no_value", value: "cash_burn" });
    expect(screen.getByTestId("fc-pill-cash_burn-no_value")).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByTestId("fc-filter")).toHaveTextContent("whose cash and burn is no value");
    await u.click(screen.getByTestId("fc-pill-cash_burn-no_value"));
    expect(h.calls.at(-1)).toMatchObject({ state: null, value: "any" });
    expect(screen.queryByTestId("fc-filter")).toBeNull();
  });

  it("a column header sorts on the server, and the same header again reverses it", async () => {
    const u = userEvent.setup();
    mount();
    await u.click(screen.getByTestId("fc-toggle"));
    await u.click(screen.getByRole("button", { name: "Ticker" }));
    expect(h.calls.at(-1)).toMatchObject({ sort: "ticker", order: "asc", offset: 0 });
    await u.click(screen.getByRole("button", { name: /Ticker/ }));
    expect(h.calls.at(-1)).toMatchObject({ sort: "ticker", order: "desc" });
  });

  it("pages with the shared pager: 25 to a page by default, a size picker, and the page in the URL", async () => {
    h.page = () => ({ data: readout({ total: 120 }), isError: false, error: null });
    const u = userEvent.setup();
    mount();
    await u.click(screen.getByTestId("fc-toggle"));
    expect(screen.getByRole("button", { name: "Previous page" })).toBeDisabled();
    await u.click(screen.getByRole("button", { name: "Next page" }));
    expect(h.calls.at(-1)).toMatchObject({ offset: 25, limit: 25 });
    expect(search().get("fc.page")).toBe("2");
    await u.click(screen.getByRole("button", { name: "Next page" }));
    expect(h.calls.at(-1)).toMatchObject({ offset: 50 });
    // a bigger page keeps the first row shown on screen: offset 50 at 50 a page is page 2
    await u.selectOptions(screen.getByTestId("fc-size"), "50");
    expect(h.calls.at(-1)).toMatchObject({ offset: 50, limit: 50 });
    expect(search().get("fc.page")).toBe("2");
    expect(search().get("fc.size")).toBe("50");
    await u.click(screen.getByRole("button", { name: "Previous page" }));
    expect(h.calls.at(-1)).toMatchObject({ offset: 0, limit: 50 });
    expect(search().get("fc.page")).toBeNull();
  });

  it("a link restores the exact view: open, filter, sort, page and size", () => {
    h.page = () => ({ data: readout({ total: 120 }), isError: false, error: null });
    mount(
      "/admin/facts-flags?fc.open=1&fc.value=cash_burn&fc.state=no_value&fc.sort=ticker&fc.order=desc&fc.page=2&fc.size=50",
    );
    expect(h.calls.at(-1)).toEqual({
      offset: 50,
      state: "no_value",
      value: "cash_burn",
      sort: "ticker",
      order: "desc",
      limit: 50,
    });
    expect(screen.getByTestId("fc-pill-cash_burn-no_value")).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("columnheader", { name: /Ticker/ })).toHaveAttribute("aria-sort", "descending");
  });

  it("malformed view params read as the defaults", () => {
    mount("/admin/facts-flags?fc.open=1&fc.value=cash_burn&fc.state=bogus&fc.sort=x&fc.page=-3&fc.size=7");
    expect(h.calls.at(-1)).toEqual({ offset: 0, state: null, value: "any", sort: "cards", order: "desc", limit: 25 });
  });

  it("a page that arrives empty steps back to the last page with rows", () => {
    h.page = (c) => ({
      data: readout(c.offset >= 50 ? { items: [], total: 40 } : { total: 40 }),
      isError: false,
      error: null,
    });
    mount("/admin/facts-flags?fc.open=1&fc.page=5");
    expect(h.calls.at(-1)).toMatchObject({ offset: 25 });
    expect(search().get("fc.page")).toBe("2");
  });

  it("shows the server's sentence when the read fails, and a calm line when no company is on a live card", async () => {
    h.page = () => ({ data: undefined, isError: true, error: { detail: "steward only" } });
    const u = userEvent.setup();
    const { unmount } = mount();
    await u.click(screen.getByTestId("fc-toggle"));
    expect(screen.getByTestId("fc-error")).toHaveTextContent("steward only");
    unmount();

    h.page = () => ({
      data: readout({ items: [], total: 0, totals: { companies: 0, pen_only: 0 } }),
      isError: false,
      error: null,
    });
    mount();
    await u.click(screen.getByTestId("fc-toggle"));
    expect(screen.getByTestId("fc-rests-on")).toHaveTextContent("Rests on 0 companies on at least one live card.");
    expect(screen.queryByTestId("fc-table")).toBeNull();
  });
});

describe("FactCoverage: the side panel and held rows", () => {
  const A = "00000000-0000-0000-0000-000000000001";
  const B = "00000000-0000-0000-0000-000000000002";

  beforeEach(() => {
    h.calls = [];
    h.recent = [];
    h.page = () => ({ data: readout(), isError: false, error: null });
  });

  it("a row click opens the company in the panel from Fact coverage, and ↓ steps the panel to the next row", async () => {
    const u = userEvent.setup();
    mount("/admin/facts-flags?fc.open=1");
    const rows = screen.getAllByTestId("fc-row");
    await u.click(rows[0]);
    expect(search().get("company")).toBe(A);
    expect(search().get("from")).toBe("fc");
    expect(rows[0]).toHaveAttribute("aria-selected", "true");
    rows[0].focus();
    fireEvent.keyDown(rows[0], { key: "ArrowDown" });
    expect(search().get("company")).toBe(B);
  });

  it("a company a decision takes out of a filtered view stays, grayed, until the view changes", async () => {
    const u = userEvent.setup();
    mount("/admin/facts-flags?fc.open=1&fc.value=shares_outstanding&fc.state=awaiting_steward");
    await u.click(screen.getAllByTestId("fc-row")[0]);
    h.recent = [{ securityId: A, at: Date.now() }];
    const second = readout().items[1];
    h.page = () => ({ data: readout({ items: [second], total: 1 }), isError: false, error: null });
    await u.click(screen.getAllByTestId("fc-row")[1]); // a re-render
    const rows = screen.getAllByTestId("fc-row");
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveAttribute("data-left", "decided");
    expect(within(rows[0]).getByTestId("fc-left")).toHaveTextContent("decided just now");
    await u.click(screen.getByRole("button", { name: /Ticker/ }));
    expect(screen.getAllByTestId("fc-row")).toHaveLength(1);
  });
});
