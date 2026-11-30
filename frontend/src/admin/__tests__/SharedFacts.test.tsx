import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { SharedFacts } from "../SharedFacts";
import type { AdminTab } from "../tabs";

// The Shared facts card over a mocked queue read: quiet when nothing waits (one calm line, no list), loud only in the
// card title for the unique count of companies needing the steward (#7), stacked sections (User flags, Cash and burn,
// Share count) rendered only when non-empty with plain-color headers, reversible server-side flag filter pills
// (WB#1 / WB#3), cleaned-up section copy without redundant prefixes, Discovered-pen-only rows folded behind a count
// (not asked for until opened, keeping prefixes in the mixed pen list), independent paging per section (50 to a page,
// 25 at a time), a row opens the company page, and nothing on the card writes.

interface QueueCall {
  offset: number;
  pen: string;
  enabled: boolean;
  section: string;
  flag: string | null;
}

const h = vi.hoisted(() => ({
  calls: [] as QueueCall[],
  pages: (() => ({ data: undefined })) as (
    offset: number,
    pen: string,
    section: string,
    flag: string | null,
  ) => Record<string, unknown>,
  writes: vi.fn(),
}));

vi.mock("../../api/hooks", () => ({
  usePlatformQueue: (
    offset: number,
    pen: string,
    enabled = true,
    section = "all",
    flag: string | null = null,
  ) => {
    h.calls.push({ offset, pen, enabled, section, flag });
    return enabled
      ? h.pages(offset, pen, section, flag)
      : { data: undefined, isLoading: false, isError: false, error: null };
  },
  useResolveSecurities: () => ({ data: undefined, isFetching: false, isError: false, error: null }),
  useApproveCandidate: h.writes,
  useCorrectCompanyValue: h.writes,
  useDismissCandidate: h.writes,
  useUndoDecision: h.writes,
  usePinCompany: h.writes,
  useUnpinCompany: h.writes,
}));

const ID = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`;

const cand = (over: Record<string, unknown>) => ({
  id: ID(900),
  security_id: ID(1),
  fact_type: "shares_outstanding",
  outcome: "flag",
  flags: [] as string[],
  passages_unreadable: 0,
  recorded_at: "2026-11-01T00:00:00Z",
  ...over,
});

const row = (n: number, over: Record<string, unknown> = {}) => ({
  security_id: ID(n),
  ticker: `T${n}`,
  name: `Company ${n}`,
  cards: 1,
  pen_only: false,
  waiting_since: "2026-11-12T00:00:00Z",
  shares: {
    state: "awaiting_steward",
    candidate: cand({ shares: 12345678, event_date: "2026-09-30", flags: ["stale-cover"] }),
    value: null,
  },
  cash_burn: null,
  open_flags: 0,
  ...over,
});

const cashRow = (n: number, over: Record<string, unknown> = {}, candOver: Record<string, unknown> = {}) =>
  row(n, {
    shares: null,
    cash_burn: {
      state: "awaiting_steward",
      candidate: cand({
        fact_type: "cash_burn",
        cash_usd: 54460036,
        quarterly_burn_usd: 32278872,
        event_date: "2026-09-30",
        flags: ["ytd-raw"],
        ...candOver,
      }),
      value: null,
    },
    ...over,
  });

interface SectionCounts {
  user_flags: number;
  cash_burn: number;
  shares_outstanding: number;
}
interface FlagCounts {
  cash_burn: { flag: string; count: number }[];
  shares_outstanding: { flag: string; count: number }[];
}

const ZERO_SECTIONS: SectionCounts = { user_flags: 0, cash_burn: 0, shares_outstanding: 0 };
const ZERO_FLAGS: FlagCounts = { cash_burn: [], shares_outstanding: [] };

const page = (
  items: unknown[],
  total: number,
  penOnly: number,
  sectionCounts: Partial<SectionCounts> = {},
  flagCounts: Partial<FlagCounts> = {},
) => ({
  data: {
    items,
    total,
    pen_only_total: penOnly,
    section_counts: { ...ZERO_SECTIONS, ...sectionCounts },
    flag_counts: { ...ZERO_FLAGS, ...flagCounts },
  },
  isLoading: false,
  isError: false,
  isFetching: false,
  error: null,
});

const EMPTY_PEN = page([], 0, 0);

function Where() {
  const loc = useLocation();
  return <span data-testid="where">{loc.pathname + loc.search}</span>;
}

function renderCard(props: { other?: { one: string; many: string; tab: AdminTab; count: number }[] } = {}) {
  render(
    <MemoryRouter initialEntries={["/admin"]}>
      <SharedFacts {...props} />
      <Where />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  h.calls = [];
  h.writes.mockReset();
  h.pages = () => EMPTY_PEN;
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-11-15T12:00:00Z"));
});
afterEach(() => vi.useRealTimers());

describe("SharedFacts: nothing waiting", () => {
  it("shows the search and one calm line, no sections, no list and no toggle", () => {
    renderCard();
    expect(screen.getByTestId("adm-shared-facts")).toBeInTheDocument();
    expect(screen.getByLabelText("Find a company (ticker or name)")).toBeInTheDocument();
    const line = screen.getByText("Nothing awaits you");
    expect(line.className).not.toMatch(/loud/);
    expect(screen.queryByTestId("sf-section-user-flags")).toBeNull();
    expect(screen.queryByTestId("sf-section-cash-burn")).toBeNull();
    expect(screen.queryByTestId("sf-section-shares")).toBeNull();
    expect(screen.queryByTestId("sf-queue")).toBeNull();
    expect(screen.queryByTestId("sf-pen-toggle")).toBeNull();
  });

  it("asks for the non-pen queue only, and fires no write", () => {
    renderCard();
    expect(h.calls.every((c) => c.pen === "exclude" || !c.enabled)).toBe(true);
    expect(h.writes).not.toHaveBeenCalled();
  });
});

describe("SharedFacts: stacked sections and cleaned-up copy", () => {
  beforeEach(() => {
    const sc = { user_flags: 0, cash_burn: 1, shares_outstanding: 1 };
    const fc = {
      cash_burn: [{ flag: "newer-filing", count: 1 }],
      shares_outstanding: [{ flag: "stale-cover", count: 1 }],
    };
    const sharesItem = row(2, { cards: 3 });
    const cashItem = row(1, {
      cards: 0,
      shares: null,
      waiting_since: "2026-11-10T00:00:00Z",
      cash_burn: {
        state: "from_filing",
        candidate: cand({ fact_type: "cash_burn", event_date: "2026-09-30", flags: ["possible-one-time"] }),
        value: { cash_usd: 1000000, quarterly_burn_usd: 100000 },
      },
    });
    h.pages = (_offset, pen, section) => {
      if (pen !== "exclude") return EMPTY_PEN;
      if (section === "cash_burn") return page([cashItem], 1, 0, sc, fc);
      if (section === "shares_outstanding") return page([sharesItem], 1, 0, sc, fc);
      return page([sharesItem, cashItem], 5, 3, sc, fc);
    };
  });

  it("keeps one loud count in the card title and renders only non-empty sections in order with plain headers", () => {
    renderCard();
    const card = screen.getByTestId("adm-shared-facts");
    const count = screen.getByTestId("sf-count");
    expect(count).toHaveTextContent("2 owed");
    expect(count.className).toMatch(/loud/);
    expect(count.closest(".adm-h")).not.toBeNull();
    expect(count).toHaveAttribute("title", "2 companies await you");
    // strictly one .adm-loud on the whole card (#7)
    expect(card.querySelectorAll(".adm-loud")).toHaveLength(1);

    // User flags is 0 -> absent; Cash and burn precedes Share count
    expect(screen.queryByTestId("sf-section-user-flags")).toBeNull();
    const cashSec = screen.getByTestId("sf-section-cash-burn");
    const sharesSec = screen.getByTestId("sf-section-shares");
    expect(cashSec.compareDocumentPosition(sharesSec) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    // Cash and burn row: no "cash and burn: " prefix; newer filing appends its flags
    const cashRowEl = within(cashSec).getByTestId("sf-row");
    expect(cashRowEl).toHaveTextContent("T1");
    expect(cashRowEl).toHaveTextContent("on 0 cards");
    expect(cashRowEl).toHaveTextContent(
      "a newer filing (2026-09-30) waits beside the value shown, flagged possible-one-time",
    );
    expect(cashRowEl).not.toHaveTextContent("cash and burn:");
    expect(cashRowEl).toHaveTextContent("waiting 5 days");

    // Share count row: no "share count: " prefix
    const sharesRowEl = within(sharesSec).getByTestId("sf-row");
    expect(sharesRowEl).toHaveTextContent("T2");
    expect(sharesRowEl).toHaveTextContent("Company 2");
    expect(sharesRowEl).toHaveTextContent("on 3 cards");
    expect(sharesRowEl).toHaveTextContent("12,345,678 shares, dated 2026-09-30, flagged stale-cover");
    expect(sharesRowEl).not.toHaveTextContent("share count:");
    expect(sharesRowEl).toHaveTextContent("waiting 3 days");
  });

  it("renders User flags, Cash and burn, and Share count in exact stacked order when all three wait", () => {
    const sc = { user_flags: 1, cash_burn: 1, shares_outstanding: 1 };
    h.pages = (_o, pen, section) => {
      if (pen !== "exclude") return EMPTY_PEN;
      if (section === "user_flags") return page([row(1, { shares: null, open_flags: 1 })], 1, 0, sc);
      if (section === "cash_burn") return page([cashRow(2)], 1, 0, sc);
      if (section === "shares_outstanding") return page([row(3)], 1, 0, sc);
      return page([], 3, 0, sc);
    };
    renderCard();
    const uf = screen.getByTestId("sf-section-user-flags");
    const cb = screen.getByTestId("sf-section-cash-burn");
    const sh = screen.getByTestId("sf-section-shares");
    expect(uf.compareDocumentPosition(cb) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(cb.compareDocumentPosition(sh) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.getByTestId("adm-shared-facts").querySelectorAll(".adm-loud")).toHaveLength(1);
  });

  it("says 'on 1 card' and a single company in the singular", () => {
    const sc = { shares_outstanding: 1 };
    h.pages = (_o, pen, section) =>
      pen === "exclude" ? page(section === "shares_outstanding" ? [row(7)] : [], 1, 0, sc) : EMPTY_PEN;
    renderCard();
    expect(screen.getByTestId("sf-count")).toHaveTextContent("1 owed");
    expect(screen.getByTestId("sf-count")).toHaveAttribute("title", "1 company awaits you");
    expect(screen.getByTestId("sf-row")).toHaveTextContent("on 1 card");
  });

  it("shows a company waiting on both Cash and burn and Share count in both sections with each section's item and wait", () => {
    const sc = { cash_burn: 1, shares_outstanding: 1 };
    const bothCash = row(3, {
      waiting_since: "2026-11-10T00:00:00Z",
      cash_burn: {
        state: "awaiting_steward",
        candidate: cand({
          fact_type: "cash_burn",
          cash_usd: 54460036,
          quarterly_burn_usd: 32278872,
          event_date: "2026-09-30",
          flags: ["ytd-raw"],
        }),
        value: null,
      },
    });
    const bothShares = row(3, {
      waiting_since: "2026-11-13T00:00:00Z",
      shares: {
        state: "awaiting_steward",
        candidate: cand({
          shares: 1550907927,
          ads_ratio_status: "unread",
          event_date: "2025-12-31",
          flags: ["annual-cover", "stale-cover", "multi-value-cover", "ads-ratio-unread"],
        }),
        value: null,
      },
      cash_burn: bothCash.cash_burn,
    });
    h.pages = (_o, pen, section) => {
      if (pen !== "exclude") return EMPTY_PEN;
      if (section === "cash_burn") return page([bothCash], 1, 0, sc);
      if (section === "shares_outstanding") return page([bothShares], 1, 0, sc);
      return page([], 1, 0, sc);
    };
    renderCard();
    expect(screen.getByTestId("sf-count")).toHaveTextContent("1 owed");

    const cbRow = within(screen.getByTestId("sf-section-cash-burn")).getByTestId("sf-row");
    expect(cbRow).toHaveTextContent("T3");
    expect(cbRow).toHaveTextContent("$54,460,036 cash, quarterly burn $32,278,872, dated 2026-09-30, flagged ytd-raw");
    expect(cbRow).not.toHaveTextContent("shares");
    expect(cbRow).not.toHaveTextContent("cash and burn:");
    expect(cbRow).toHaveTextContent("waiting 5 days");

    const shRow = within(screen.getByTestId("sf-section-shares")).getByTestId("sf-row");
    expect(shRow).toHaveTextContent("T3");
    expect(shRow).toHaveTextContent(
      "1,550,907,927 shares, ADS ratio unread, dated 2025-12-31, flagged annual-cover, stale-cover, multi-value-cover, ads-ratio-unread",
    );
    expect(shRow).not.toHaveTextContent("cash");
    expect(shRow).not.toHaveTextContent("share count:");
    expect(shRow).toHaveTextContent("waiting 2 days");
  });

  it("omits ', flagged ...' on a newer filing beside a shown value when flags are empty, and translates 'pinned'", () => {
    const sc = { cash_burn: 2 };
    const cleanNewer = row(1, {
      shares: null,
      cash_burn: {
        state: "from_filing",
        candidate: cand({ fact_type: "cash_burn", event_date: "2026-09-30", flags: [] }),
        value: { cash_usd: 1000000, quarterly_burn_usd: 100000 },
      },
    });
    const pinnedNewer = row(2, {
      shares: null,
      cash_burn: {
        state: "from_filing",
        candidate: cand({ fact_type: "cash_burn", event_date: "2026-09-30", flags: ["pinned"] }),
        value: { cash_usd: 1000000, quarterly_burn_usd: 100000 },
      },
    });
    h.pages = (_o, pen, section) =>
      pen === "exclude" ? page(section === "cash_burn" ? [cleanNewer, pinnedNewer] : [], 2, 0, sc) : EMPTY_PEN;
    renderCard();
    const [r1, r2] = within(screen.getByTestId("sf-section-cash-burn")).getAllByTestId("sf-row");
    expect(r1).toHaveTextContent("a newer filing (2026-09-30) waits beside the value shown");
    expect(r1).not.toHaveTextContent("flagged");
    expect(r2).toHaveTextContent("a newer filing (2026-09-30) waits beside the value shown, flagged held by your pin");
  });

  it("a foreign cash candidate names its currency and its short-term investment part without a redundant prefix", () => {
    const sc = { cash_burn: 2 };
    const cnyRow = cashRow(4, {}, { cash_usd: 7000000, quarterly_burn_usd: 500000, statement_currency: "CNY", investments_usd: 2500000, flags: [] });
    const unreadRow = cashRow(5, {}, { cash_usd: 7000000, quarterly_burn_usd: 500000, flags: ["currency-unread"] });
    h.pages = (_o, pen, section) =>
      pen === "exclude" ? page(section === "cash_burn" ? [cnyRow, unreadRow] : [], 2, 0, sc) : EMPTY_PEN;
    renderCard();
    const [cny, unread] = within(screen.getByTestId("sf-section-cash-burn")).getAllByTestId("sf-row");
    expect(cny).toHaveTextContent(
      "CN¥7,000,000 cash (of which short-term investments CN¥2,500,000), quarterly burn CN¥500,000",
    );
    expect(cny).not.toHaveTextContent("cash and burn:");
    expect(unread).toHaveTextContent("?7,000,000 cash, quarterly burn ?500,000");
    expect(unread).not.toHaveTextContent("$");
    expect(unread).not.toHaveTextContent("of which");
  });

  it("a row is a link to the company's page", async () => {
    renderCard();
    const sharesRow = within(screen.getByTestId("sf-section-shares")).getByTestId("sf-row");
    await userEvent.setup().click(within(sharesRow).getByRole("link"));
    expect(screen.getByTestId("where")).toHaveTextContent(`/admin/facts/${ID(2)}`);
  });

  it("the card carries the company search box and writes nothing", () => {
    renderCard();
    expect(screen.getByLabelText("Find a company (ticker or name)")).toBeInTheDocument();
    expect(h.writes).not.toHaveBeenCalled();
  });
});

describe("SharedFacts: flag filter pills (WB#1 reversibility & server-side filtering)", () => {
  const sc = { cash_burn: 3, shares_outstanding: 2 };
  const fc = {
    cash_burn: [
      { flag: "investments-unreconciled", count: 2 },
      { flag: "newer-filing", count: 1 },
      { flag: "pinned", count: 1 },
    ],
    shares_outstanding: [
      { flag: "stale-cover", count: 2 },
      { flag: "ads-ratio-unread", count: 1 },
    ],
  };

  beforeEach(() => {
    const c1 = cashRow(1, {}, { flags: ["investments-unreconciled"] });
    const c2 = cashRow(2, {}, { flags: ["investments-unreconciled", "pinned"] });
    const c3 = row(3, {
      shares: null,
      cash_burn: {
        state: "from_filing",
        candidate: cand({ fact_type: "cash_burn", event_date: "2026-09-30", flags: [] }),
        value: { cash_usd: 500000, quarterly_burn_usd: 50000 },
      },
    });
    const s1 = row(10);
    const s2 = row(11, {
      shares: {
        state: "awaiting_steward",
        candidate: cand({ shares: 5000000, ads_ratio_status: "unread", flags: ["stale-cover", "ads-ratio-unread"] }),
        value: null,
      },
    });

    h.pages = (_offset, pen, section, flag) => {
      if (pen !== "exclude") return EMPTY_PEN;
      if (section === "cash_burn") {
        if (flag === "investments-unreconciled") return page([c1, c2], 2, 0, sc, fc);
        if (flag === "newer-filing") return page([c3], 1, 0, sc, fc);
        if (flag === "pinned") return page([c2], 1, 0, sc, fc);
        return page([c1, c2, c3], 3, 0, sc, fc);
      }
      if (section === "shares_outstanding") {
        if (flag === "ads-ratio-unread") return page([s2], 1, 0, sc, fc);
        return page([s1, s2], 2, 0, sc, fc);
      }
      return page([], 5, 0, sc, fc);
    };
  });

  it("renders All + flag pills with live counts, translates newer-filing and pinned, and filters server-side", async () => {
    renderCard();
    const user = userEvent.setup();
    const cashSec = screen.getByTestId("sf-section-cash-burn");
    const sharesSec = screen.getByTestId("sf-section-shares");

    const allPill = within(cashSec).getByTestId("sf-pill-all");
    expect(allPill).toHaveTextContent("All 3");
    expect(allPill).toHaveAttribute("aria-pressed", "true");
    expect(allPill.className).toContain("on");

    const invPill = within(cashSec).getByTestId("sf-pill-investments-unreconciled");
    expect(invPill).toHaveTextContent("investments-unreconciled 2");
    const newerPill = within(cashSec).getByTestId("sf-pill-newer-filing");
    expect(newerPill).toHaveTextContent("newer filing 1");
    const pinPill = within(cashSec).getByTestId("sf-pill-pinned");
    expect(pinPill).toHaveTextContent("held by your pin 1");

    expect(within(cashSec).getAllByTestId("sf-row")).toHaveLength(3);
    expect(within(sharesSec).getAllByTestId("sf-row")).toHaveLength(2);

    // Click 'newer filing' pill: filters Cash and burn server-side without disturbing Share count
    await user.click(newerPill);
    expect(newerPill).toHaveAttribute("aria-pressed", "true");
    expect(allPill).toHaveAttribute("aria-pressed", "false");
    expect(
      h.calls.some((c) => c.section === "cash_burn" && c.flag === "newer-filing" && c.offset === 0),
    ).toBe(true);
    expect(within(cashSec).getAllByTestId("sf-row")).toHaveLength(1);
    expect(within(cashSec).getByTestId("sf-row")).toHaveTextContent("T3");
    expect(within(sharesSec).getAllByTestId("sf-row")).toHaveLength(2);

    // WB#1 Reversibility: clicking the active pill again clears back to All
    await user.click(newerPill);
    expect(allPill).toHaveAttribute("aria-pressed", "true");
    expect(newerPill).toHaveAttribute("aria-pressed", "false");
    expect(within(cashSec).getAllByTestId("sf-row")).toHaveLength(3);

    // Selecting another pill then clicking All clears back to All
    await user.click(invPill);
    expect(within(cashSec).getAllByTestId("sf-row")).toHaveLength(2);
    await user.click(allPill);
    expect(within(cashSec).getAllByTestId("sf-row")).toHaveLength(3);
  });

  it("renders no pill bar when flag_counts is empty (WB#3)", () => {
    const plainSc = { cash_burn: 1 };
    h.pages = (_o, pen, section) =>
      pen === "exclude" ? page(section === "cash_burn" ? [cashRow(1, {}, { flags: [] })] : [], 1, 0, plainSc) : EMPTY_PEN;
    renderCard();
    const cashSec = screen.getByTestId("sf-section-cash-burn");
    expect(within(cashSec).queryByTestId("sf-section-cash-burn-pills")).toBeNull();
  });

  it("never strands the user if a filtered flag has 0 matching rows", async () => {
    const emptySc = { cash_burn: 1 };
    const emptyFc = { cash_burn: [{ flag: "ytd-raw", count: 1 }] };
    h.pages = (_o, pen, section, flag) => {
      if (pen !== "exclude") return EMPTY_PEN;
      if (section === "cash_burn" && flag === "ytd-raw") return page([], 0, 0, emptySc, emptyFc);
      return page(section === "cash_burn" ? [cashRow(1)] : [], 1, 0, emptySc, emptyFc);
    };
    renderCard();
    const user = userEvent.setup();
    const cashSec = screen.getByTestId("sf-section-cash-burn");
    await user.click(within(cashSec).getByTestId("sf-pill-ytd-raw"));
    expect(within(cashSec).getByText(/No companies match this flag/)).toBeInTheDocument();
    await user.click(within(cashSec).getByRole("button", { name: "Show all" }));
    expect(within(cashSec).getAllByTestId("sf-row")).toHaveLength(1);
  });
});

describe("SharedFacts: Discovered-pen-only companies", () => {
  beforeEach(() => {
    const sc = { shares_outstanding: 1 };
    h.pages = (_offset, pen, section) => {
      if (pen === "exclude") return page(section === "shares_outstanding" ? [row(1)] : [], 3, 2, sc);
      if (pen === "only")
        return page(
          [
            row(8, { pen_only: true, cards: 0 }),
            cashRow(9, { pen_only: true, cards: 0, open_flags: 1 }),
          ],
          3,
          2,
          sc,
        );
      return EMPTY_PEN;
    };
  });

  it("are not counted as waiting and not asked for until the toggle opens", () => {
    renderCard();
    expect(screen.getByTestId("sf-count")).toHaveTextContent("1 owed");
    expect(screen.getByTestId("sf-pen-toggle")).toHaveTextContent("2 more are only in a Discovered pen");
    expect(screen.getAllByTestId("sf-row")).toHaveLength(1);
    expect(h.calls.some((c) => c.pen === "only" && c.enabled)).toBe(false);
  });

  it("open below the sections as a mixed list keeping type prefixes, and close again in one click", async () => {
    renderCard();
    const user = userEvent.setup();
    await user.click(screen.getByTestId("sf-pen-toggle"));
    expect(h.calls.some((c) => c.pen === "only" && c.section === "all" && c.enabled)).toBe(true);
    const penList = screen.getByTestId("sf-pen-list");
    const penRows = within(penList).getAllByTestId("sf-row");
    expect(penRows).toHaveLength(2);
    expect(penRows.every((r) => r.dataset.pen === "true")).toBe(true);
    // Mixed pen-only list keeps prefixes ("share count:", "cash and burn:", "1 flag from a user")
    expect(penRows[0]).toHaveTextContent("share count: 12,345,678 shares");
    expect(penRows[1]).toHaveTextContent("cash and burn: $54,460,036 cash");
    expect(penRows[1]).toHaveTextContent("1 flag from a user");

    expect(screen.getByTestId("sf-pen-toggle")).toHaveTextContent("hide");
    await user.click(screen.getByTestId("sf-pen-toggle"));
    expect(screen.queryByTestId("sf-pen-list")).toBeNull();
    expect(screen.getAllByTestId("sf-row")).toHaveLength(1);
  });

  it("only pen companies: the line stays calm and the toggle is the one thing to open", async () => {
    h.pages = (_o, pen) => (pen === "only" ? page([row(8, { pen_only: true })], 1, 1) : page([], 1, 1));
    renderCard();
    const line = screen.getByText("Nothing awaits you");
    expect(line.className).not.toMatch(/loud/);
    expect(screen.queryByTestId("sf-queue")).toBeNull();
    await userEvent.setup().click(screen.getByTestId("sf-pen-toggle"));
    expect(screen.getAllByTestId("sf-row")).toHaveLength(1);
  });
});

describe("SharedFacts: independent paging by fifty per section", () => {
  const manyShares = (from: number, n: number) => Array.from({ length: n }, (_, i) => row(from + i));
  const manyCash = (from: number, n: number) => Array.from({ length: n }, (_, i) => cashRow(from + i));

  beforeEach(() => {
    const sc = { cash_burn: 70, shares_outstanding: 120 };
    const fc = {
      cash_burn: [{ flag: "ytd-raw", count: 60 }],
      shares_outstanding: [{ flag: "stale-cover", count: 120 }],
    };
    h.pages = (offset, pen, section, flag) => {
      if (pen !== "exclude") return EMPTY_PEN;
      if (section === "cash_burn") {
        const total = flag === "ytd-raw" ? 60 : 70;
        return page(manyCash(1000 + offset + 1, Math.min(50, Math.max(0, total - offset))), total, 0, sc, fc);
      }
      if (section === "shares_outstanding") {
        return page(manyShares(offset + 1, Math.min(50, Math.max(0, 120 - offset))), 120, 0, sc, fc);
      }
      return page([], 150, 0, sc, fc);
    };
  });

  it("pages Share count and Cash and burn independently, and resets offset/limit when switching flag", async () => {
    renderCard();
    const user = userEvent.setup();
    const cashSec = screen.getByTestId("sf-section-cash-burn");
    const sharesSec = screen.getByTestId("sf-section-shares");

    expect(within(cashSec).getByTestId("sf-range")).toHaveTextContent("1–25 of 70");
    expect(within(sharesSec).getByTestId("sf-range")).toHaveTextContent("1–25 of 120");
    expect(within(sharesSec).getByRole("button", { name: "Previous" })).toBeDisabled();
    expect(within(sharesSec).queryByRole("button", { name: "Next" })).toBeNull();

    // Advance Share count to page 2 (offset 50)
    await user.click(within(sharesSec).getByRole("button", { name: "show 25 more" }));
    expect(within(sharesSec).getByTestId("sf-range")).toHaveTextContent("1–50 of 120");
    await user.click(within(sharesSec).getByRole("button", { name: "Next" }));
    expect(h.calls.some((c) => c.section === "shares_outstanding" && c.offset === 50 && c.pen === "exclude")).toBe(true);
    expect(within(sharesSec).getByTestId("sf-range")).toHaveTextContent("51–75 of 120");

    // Cash and burn stayed untouched at 1-25 of 70
    expect(within(cashSec).getByTestId("sf-range")).toHaveTextContent("1–25 of 70");

    // Advance Cash and burn to page 2, then filter by ytd-raw -> resets Cash and burn offset to 0 & limit to 25
    await user.click(within(cashSec).getByRole("button", { name: "show 25 more" }));
    await user.click(within(cashSec).getByRole("button", { name: "Next" }));
    expect(within(cashSec).getByTestId("sf-range")).toHaveTextContent("51–70 of 70");
    await user.click(within(cashSec).getByTestId("sf-pill-ytd-raw"));
    expect(within(cashSec).getByTestId("sf-range")).toHaveTextContent("1–25 of 60");
    await user.click(within(cashSec).getByRole("button", { name: "show 25 more" }));
    await user.click(within(cashSec).getByRole("button", { name: "Next" }));
    expect(h.calls.some((c) => c.section === "cash_burn" && c.flag === "ytd-raw" && c.offset === 50)).toBe(true);
    expect(within(cashSec).getByTestId("sf-range")).toHaveTextContent("51–60 of 60");

    // Share count stayed on 51-75 of 120 throughout
    expect(within(sharesSec).getByTestId("sf-range")).toHaveTextContent("51–75 of 120");
  });

  it("shows a page's first 25 rows, 25 more on request, and fewer again", async () => {
    renderCard();
    const user = userEvent.setup();
    const sharesSec = screen.getByTestId("sf-section-shares");
    expect(within(sharesSec).getAllByTestId("sf-row")).toHaveLength(25);
    expect(within(sharesSec).getAllByTestId("sf-row")[0]).toHaveTextContent("T1 Company 1");
    await user.click(within(sharesSec).getByTestId("sf-more"));
    expect(within(sharesSec).getAllByTestId("sf-row")).toHaveLength(50);
    expect(within(sharesSec).queryByTestId("sf-more")).toBeNull();
    await user.click(within(sharesSec).getByTestId("sf-fewer"));
    expect(within(sharesSec).getAllByTestId("sf-row")).toHaveLength(25);
    expect(within(sharesSec).queryByTestId("sf-fewer")).toBeNull();
  });

  it("one page of 40: the first 25, then 'show 15 more', and no Previous or Next", async () => {
    const sc = { shares_outstanding: 40 };
    h.pages = (_o, pen, section) =>
      pen === "exclude" ? page(section === "shares_outstanding" ? manyShares(1, 40) : [], 40, 0, sc) : EMPTY_PEN;
    renderCard();
    const sharesSec = screen.getByTestId("sf-section-shares");
    expect(within(sharesSec).getAllByTestId("sf-row")).toHaveLength(25);
    expect(within(sharesSec).getByTestId("sf-range")).toHaveTextContent("1–25 of 40");
    expect(within(sharesSec).queryByRole("button", { name: "Next" })).toBeNull();
    expect(within(sharesSec).queryByRole("button", { name: "Previous" })).toBeNull();
    await userEvent.setup().click(within(sharesSec).getByRole("button", { name: "show 15 more" }));
    expect(within(sharesSec).getAllByTestId("sf-row")).toHaveLength(40);
    expect(within(sharesSec).getByTestId("sf-range")).toHaveTextContent("1–40 of 40");
  });

  it("no pager when one page holds 25 or fewer rows", () => {
    const sc = { shares_outstanding: 1 };
    h.pages = (_o, pen, section) =>
      pen === "exclude" ? page(section === "shares_outstanding" ? [row(1)] : [], 1, 0, sc) : EMPTY_PEN;
    renderCard();
    expect(screen.queryByRole("button", { name: "Next" })).toBeNull();
    expect(screen.queryByTestId("sf-range")).toBeNull();
  });
});

describe("SharedFacts: loading and error", () => {
  it("says it is reading while loading, and the search is still there", () => {
    h.pages = () => ({ data: undefined, isLoading: true, isError: false, error: null });
    renderCard();
    expect(screen.getByText("Reading the queue…")).toBeInTheDocument();
    expect(screen.queryByText("Nothing awaits you")).toBeNull();
    expect(screen.getByLabelText("Find a company (ticker or name)")).toBeInTheDocument();
  });

  it("shows the failure in place and keeps the search", () => {
    h.pages = () => ({ data: undefined, isLoading: false, isError: true, error: new Error("boom") });
    renderCard();
    expect(screen.getByTestId("sf-error")).toBeInTheDocument();
    expect(screen.queryByText("Nothing awaits you")).toBeNull();
    expect(screen.getByLabelText("Find a company (ticker or name)")).toBeInTheDocument();
  });
});

describe("SharedFacts: the one line of other work", () => {
  it("names only the counts above zero, each a link to the tab that holds it", () => {
    renderCard({
      other: [
        { one: "split to review", many: "splits to review", tab: "prices-splits", count: 2 },
        { one: "held insider row", many: "held insider rows", tab: "insiders", count: 0 },
        { one: "insider amendment owed", many: "insider amendments owed", tab: "insiders", count: 1 },
      ],
    });
    const line = screen.getByTestId("sf-other");
    expect(line).toHaveTextContent("Other work: 2 splits to review · 1 insider amendment owed");
    const links = within(line).getAllByRole("link");
    expect(links).toHaveLength(2);
    expect(links[0]).toHaveAttribute("href", "/admin/prices-splits");
    expect(links[1]).toHaveAttribute("href", "/admin/insiders");
  });

  it("is absent when there is none", () => {
    renderCard({ other: [{ one: "split to review", many: "splits to review", tab: "prices-splits", count: 0 }] });
    expect(screen.queryByTestId("sf-other")).toBeNull();
  });
});
