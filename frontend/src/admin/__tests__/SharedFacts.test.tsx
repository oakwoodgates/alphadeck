import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation, useNavigationType } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { components } from "../../api/types.gen";
import { SharedFacts, agedWords, flagPillLabel } from "../SharedFacts";

// Shared facts on /admin/facts-flags over a mocked queue read: quiet single card when nothing waits (one calm line,
// no list), separate `.adm-card` cards in order (Share count, User flags, Cash and burn) rendered only when non-empty
// with one `.adm-loud` count in each card's `.adm-h` header (#7), compact company search above the cards, reversible
// server-side flag filter pills (WB#1 / WB#3), sortable 5-column tables (Ticker, Company, Cards, Details, Waiting)
// with independent sort/page state per card, cleaned-up section copy without redundant prefixes, Discovered-pen-only
// rows in their own quiet folded card (not asked for until opened, keeping prefixes in the mixed pen list), no "Other
// work" footer, ticker and company links open the company page, and nothing writes.

interface QueueCall {
  offset: number;
  pen: string;
  enabled: boolean;
  section: string;
  flag: string | null;
  sort: string;
  order: string | null;
  limit: number;
  sizeGroup: string;
}

const h = vi.hoisted(() => ({
  calls: [] as QueueCall[],
  pages: (() => ({ data: undefined })) as (
    offset: number,
    pen: string,
    section: string,
    flag: string | null,
    sort: string,
    order: string | null,
    limit: number,
    sizeGroup: string,
  ) => Record<string, unknown>,
  writes: vi.fn(),
  recent: [] as { securityId: string; at: number }[],
}));

vi.mock("../../api/hooks", () => ({
  // the "Massive.com disagrees" card is its own read (VendorCheck.test.tsx); here it never answers
  useVendorDisagrees: () => ({ data: undefined, isLoading: true, isError: false, error: null }),
  useReplacedStewardValues: () => ({ data: undefined, isLoading: true, isError: false, error: null }),
  useShareAudit: () => ({ data: undefined, isLoading: true, isError: false, error: null }),
  useShareAuditRows: () => ({ data: undefined, isLoading: true, isError: false, error: null }),
  useRaiseAuditFindings: () => ({ mutate: () => {}, isPending: false, isError: false, data: undefined, error: null }),
  usePlatformQueue: (
    offset: number,
    pen: string,
    enabled = true,
    section = "all",
    flag: string | null = null,
    sort = "cards",
    order: string | null = null,
    limit = 50,
    sizeGroup = "all",
  ) => {
    h.calls.push({ offset, pen, enabled, section, flag, sort, order, limit, sizeGroup });
    return enabled
      ? h.pages(offset, pen, section, flag, sort, order, limit, sizeGroup)
      : { data: undefined, isLoading: false, isError: false, error: null };
  },
  useResolveSecurities: () => ({ data: undefined, isFetching: false, isError: false, error: null }),
  useRecentCompanyWrites: () => h.recent,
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
  facts: number;
  user_flags: number;
  cash_burn: number;
  shares_outstanding: number;
}
interface FlagCounts {
  cash_burn: { flag: string; count: number }[];
  shares_outstanding: { flag: string; count: number }[];
}

const ZERO_SECTIONS: SectionCounts = { facts: 0, user_flags: 0, cash_burn: 0, shares_outstanding: 0 };
const ZERO_FLAGS: FlagCounts = { cash_burn: [], shares_outstanding: [] };

const page = (
  items: unknown[],
  total: number,
  penOnly: number,
  sectionCounts: Partial<SectionCounts> & { audit_findings?: number } = {},
  flagCounts: Partial<FlagCounts> = {},
  sizeCounts: { small_caps: number; rest: number } | null = null,
) => ({
  data: {
    items,
    total,
    pen_only_total: penOnly,
    section_counts: {
      ...ZERO_SECTIONS,
      // a test that names no `facts` count has each of its Facts & flags companies on one card only: the sum
      facts:
        (sectionCounts.shares_outstanding ?? 0) + (sectionCounts.user_flags ?? 0) + (sectionCounts.audit_findings ?? 0),
      ...sectionCounts,
    },
    flag_counts: { ...ZERO_FLAGS, ...flagCounts },
    // a test that names no size counts has every cash and burn company in the small group
    size_counts: sizeCounts ?? { small_caps: sectionCounts.cash_burn ?? 0, rest: 0 },
  },
  isLoading: false,
  isError: false,
  isFetching: false,
  error: null,
});

const EMPTY_PEN = page([], 0, 0);

function Where() {
  const loc = useLocation();
  const nav = useNavigationType();
  return (
    <span data-testid="where" data-nav={nav}>
      {loc.pathname + loc.search}
    </span>
  );
}

const search = () => new URLSearchParams(screen.getByTestId("where").textContent?.split("?")[1] ?? "");

function renderCard(entry = "/admin/facts-flags", scope: "facts" | "cash_burn" = "facts") {
  return render(
    <MemoryRouter initialEntries={[entry]}>
      <SharedFacts scope={scope} />
      <Where />
    </MemoryRouter>,
  );
}

/** The Cash & burn tab's queue. */
const renderCash = (entry = "/admin/cash-burn") => renderCard(entry, "cash_burn");

/** Both tabs' queues under one URL: the tests of each card's own view (sort, page, flag), where the card keys (sc,
 *  cb) keep the two apart. The real page mounts one per tab. */
function renderBoth(entry = "/admin/facts-flags") {
  render(
    <MemoryRouter initialEntries={[entry]}>
      <SharedFacts />
      <SharedFacts scope="cash_burn" />
      <Where />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  h.calls = [];
  h.writes.mockReset();
  h.recent = [];
  h.pages = () => EMPTY_PEN;
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-11-15T12:00:00Z"));
});
afterEach(() => vi.useRealTimers());

describe("SharedFacts: nothing waiting", () => {
  it("shows one calm Shared facts card with search, no section cards, no table and no toggle", () => {
    renderCard();
    const root = screen.getByTestId("adm-shared-facts");
    expect(root.querySelectorAll("section.adm-card")).toHaveLength(1);
    expect(screen.getByLabelText("Find a company (ticker or name)")).toBeInTheDocument();
    const line = screen.getByText("Nothing awaits you here");
    expect(line.className).not.toMatch(/loud/);
    expect(root.querySelectorAll(".adm-loud")).toHaveLength(0);
    expect(screen.queryByTestId("sf-section-shares")).toBeNull();
    expect(screen.queryByTestId("sf-section-user-flags")).toBeNull();
    expect(screen.queryByTestId("sf-section-cash-burn")).toBeNull();
    expect(screen.queryByTestId("sf-queue")).toBeNull();
    expect(screen.queryByTestId("sf-pen-toggle")).toBeNull();
    expect(screen.queryByTestId("sf-other")).toBeNull();
  });

  it("asks for the non-pen queue only, and fires no write", () => {
    renderCard();
    expect(h.calls.every((c) => c.pen === "exclude" || !c.enabled)).toBe(true);
    expect(h.writes).not.toHaveBeenCalled();
  });
});

describe("SharedFacts: separate section cards, 5-column table, and cleaned-up copy", () => {
  beforeEach(() => {
    const sc = { user_flags: 0, cash_burn: 1, shares_outstanding: 2 };
    const fc = {
      cash_burn: [{ flag: "newer-filing", count: 1 }],
      shares_outstanding: [{ flag: "stale-cover", count: 2 }],
    };
    const sharesItem1 = row(2, { cards: 3 });
    const sharesItem2 = row(4, { cards: 1 });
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
      if (section === "shares_outstanding") return page([sharesItem1, sharesItem2], 2, 0, sc, fc);
      return page([sharesItem1, sharesItem2, cashItem], 6, 3, sc, fc);
    };
  });

  it("renders separate .adm-card cards with Share count first, distinct Ticker/Company/Cards/Details/Waiting cells, and one .adm-loud per card", () => {
    renderBoth();
    const search = screen.getAllByLabelText("Find a company (ticker or name)")[0];
    const sharesCard = screen.getByTestId("sf-section-shares");
    const cashCard = screen.getByTestId("sf-section-cash-burn");

    expect(sharesCard.tagName).toBe("SECTION");
    expect(sharesCard.className).toContain("adm-card");
    expect(cashCard.tagName).toBe("SECTION");
    expect(cashCard.className).toContain("adm-card");
    expect(screen.queryByTestId("sf-section-user-flags")).toBeNull();
    expect(screen.queryByTestId("sf-other")).toBeNull();

    // Order: search above Share count card, Share count card before Cash and burn card
    expect(search.compareDocumentPosition(sharesCard) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(sharesCard.compareDocumentPosition(cashCard) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    // One .adm-loud per section card, inside its .adm-h header
    expect(sharesCard.querySelectorAll(".adm-loud")).toHaveLength(1);
    const sharesCount = screen.getByTestId("sf-section-shares-count");
    expect(sharesCount).toHaveTextContent("2 owed");
    expect(sharesCount).toHaveAttribute("title", "2 companies await you");
    expect(sharesCount.closest(".adm-h")).not.toBeNull();

    expect(cashCard.querySelectorAll(".adm-loud")).toHaveLength(1);
    const cashCount = screen.getByTestId("sf-section-cash-burn-count");
    expect(cashCount).toHaveTextContent("1 owed");
    expect(cashCount).toHaveAttribute("title", "1 company awaits you");
    expect(cashCount.closest(".adm-h")).not.toBeNull();

    // 5 distinct cells in Share count row
    const sharesRowEl = within(sharesCard).getAllByTestId("sf-row")[0];
    const shCells = within(sharesRowEl).getAllByRole("cell");
    expect(shCells).toHaveLength(5);
    expect(shCells[0]).toHaveTextContent("T2");
    expect(shCells[1]).toHaveTextContent("Company 2");
    expect(shCells[2]).toHaveTextContent("3");
    expect(shCells[2]).toHaveAttribute("title", "on 3 cards");
    expect(shCells[3]).toHaveTextContent("12,345,678 shares, dated 2026-09-30, flagged stale-cover");
    expect(shCells[3]).not.toHaveTextContent("share count:");
    expect(shCells[4]).toHaveTextContent("waiting 3 days");
    expect(shCells[4]).toHaveAttribute("title", "since 2026-11-12");

    // 6 distinct cells in Cash and burn row: its quiet size cell sits before the details (no cap here: unknown)
    const cashRowEl = within(cashCard).getByTestId("sf-row");
    const cbCells = within(cashRowEl).getAllByRole("cell");
    expect(cbCells).toHaveLength(6);
    expect(cbCells[0]).toHaveTextContent("T1");
    expect(cbCells[1]).toHaveTextContent("Company 1");
    expect(cbCells[2]).toHaveTextContent("0");
    expect(cbCells[2]).toHaveAttribute("title", "on 0 cards");
    expect(cbCells[3]).toHaveTextContent("size unknown");
    expect(cbCells[4]).toHaveTextContent(
      "a newer filing (2026-09-30) waits beside the value shown, flagged possible-one-time",
    );
    expect(cbCells[4]).not.toHaveTextContent("cash and burn:");
    expect(cbCells[5]).toHaveTextContent("waiting 5 days");
  });

  it("Facts & flags renders Share count then User flags, and no Cash and burn card: that waits on its own tab, linked quietly", () => {
    const sc = { shares_outstanding: 1, user_flags: 1, cash_burn: 2 };
    h.pages = (_o, pen, section) => {
      if (pen !== "exclude") return EMPTY_PEN;
      if (section === "shares_outstanding") return page([row(3)], 1, 0, sc);
      if (section === "user_flags") return page([row(1, { shares: null, open_flags: 1 })], 1, 0, sc);
      if (section === "cash_burn") return page([cashRow(2), cashRow(4)], 2, 0, sc);
      return page([], 4, 0, sc);
    };
    renderCard();
    const sh = screen.getByTestId("sf-section-shares");
    const uf = screen.getByTestId("sf-section-user-flags");
    expect(sh.compareDocumentPosition(uf) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    for (const card of [sh, uf]) {
      expect(card.tagName).toBe("SECTION");
      expect(card.className).toContain("adm-card");
      expect(card.querySelectorAll(".adm-loud")).toHaveLength(1);
    }
    expect(screen.queryByTestId("sf-section-cash-burn")).toBeNull();
    // the cash and burn section is never asked for here
    expect(h.calls.some((c) => c.section === "cash_burn")).toBe(false);
    // where the cash and burn work went: a quiet line and a link, never loud (WB#2, WB#3)
    const elsewhere = screen.getByTestId("sf-cash-elsewhere");
    expect(elsewhere).toHaveTextContent("2 companies wait on cash and burn: open Cash & burn");
    expect(elsewhere.querySelector(".adm-loud")).toBeNull();
    expect(within(elsewhere).getByRole("link", { name: "open Cash & burn" })).toHaveAttribute("href", "/admin/cash-burn");
  });

  it("uses singular title for 1 card and 1 company", () => {
    const sc = { shares_outstanding: 1 };
    h.pages = (_o, pen, section) =>
      pen === "exclude" ? page(section === "shares_outstanding" ? [row(7)] : [], 1, 0, sc) : EMPTY_PEN;
    renderCard();
    expect(screen.getByTestId("sf-section-shares-count")).toHaveTextContent("1 owed");
    expect(screen.getByTestId("sf-section-shares-count")).toHaveAttribute("title", "1 company awaits you");
    const cells = within(screen.getByTestId("sf-row")).getAllByRole("cell");
    expect(cells[2]).toHaveTextContent("1");
    expect(cells[2]).toHaveAttribute("title", "on 1 card");
  });

  it("shows a company waiting on both a share count and cash and burn in each tab, for its own part and its own wait", () => {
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
    // the Facts & flags tab: its share count only
    const facts = renderCard();
    expect(screen.queryByTestId("sf-section-cash-burn")).toBeNull();

    const shRow = within(screen.getByTestId("sf-section-shares")).getByTestId("sf-row");
    expect(shRow).toHaveTextContent("T3");
    expect(shRow).toHaveTextContent(
      "1,550,907,927 shares, ADS ratio unread, dated 2025-12-31, flagged annual-cover, stale-cover, multi-value-cover, ads-ratio-unread",
    );
    expect(shRow).not.toHaveTextContent("cash");
    expect(shRow).not.toHaveTextContent("share count:");
    expect(shRow).toHaveTextContent("waiting 2 days");
    facts.unmount();

    // the Cash & burn tab: its cash and burn only
    renderCash();
    expect(screen.queryByTestId("sf-section-shares")).toBeNull();
    const cbRow = within(screen.getByTestId("sf-section-cash-burn")).getByTestId("sf-row");
    expect(cbRow).toHaveTextContent("T3");
    expect(cbRow).toHaveTextContent("$54,460,036 cash, quarterly burn $32,278,872, dated 2026-09-30, flagged ytd-raw");
    expect(cbRow).not.toHaveTextContent("shares");
    expect(cbRow).not.toHaveTextContent("cash and burn:");
    expect(cbRow).toHaveTextContent("waiting 5 days");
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
    renderCash();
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
    renderCash();
    const [cny, unread] = within(screen.getByTestId("sf-section-cash-burn")).getAllByTestId("sf-row");
    expect(cny).toHaveTextContent(
      "CN¥7,000,000 cash (of which short-term investments CN¥2,500,000), quarterly burn CN¥500,000",
    );
    expect(cny).not.toHaveTextContent("cash and burn:");
    expect(unread).toHaveTextContent("?7,000,000 cash, quarterly burn ?500,000");
    expect(unread).not.toHaveTextContent("$");
    expect(unread).not.toHaveTextContent("of which");
  });

  it("a click on a row or its links opens the company in the side panel; the links still point at the full page", async () => {
    renderBoth();
    const user = userEvent.setup();
    const sharesRow = within(screen.getByTestId("sf-section-shares")).getAllByTestId("sf-row")[0];
    const link = within(sharesRow).getByRole("link", { name: "T2" });
    // a modified click (a new tab) still goes to the full page, carrying this view as the way back
    expect(link.getAttribute("href")).toMatch(new RegExp(`^/admin/facts/${ID(2)}\\?back=`));
    await user.click(link);
    expect(search().get("company")).toBe(ID(2));
    expect(search().get("from")).toBe("sc");
    expect(screen.getByTestId("where").textContent).toMatch(/^\/admin\/facts-flags\?/);
    expect(sharesRow).toHaveAttribute("aria-selected", "true");
    expect(sharesRow.className).toContain("sel");
    expect(screen.getByTestId("where")).toHaveAttribute("data-nav", "REPLACE");

    // the same company in another card is not marked; a click there moves the panel to that card
    const cashRowEl = within(screen.getByTestId("sf-section-cash-burn")).getByTestId("sf-row");
    await user.click(within(cashRowEl).getByRole("link", { name: "Company 1" }));
    expect(search().get("company")).toBe(ID(1));
    expect(search().get("from")).toBe("cb");
    expect(sharesRow).toHaveAttribute("aria-selected", "false");

    // a second click on the open row closes the panel (WB#1)
    await user.click(cashRowEl);
    expect(search().get("company")).toBeNull();
    expect(search().get("from")).toBeNull();
  });

  it("carries the company search box and writes nothing", () => {
    renderCard();
    expect(screen.getByLabelText("Find a company (ticker or name)")).toBeInTheDocument();
    expect(h.writes).not.toHaveBeenCalled();
  });
});

describe("SharedFacts: sortable columns (server-side sort + order)", () => {
  const manyShares = (from: number, n: number) => Array.from({ length: n }, (_, i) => row(from + i));

  beforeEach(() => {
    const sc = { shares_outstanding: 70, cash_burn: 2 };
    h.pages = (offset, pen, section, _flag, _sort, _order, limit) => {
      if (pen !== "exclude") return EMPTY_PEN;
      if (section === "shares_outstanding") {
        return page(manyShares(offset + 1, Math.min(limit, Math.max(0, 70 - offset))), 70, 0, sc);
      }
      if (section === "cash_burn") {
        return page([cashRow(1), cashRow(2)], 2, 0, sc);
      }
      return page([], 72, 0, sc);
    };
  });

  it("defaults to Cards descending, toggles asc/desc per column, keeps Details unsortable, and resets offset on sort change", async () => {
    renderBoth();
    const user = userEvent.setup();
    const sharesCard = screen.getByTestId("sf-section-shares");
    const cashCard = screen.getByTestId("sf-section-cash-burn");

    const thOf = (card: HTMLElement, name: string) =>
      within(card).getByRole("columnheader", { name: new RegExp(`^${name}`) });

    // Default: Cards descending, others none; Details has no sort button
    expect(thOf(sharesCard, "Cards")).toHaveAttribute("aria-sort", "descending");
    expect(thOf(sharesCard, "Ticker")).toHaveAttribute("aria-sort", "none");
    expect(thOf(sharesCard, "Company")).toHaveAttribute("aria-sort", "none");
    expect(thOf(sharesCard, "Waiting")).toHaveAttribute("aria-sort", "none");
    expect(within(thOf(sharesCard, "Details")).queryByRole("button")).toBeNull();
    expect(
      h.calls.some((c) => c.section === "shares_outstanding" && c.sort === "cards" && c.order === "desc"),
    ).toBe(true);

    // Move to page 3 first so we can verify changing sort resets the page (the size stays)
    await user.click(within(sharesCard).getByRole("button", { name: "Next page" }));
    await user.click(within(sharesCard).getByRole("button", { name: "Next page" }));
    expect(within(sharesCard).getByTestId("sf-range")).toHaveTextContent("51–70 of 70");

    // Click Ticker -> activates asc, back to page 1; the sort rides the URL, replacing the entry
    await user.click(within(sharesCard).getByRole("button", { name: /Ticker/ }));
    expect(thOf(sharesCard, "Ticker")).toHaveAttribute("aria-sort", "ascending");
    expect(thOf(sharesCard, "Cards")).toHaveAttribute("aria-sort", "none");
    expect(within(sharesCard).getByTestId("sf-range")).toHaveTextContent("1–25 of 70");
    expect(search().get("sc.sort")).toBe("ticker");
    expect(search().get("sc.order")).toBeNull(); // the natural order of the column is the default
    expect(search().get("sc.page")).toBeNull();
    expect(screen.getByTestId("where")).toHaveAttribute("data-nav", "REPLACE");
    expect(
      h.calls.some((c) => c.section === "shares_outstanding" && c.sort === "ticker" && c.order === "asc" && c.offset === 0),
    ).toBe(true);

    // Click Ticker again -> toggles to desc
    await user.click(within(sharesCard).getByRole("button", { name: /Ticker/ }));
    expect(thOf(sharesCard, "Ticker")).toHaveAttribute("aria-sort", "descending");
    expect(
      h.calls.some((c) => c.section === "shares_outstanding" && c.sort === "ticker" && c.order === "desc"),
    ).toBe(true);

    // Click Company -> natural default asc
    await user.click(within(sharesCard).getByRole("button", { name: /Company/ }));
    expect(thOf(sharesCard, "Company")).toHaveAttribute("aria-sort", "ascending");
    expect(
      h.calls.some((c) => c.section === "shares_outstanding" && c.sort === "name" && c.order === "asc"),
    ).toBe(true);

    // Click Waiting -> natural default desc (longest wait first), then toggle asc
    await user.click(within(sharesCard).getByRole("button", { name: /Waiting/ }));
    expect(thOf(sharesCard, "Waiting")).toHaveAttribute("aria-sort", "descending");
    expect(
      h.calls.some((c) => c.section === "shares_outstanding" && c.sort === "waiting" && c.order === "desc"),
    ).toBe(true);
    await user.click(within(sharesCard).getByRole("button", { name: /Waiting/ }));
    expect(thOf(sharesCard, "Waiting")).toHaveAttribute("aria-sort", "ascending");
    expect(
      h.calls.some((c) => c.section === "shares_outstanding" && c.sort === "waiting" && c.order === "asc"),
    ).toBe(true);

    // Cash and burn kept its own independent default sort (Size ascending: the smallest first)
    expect(thOf(cashCard, "Size")).toHaveAttribute("aria-sort", "ascending");
    expect(thOf(cashCard, "Cards")).toHaveAttribute("aria-sort", "none");
    expect(thOf(cashCard, "Waiting")).toHaveAttribute("aria-sort", "none");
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
    renderBoth();
    const user = userEvent.setup();
    const cashCard = screen.getByTestId("sf-section-cash-burn");
    const sharesCard = screen.getByTestId("sf-section-shares");

    const allPill = within(cashCard).getByTestId("sf-pill-all");
    expect(allPill).toHaveTextContent("All 3");
    expect(allPill).toHaveAttribute("aria-pressed", "true");
    expect(allPill.className).toContain("on");

    const invPill = within(cashCard).getByTestId("sf-pill-investments-unreconciled");
    expect(invPill).toHaveTextContent("investments-unreconciled 2");
    const newerPill = within(cashCard).getByTestId("sf-pill-newer-filing");
    expect(newerPill).toHaveTextContent("newer filing 1");
    const pinPill = within(cashCard).getByTestId("sf-pill-pinned");
    expect(pinPill).toHaveTextContent("held by your pin 1");

    expect(within(cashCard).getAllByTestId("sf-row")).toHaveLength(3);
    expect(within(sharesCard).getAllByTestId("sf-row")).toHaveLength(2);

    // Click 'newer filing' pill: filters Cash and burn server-side without disturbing Share count
    await user.click(newerPill);
    expect(newerPill).toHaveAttribute("aria-pressed", "true");
    expect(allPill).toHaveAttribute("aria-pressed", "false");
    expect(
      h.calls.some((c) => c.section === "cash_burn" && c.flag === "newer-filing" && c.offset === 0),
    ).toBe(true);
    expect(within(cashCard).getAllByTestId("sf-row")).toHaveLength(1);
    expect(within(cashCard).getByTestId("sf-row")).toHaveTextContent("T3");
    expect(within(sharesCard).getAllByTestId("sf-row")).toHaveLength(2);

    // WB#1 Reversibility: clicking the active pill again clears back to All
    await user.click(newerPill);
    expect(allPill).toHaveAttribute("aria-pressed", "true");
    expect(newerPill).toHaveAttribute("aria-pressed", "false");
    expect(within(cashCard).getAllByTestId("sf-row")).toHaveLength(3);

    // Selecting another pill then clicking All clears back to All
    await user.click(invPill);
    expect(within(cashCard).getAllByTestId("sf-row")).toHaveLength(2);
    await user.click(allPill);
    expect(within(cashCard).getAllByTestId("sf-row")).toHaveLength(3);
  });

  it("renders no pill bar when flag_counts is empty (WB#3)", () => {
    const plainSc = { cash_burn: 1 };
    h.pages = (_o, pen, section) =>
      pen === "exclude" ? page(section === "cash_burn" ? [cashRow(1, {}, { flags: [] })] : [], 1, 0, plainSc) : EMPTY_PEN;
    renderBoth();
    const cashCard = screen.getByTestId("sf-section-cash-burn");
    expect(within(cashCard).queryByTestId("sf-section-cash-burn-pills")).toBeNull();
  });

  it("never strands the user if a filtered flag has 0 matching rows", async () => {
    const emptySc = { cash_burn: 1 };
    const emptyFc = { cash_burn: [{ flag: "ytd-raw", count: 1 }] };
    h.pages = (_o, pen, section, flag) => {
      if (pen !== "exclude") return EMPTY_PEN;
      if (section === "cash_burn" && flag === "ytd-raw") return page([], 0, 0, emptySc, emptyFc);
      return page(section === "cash_burn" ? [cashRow(1)] : [], 1, 0, emptySc, emptyFc);
    };
    renderBoth();
    const user = userEvent.setup();
    const cashCard = screen.getByTestId("sf-section-cash-burn");
    await user.click(within(cashCard).getByTestId("sf-pill-ytd-raw"));
    expect(within(cashCard).getByText(/No companies match this flag/)).toBeInTheDocument();
    await user.click(within(cashCard).getByRole("button", { name: "Show all" }));
    expect(within(cashCard).getAllByTestId("sf-row")).toHaveLength(1);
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

  it("sit in their own quiet card below the active cards, uncounted and not asked for until opened", () => {
    renderCard();
    const sharesCard = screen.getByTestId("sf-section-shares");
    const penCard = screen.getByTestId("sf-pen-card");
    expect(penCard.tagName).toBe("SECTION");
    expect(penCard.className).toContain("adm-card");
    expect(penCard.querySelectorAll(".adm-loud")).toHaveLength(0);
    expect(sharesCard.compareDocumentPosition(penCard) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    expect(screen.getByTestId("sf-section-shares-count")).toHaveTextContent("1 owed");
    expect(screen.getByTestId("sf-pen-toggle")).toHaveTextContent("2 more are only in a Discovered pen");
    expect(screen.getAllByTestId("sf-row")).toHaveLength(1);
    expect(h.calls.some((c) => c.pen === "only" && c.enabled)).toBe(false);
  });

  it("open inside the quiet card as a mixed table keeping type prefixes, and close again in one click", async () => {
    renderCard();
    const user = userEvent.setup();
    await user.click(screen.getByTestId("sf-pen-toggle"));
    expect(h.calls.some((c) => c.pen === "only" && c.section === "facts" && c.enabled)).toBe(true);
    expect(search().get("pen.open")).toBe("1");
    const penList = screen.getByTestId("sf-pen-list");
    const penRows = within(penList).getAllByTestId("sf-row");
    expect(penRows).toHaveLength(2);
    expect(penRows.every((r) => r.dataset.pen === "true")).toBe(true);
    // Mixed pen-only table keeps prefixes ("share count:", "1 flag from a user"); its cash and burn waits on the Cash
    // & burn tab, so Facts & flags' fold does not say it
    expect(penRows[0]).toHaveTextContent("share count: 12,345,678 shares");
    expect(penRows[1]).not.toHaveTextContent("cash and burn:");
    expect(penRows[1]).toHaveTextContent("1 flag from a user");

    expect(screen.getByTestId("sf-pen-toggle")).toHaveTextContent("hide");
    await user.click(screen.getByTestId("sf-pen-toggle"));
    expect(screen.queryByTestId("sf-pen-list")).toBeNull();
    expect(search().get("pen.open")).toBeNull();
    expect(screen.getAllByTestId("sf-row")).toHaveLength(1);
  });

  it("only pen companies: the Shared facts card stays calm and the quiet pen card opens below", async () => {
    h.pages = (_o, pen) => (pen === "only" ? page([row(8, { pen_only: true })], 1, 1) : page([], 1, 1));
    renderCard();
    const line = screen.getByText("Nothing awaits you here");
    expect(line.className).not.toMatch(/loud/);
    expect(screen.queryByTestId("sf-queue")).toBeNull();
    await userEvent.setup().click(screen.getByTestId("sf-pen-toggle"));
    expect(screen.getAllByTestId("sf-row")).toHaveLength(1);
  });
});

describe("SharedFacts: independent paging per section card, in the URL", () => {
  const manyShares = (from: number, n: number) => Array.from({ length: n }, (_, i) => row(from + i));
  const manyCash = (from: number, n: number) => Array.from({ length: n }, (_, i) => cashRow(from + i));

  beforeEach(() => {
    const sc = { cash_burn: 70, shares_outstanding: 120 };
    const fc = {
      cash_burn: [{ flag: "ytd-raw", count: 60 }],
      shares_outstanding: [{ flag: "stale-cover", count: 120 }],
    };
    h.pages = (offset, pen, section, flag, _sort, _order, limit) => {
      if (pen !== "exclude") return EMPTY_PEN;
      if (section === "cash_burn") {
        const total = flag === "ytd-raw" ? 60 : 70;
        return page(manyCash(1000 + offset + 1, Math.min(limit, Math.max(0, total - offset))), total, 0, sc, fc);
      }
      if (section === "shares_outstanding") {
        return page(manyShares(offset + 1, Math.min(limit, Math.max(0, 120 - offset))), 120, 0, sc, fc);
      }
      return page([], 150, 0, sc, fc);
    };
  });

  it("pages Share count and Cash and burn independently, and a flag change goes back to page 1", async () => {
    renderBoth();
    const user = userEvent.setup();
    const cashCard = screen.getByTestId("sf-section-cash-burn");
    const sharesCard = screen.getByTestId("sf-section-shares");

    expect(within(cashCard).getByTestId("sf-range")).toHaveTextContent("1–25 of 70");
    expect(within(sharesCard).getByTestId("sf-range")).toHaveTextContent("1–25 of 120");
    expect(within(sharesCard).getAllByTestId("sf-row")).toHaveLength(25);
    expect(within(sharesCard).getByRole("button", { name: "Previous page" })).toBeDisabled();

    await user.click(within(sharesCard).getByRole("button", { name: "Next page" }));
    expect(
      h.calls.some((c) => c.section === "shares_outstanding" && c.offset === 25 && c.limit === 25 && c.pen === "exclude"),
    ).toBe(true);
    expect(within(sharesCard).getByTestId("sf-range")).toHaveTextContent("26–50 of 120");
    expect(search().get("sc.page")).toBe("2");
    // Cash and burn stayed untouched
    expect(within(cashCard).getByTestId("sf-range")).toHaveTextContent("1–25 of 70");
    expect(search().get("cb.page")).toBeNull();

    await user.click(within(cashCard).getByRole("button", { name: "Next page" }));
    await user.click(within(cashCard).getByRole("button", { name: "Next page" }));
    expect(within(cashCard).getByTestId("sf-range")).toHaveTextContent("51–70 of 70");
    expect(within(cashCard).getByRole("button", { name: "Next page" })).toBeDisabled();
    await user.click(within(cashCard).getByTestId("sf-pill-ytd-raw"));
    expect(within(cashCard).getByTestId("sf-range")).toHaveTextContent("1–25 of 60");
    expect(search().get("cb.flag")).toBe("ytd-raw");
    expect(search().get("cb.page")).toBeNull();

    // Share count stayed on its own page throughout
    expect(within(sharesCard).getByTestId("sf-range")).toHaveTextContent("26–50 of 120");
  });

  it("the page size picker asks the server for 25, 50 or 100 rows and keeps the first row shown", async () => {
    renderCard();
    const user = userEvent.setup();
    const sharesCard = screen.getByTestId("sf-section-shares");
    await user.click(within(sharesCard).getByRole("button", { name: "Next page" }));
    await user.click(within(sharesCard).getByRole("button", { name: "Next page" }));
    await user.click(within(sharesCard).getByRole("button", { name: "Next page" }));
    expect(within(sharesCard).getByTestId("sf-range")).toHaveTextContent("76–100 of 120");
    await user.selectOptions(within(sharesCard).getByTestId("sf-size"), "50");
    // offset 75 at 50 a page is page 2 (51–100), which still holds row 76
    expect(h.calls.some((c) => c.section === "shares_outstanding" && c.offset === 50 && c.limit === 50)).toBe(true);
    expect(within(sharesCard).getByTestId("sf-range")).toHaveTextContent("51–100 of 120");
    expect(within(sharesCard).getAllByTestId("sf-row")).toHaveLength(50);
    expect(search().get("sc.size")).toBe("50");
    await user.selectOptions(within(sharesCard).getByTestId("sf-size"), "100");
    expect(within(sharesCard).getByTestId("sf-range")).toHaveTextContent("1–100 of 120");
    await user.selectOptions(within(sharesCard).getByTestId("sf-size"), "25");
    expect(search().get("sc.size")).toBeNull(); // the default is written by deleting the param
  });

  it("a link restores each card's exact view (sort, order, flag, page, size)", () => {
    renderBoth("/admin/facts-flags?sc.sort=name&sc.order=desc&sc.page=3&sc.size=50&cb.flag=ytd-raw&cb.page=2");
    const sharesCard = screen.getByTestId("sf-section-shares");
    const cashCard = screen.getByTestId("sf-section-cash-burn");
    expect(h.calls.at(-1)).toBeDefined();
    expect(
      h.calls.some(
        (c) =>
          c.section === "shares_outstanding" && c.sort === "name" && c.order === "desc" && c.offset === 100 && c.limit === 50,
      ),
    ).toBe(true);
    expect(within(sharesCard).getByTestId("sf-range")).toHaveTextContent("101–120 of 120");
    expect(within(sharesCard).getByRole("columnheader", { name: /^Company/ })).toHaveAttribute("aria-sort", "descending");
    expect(h.calls.some((c) => c.section === "cash_burn" && c.flag === "ytd-raw" && c.offset === 25)).toBe(true);
    expect(within(cashCard).getByTestId("sf-pill-ytd-raw")).toHaveAttribute("aria-pressed", "true");
  });

  it("a page that arrives empty steps back to the last page with rows", () => {
    renderCard("/admin/facts-flags?sc.page=9");
    expect(search().get("sc.page")).toBe("5");
    expect(within(screen.getByTestId("sf-section-shares")).getByTestId("sf-range")).toHaveTextContent("101–120 of 120");
  });

  it("no pager when the whole list fits in the smallest page", () => {
    const sc = { shares_outstanding: 1 };
    h.pages = (_o, pen, section) =>
      pen === "exclude" ? page(section === "shares_outstanding" ? [row(1)] : [], 1, 0, sc) : EMPTY_PEN;
    renderCard();
    expect(screen.queryByRole("button", { name: "Next page" })).toBeNull();
    expect(screen.queryByTestId("sf-range")).toBeNull();
    expect(screen.queryByTestId("sf-more")).toBeNull();
  });

  it("the head read keeps the default page size, so it shares its cache entry with the tab's owed counts", () => {
    renderCard("/admin/facts-flags?sc.size=100");
    const head = h.calls.filter((c) => c.offset === 0 && c.pen === "exclude" && c.section === "facts");
    expect(head.length).toBeGreaterThan(0);
    expect(head.every((c) => c.limit === 50 && c.flag === null && c.sort === "cards" && c.order === null)).toBe(true);
  });
});

describe("SharedFacts: loading and error", () => {
  it("says it is reading while loading, and the search is still there", () => {
    h.pages = () => ({ data: undefined, isLoading: true, isError: false, error: null });
    renderCard();
    expect(screen.getByText("Reading the queue…")).toBeInTheDocument();
    expect(screen.queryByText("Nothing awaits you here")).toBeNull();
    expect(screen.getByLabelText("Find a company (ticker or name)")).toBeInTheDocument();
  });

  it("shows the failure in place and keeps the search", () => {
    h.pages = () => ({ data: undefined, isLoading: false, isError: true, error: new Error("boom") });
    renderCard();
    expect(screen.getByTestId("sf-error")).toBeInTheDocument();
    expect(screen.queryByText("Nothing awaits you here")).toBeNull();
    expect(screen.getByLabelText("Find a company (ticker or name)")).toBeInTheDocument();
  });
});

describe("SharedFacts: the Cash & burn tab (scope cash_burn)", () => {
  it("shows only the Cash and burn card, fixed to its section, with the search above it", () => {
    const sc = { shares_outstanding: 4, user_flags: 2, cash_burn: 1 };
    h.pages = (_o, pen, section) => {
      if (pen !== "exclude") return EMPTY_PEN;
      if (section === "cash_burn") return page([cashRow(1)], 1, 0, sc);
      return page([row(2)], 5, 0, sc);
    };
    renderCash();
    const root = screen.getByTestId("adm-cash-burn");
    const card = screen.getByTestId("sf-section-cash-burn");
    expect(screen.getByLabelText("Find a company (ticker or name)")).toBeInTheDocument();
    expect(screen.getByTestId("sf-section-cash-burn-count")).toHaveTextContent("1 owed");
    expect(within(card).getAllByTestId("sf-row")).toHaveLength(1);
    for (const id of ["sf-section-shares", "sf-section-user-flags", "sf-section-audit-findings", "sf-cash-elsewhere"]) {
      expect(screen.queryByTestId(id)).toBeNull();
    }
    expect(root.querySelectorAll(".adm-loud")).toHaveLength(1);
    // every queue read here is the cash and burn section's, and nothing writes
    expect(h.calls.length).toBeGreaterThan(0);
    expect(h.calls.every((c) => c.section === "cash_burn")).toBe(true);
    expect(h.writes).not.toHaveBeenCalled();
  });

  it("a row opens the panel from the cb card; its view keeps the cb.* params", async () => {
    const sc = { cash_burn: 2 };
    h.pages = (_o, pen, section) =>
      pen === "exclude" && section === "cash_burn" ? page([cashRow(1), cashRow(2)], 2, 0, sc) : EMPTY_PEN;
    renderCash();
    const user = userEvent.setup();
    const [r1] = within(screen.getByTestId("sf-section-cash-burn")).getAllByTestId("sf-row");
    await user.click(r1);
    expect(screen.getByTestId("where").textContent).toMatch(/^\/admin\/cash-burn\?/);
    expect(search().get("company")).toBe(ID(1));
    expect(search().get("from")).toBe("cb");
    await user.click(within(screen.getByTestId("sf-section-cash-burn")).getByRole("button", { name: /Ticker/ }));
    expect(search().get("cb.sort")).toBe("ticker");
  });

  it("nothing waiting: one calm card, its count quiet, no false zero before the read", () => {
    h.pages = () => ({ data: undefined, isLoading: true, isError: false, error: null });
    const first = renderCash();
    expect(screen.getByText("Reading the queue…")).toBeInTheDocument();
    expect(screen.queryByTestId("sf-section-cash-burn-count")).toBeNull();
    first.unmount();
    h.pages = () => EMPTY_PEN;
    renderCash();
    const count = screen.getByTestId("sf-section-cash-burn-count");
    expect(count).toHaveTextContent("nothing owed now");
    expect(count.className).not.toMatch(/loud/);
    expect(screen.getByText("Nothing waits here now.")).toBeInTheDocument();
  });

  it("shows a failed read in place and keeps the search", () => {
    h.pages = () => ({ data: undefined, isLoading: false, isError: true, error: new Error("boom") });
    renderCash();
    expect(screen.getByTestId("sf-error")).toBeInTheDocument();
    expect(screen.getByLabelText("Find a company (ticker or name)")).toBeInTheDocument();
  });

  it("its Discovered-pen fold counts and lists the section's own pen-only companies", async () => {
    h.pages = (_o, pen, section) => {
      if (section !== "cash_burn") return page([row(5)], 9, 7, { shares_outstanding: 2 });
      if (pen === "only") return page([cashRow(8, { pen_only: true, cards: 0 })], 2, 1, { cash_burn: 1 });
      return page([cashRow(1)], 2, 1, { cash_burn: 1 });
    };
    renderCash();
    expect(screen.getByTestId("sf-pen-toggle")).toHaveTextContent("1 more is only in a Discovered pen");
    await userEvent.setup().click(screen.getByTestId("sf-pen-toggle"));
    expect(h.calls.some((c) => c.pen === "only" && c.section === "cash_burn" && c.enabled)).toBe(true);
    const penRows = within(screen.getByTestId("sf-pen-list")).getAllByTestId("sf-row");
    expect(penRows).toHaveLength(1);
    expect(penRows[0]).toHaveTextContent("$54,460,036 cash");
  });
});

describe("SharedFacts: Cash & burn, small first and the mid and large folded", () => {
  const sized = (n: number, tier: string | null, cap: number | null) =>
    cashRow(n, { cap_tier: tier, cap_usd: cap });
  beforeEach(() => {
    h.pages = (_o, pen, section, _flag, _sort, _order, _limit, sizeGroup) => {
      if (section !== "cash_burn") return page([], 0, 0, { cash_burn: 5 });
      const sizes = { small_caps: 3, rest: 2 };
      if (pen === "only") return EMPTY_PEN;
      if (sizeGroup === "rest") return page([sized(4, "mid", 5e9), sized(5, "large", 2e10)], 2, 0, { cash_burn: 5 }, {}, sizes);
      if (sizeGroup === "small_caps")
        return page([sized(1, "nano", 1.2e7), sized(2, "micro", 1e8), sized(3, null, null)], 3, 0, { cash_burn: 5 }, {}, sizes);
      return page([], 5, 0, { cash_burn: 5 }, {}, sizes);
    };
  });

  it("lists the small group smallest first, each row with a quiet tier chip and an approximate cap", () => {
    renderCash();
    const card = screen.getByTestId("sf-section-cash-burn");
    expect(screen.getByTestId("sf-section-cash-burn-count")).toHaveTextContent("3 owed");
    expect(
      h.calls.some((c) => c.section === "cash_burn" && c.sizeGroup === "small_caps" && c.sort === "size" && c.order === "asc"),
    ).toBe(true);
    const caps = within(card).getAllByTestId("sf-cap");
    expect(caps.map((c) => c.textContent)).toEqual(["nano~$12M", "micro~$100M", "size unknown"]);
    expect(caps[0]).toHaveAttribute("title", expect.stringMatching(/^approximate market cap/));
    for (const chip of within(card).getAllByTestId("sf-tier")) expect(chip.className).not.toMatch(/loud/);
    expect(within(card).getByRole("columnheader", { name: /^Size/ })).toHaveAttribute("aria-sort", "ascending");
  });

  it("says why a withheld cap is unknown: the short reason shown, the specific one on hover", () => {
    h.pages = (_o, pen, section) => {
      if (section !== "cash_burn" || pen === "only") return section === "cash_burn" ? EMPTY_PEN : page([], 0, 0, {});
      return page(
        [cashRow(1, { cap_gap: "basis_unsettled", cap_note: "a 1-for-10 split falls after the count" })],
        1,
        0,
        { cash_burn: 1 },
      );
    };
    renderCash();
    const cap = within(screen.getByTestId("sf-section-cash-burn")).getByTestId("sf-cap");
    expect(cap).toHaveTextContent("size unknown (share basis not settled)");
    expect(cap).toHaveAttribute(
      "title",
      "Market cap withheld: share basis not settled: a 1-for-10 split falls after the count",
    );
  });

  it("folds the mid and large companies in one quiet card, asked for only when opened, and closes in one click", async () => {
    renderCash();
    const toggle = screen.getByTestId("sf-rest-toggle");
    expect(toggle).toHaveTextContent(
      "2 mid and large companies: not needed for runway or cash-above-market-cap questions: show",
    );
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.getByTestId("sf-rest-card").querySelectorAll(".adm-loud")).toHaveLength(0);
    expect(h.calls.some((c) => c.sizeGroup === "rest")).toBe(false);
    const user = userEvent.setup();
    await user.click(toggle);
    expect(search().get("cbr.open")).toBe("1");
    const rows = within(screen.getByTestId("sf-rest-card")).getAllByTestId("sf-row");
    expect(rows.map((r) => r.textContent)).toEqual([expect.stringContaining("mid~$5.0B"), expect.stringContaining("large~$20.0B")]);
    expect(h.calls.some((c) => c.sizeGroup === "rest" && c.pen === "exclude" && c.sort === "size")).toBe(true);
    await user.click(screen.getByTestId("sf-rest-toggle"));
    expect(within(screen.getByTestId("sf-rest-card")).queryAllByTestId("sf-row")).toHaveLength(0);
    expect(search().get("cbr.open")).toBeNull();
  });

  it("the small card's pills count its own group (its own read), and the mid and large fold has none", async () => {
    const small = { cash_burn: [{ flag: "ytd-raw", count: 1 }], shares_outstanding: [] };
    const whole = { cash_burn: [{ flag: "ytd-raw", count: 3 }], shares_outstanding: [] };
    const sizes = { small_caps: 3, rest: 2 };
    h.pages = (_o, pen, section, _flag, _sort, _order, _limit, sizeGroup) => {
      if (section !== "cash_burn" || pen !== "exclude") return EMPTY_PEN;
      if (sizeGroup === "small_caps") return page([cashRow(1)], 3, 0, { cash_burn: 5 }, small, sizes);
      if (sizeGroup === "rest") return page([cashRow(4)], 2, 0, { cash_burn: 5 }, whole, sizes);
      return page([], 5, 0, { cash_burn: 5 }, whole, sizes);
    };
    renderCash();
    const card = screen.getByTestId("sf-section-cash-burn");
    expect(within(card).getByTestId("sf-pill-ytd-raw")).toHaveTextContent("1");
    expect(within(card).getByTestId("sf-pill-all")).toHaveTextContent("3");
    expect(
      h.calls.some((c) => c.sizeGroup === "small_caps" && c.offset === 0 && c.flag === null && c.sort === "size"),
    ).toBe(true);
    await userEvent.setup().click(screen.getByTestId("sf-rest-toggle"));
    expect(within(screen.getByTestId("sf-rest-card")).queryByTestId("sf-pill-ytd-raw")).toBeNull();
  });

  it("shows no fold when no mid or large company waits", () => {
    h.pages = (_o, pen, section) =>
      pen === "exclude" && section === "cash_burn" ? page([cashRow(1)], 1, 0, { cash_burn: 1 }) : EMPTY_PEN;
    renderCash();
    expect(screen.queryByTestId("sf-rest-card")).toBeNull();
  });

  it("Facts & flags reads its own section and shows no size column", () => {
    h.pages = (_o, pen, section) =>
      pen === "exclude" && section === "shares_outstanding"
        ? page([row(1, { cap_tier: "nano", cap_usd: 1e7 })], 1, 0, { shares_outstanding: 1 })
        : page([], 1, 0, { shares_outstanding: 1 });
    renderCard();
    expect(screen.queryAllByTestId("sf-cap")).toHaveLength(0);
    expect(h.calls.filter((c) => c.offset === 0 && c.pen === "exclude").every((c) => c.sizeGroup === "all")).toBe(true);
    expect(h.calls.some((c) => c.section === "facts")).toBe(true);
  });
});

describe("SharedFacts: a share count shown past the age limit (steward W3)", () => {
  it("says the value, its date, its age and the limit, and that it stays shown", () => {
    const aged = {
      value: { valid_from: "2025-05-30", shares: 10_000_000 },
      age_days: 549,
      limit_days: 548,
    } as unknown as Parameters<typeof agedWords>[0];
    expect(agedWords(aged, false)).toBe(
      "10,000,000 shares, dated 2025-05-30, is 549 days old, past the 548-day limit; it stays shown until a newer count",
    );
    expect(agedWords(aged)).toMatch(/^share count: 10,000,000 shares/);
    expect(flagPillLabel("past-age-limit")).toBe("past the age limit");
  });
});

const vendorCheck = (outcome: "agrees" | "differs"): components["schemas"]["VendorShareCheckOut"] => ({
  vendor: "Massive.com",
  symbol: "T1",
  read_on: "2026-11-14",
  listed: true,
  type: "CS",
  active: true,
  weighted_shares: 10000000,
  threshold_pct: 1,
  shown: {
    outcome,
    stored_shares: outcome === "differs" ? 12345678 : 10000000,
    shares_per_ads: null,
    split_factor: 1,
    stored_in_vendor_units: outcome === "differs" ? 12345678 : 10000000,
    gap_pct: outcome === "differs" ? 23.45678 : 0,
    kind: null,
    reason: null,
  },
  candidate: null,
});

describe("SharedFacts: Massive.com's reference on a share-count row", () => {
  it("folds it on the rows that have a reading, badges only the one that differs, and never a cash row", async () => {
    const sc = { shares_outstanding: 3, cash_burn: 1 };
    h.pages = (_o, pen, section) => {
      if (pen !== "exclude") return EMPTY_PEN;
      if (section === "shares_outstanding") {
        return page(
          [row(1, { vendor_check: vendorCheck("differs") }), row(2, { vendor_check: vendorCheck("agrees") }), row(3)],
          3,
          0,
          sc,
        );
      }
      if (section === "cash_burn") return page([cashRow(4, { vendor_check: vendorCheck("differs") })], 1, 0, sc);
      return page([], 4, 0, sc);
    };
    renderBoth();
    const rows = within(screen.getByTestId("sf-section-shares")).getAllByTestId("sf-row");
    expect(rows).toHaveLength(3); // nothing hidden or removed (WB#2)
    expect(within(rows[0]).getByTestId("vendor-gap")).toHaveTextContent("23.5% above Massive.com");
    expect(within(rows[1]).queryByTestId("vendor-gap")).toBeNull(); // agreement is quiet text in the fold (WB#3)
    expect(within(rows[1]).getByTestId("vendor-line")).toHaveTextContent("Equals the value shown today.");
    expect(within(rows[2]).queryByTestId("vendor-evidence")).toBeNull(); // never read: no fold
    const fold = within(rows[0]).getByTestId("adm-evidence") as HTMLDetailsElement;
    expect(fold.open).toBe(false);
    await userEvent.click(within(fold).getByText("Evidence · Massive.com's reference"));
    expect(fold.open).toBe(true);
    expect(search().get("company")).toBeNull(); // the fold's click is its own: the panel stays shut
    expect(within(screen.getByTestId("sf-section-cash-burn")).queryByTestId("vendor-evidence")).toBeNull();
  });
});

describe("SharedFacts: decided rows stay, grayed, until the view changes (WB#2)", () => {
  // the server's page: rows `ids` of the Share count section, its count `n`
  let shares: { ids: number[]; n: number };
  beforeEach(() => {
    shares = { ids: [1, 2, 3], n: 3 };
    h.pages = (_o, pen, section) => {
      if (pen !== "exclude") return EMPTY_PEN;
      const sc = { shares_outstanding: shares.n };
      const items = shares.ids.map((n) => row(n));
      return section === "shares_outstanding" ? page(items, shares.n, 0, sc) : page([], shares.n, 0, sc);
    };
  });

  const card = () => screen.getByTestId("sf-section-shares");
  const rows = () => within(card()).getAllByTestId("sf-row");
  const tickers = () => rows().map((r) => within(r).getAllByRole("cell")[0].textContent);

  it("a company decided in the panel keeps its row, quiet, and ↓ lands on the next row; others slide in below", async () => {
    renderCard();
    const user = userEvent.setup();
    await user.click(rows()[1]); // open T2 in the panel
    expect(search().get("company")).toBe(ID(2));

    // the steward decides T2: the write is recorded and the queue re-reads without it; T4 slides up from page 2
    h.recent = [{ securityId: ID(2), at: Date.now() }];
    shares = { ids: [1, 3, 4], n: 3 };
    rows()[1].focus();
    fireEvent.keyDown(rows()[1], { key: "ArrowDown" });

    expect(tickers()).toEqual(["T1", "T2", "T3", "T4"]);
    const decided = rows()[1];
    expect(decided).toHaveAttribute("data-left", "decided");
    expect(decided.className).toContain("sf-left");
    expect(within(decided).getByTestId("sf-left")).toHaveTextContent("decided just now");
    // quiet: no loud class anywhere on the row
    expect(decided.querySelector(".adm-loud")).toBeNull();
    // ↓ landed on the row below the decided one, and the panel followed
    expect(search().get("company")).toBe(ID(3));
    expect(rows()[2]).toHaveAttribute("aria-selected", "true");
    // the header keeps the server's count
    expect(within(card()).getByTestId("sf-section-shares-count")).toHaveTextContent("3 owed");

    // the decided row is still clickable
    await user.click(decided);
    expect(search().get("company")).toBe(ID(2));
  });

  it("a held row drops Massive.com's badge and fold: they were about a value no longer shown", async () => {
    h.pages = (_o, pen, section) => {
      if (pen !== "exclude") return EMPTY_PEN;
      const sc = { shares_outstanding: shares.n };
      const items = shares.ids.map((n) => row(n, { vendor_check: vendorCheck("differs") }));
      return section === "shares_outstanding" ? page(items, shares.n, 0, sc) : page([], shares.n, 0, sc);
    };
    renderCard();
    const user = userEvent.setup();
    expect(within(rows()[1]).getByTestId("vendor-gap")).toHaveTextContent("23.5% above Massive.com");
    await user.click(rows()[1]);
    // the steward fixes T2: it leaves the server's page and its row is held, grayed
    h.recent = [{ securityId: ID(2), at: Date.now() }];
    shares = { ids: [1, 3], n: 2 };
    rows()[1].focus();
    fireEvent.keyDown(rows()[1], { key: "ArrowDown" });
    const held = rows()[1];
    expect(held).toHaveAttribute("data-left", "decided");
    expect(within(held).queryByTestId("vendor-gap")).toBeNull();
    expect(within(held).queryByTestId("vendor-evidence")).toBeNull();
    expect(held.querySelector(".adm-badge")).toBeNull();
    // the rows still on the page keep theirs
    expect(within(rows()[0]).getByTestId("vendor-gap")).toBeInTheDocument();
    expect(within(rows()[2]).getByTestId("vendor-evidence")).toBeInTheDocument();
  });

  it("a row that left with no write on it says it moved off this page", async () => {
    renderCard();
    const user = userEvent.setup();
    shares = { ids: [2, 3], n: 2 };
    await user.click(rows()[2]); // any re-render
    expect(tickers()).toEqual(["T1", "T2", "T3"]);
    expect(within(rows()[0]).getByTestId("sf-left")).toHaveTextContent("moved off this page");
  });

  it("a view change (sort, page, filter or size) lets go of the held rows", async () => {
    renderCard();
    const user = userEvent.setup();
    h.recent = [{ securityId: ID(2), at: Date.now() }];
    shares = { ids: [1, 3], n: 2 };
    await user.click(rows()[0]);
    expect(tickers()).toEqual(["T1", "T2", "T3"]);
    await user.click(within(card()).getByRole("button", { name: /Ticker/ }));
    expect(tickers()).toEqual(["T1", "T3"]);
    expect(within(card()).queryByTestId("sf-left")).toBeNull();
  });

  it("a card the steward emptied stays for its grayed rows, its count quiet", async () => {
    shares = { ids: [5], n: 1 };
    renderCard();
    const user = userEvent.setup();
    await user.click(rows()[0]);
    h.recent = [{ securityId: ID(5), at: Date.now() }];
    shares = { ids: [], n: 0 };
    await user.click(rows()[0]); // closes the panel: a re-render
    expect(card()).toBeInTheDocument();
    expect(within(card()).getByTestId("sf-section-shares-count")).toHaveTextContent("nothing owed now");
    expect(within(card()).getByTestId("sf-section-shares-count").className).not.toMatch(/loud/);
    expect(within(rows()[0]).getByTestId("sf-left")).toHaveTextContent("decided just now");
  });
});

describe("SharedFacts: the side panel's keyboard (↑ / ↓ through one card)", () => {
  const manyShares = (from: number, n: number) => Array.from({ length: n }, (_, i) => row(from + i));
  beforeEach(() => {
    const sc = { shares_outstanding: 60, cash_burn: 1 };
    h.pages = (offset, pen, section, _flag, _sort, _order, limit) => {
      if (pen !== "exclude") return EMPTY_PEN;
      if (section === "shares_outstanding") {
        return page(manyShares(offset + 1, Math.min(limit, Math.max(0, 60 - offset))), 60, 0, sc);
      }
      if (section === "cash_burn") return page([cashRow(100)], 1, 0, sc);
      return page([], 61, 0, sc);
    };
  });

  const card = () => screen.getByTestId("sf-section-shares");
  const rowsOf = () => within(card()).getAllByTestId("sf-row");

  it("Enter opens the focused row, ↓ / ↑ move the focus and the panel within the card, Enter again closes", () => {
    renderCard();
    const first = rowsOf()[0];
    first.focus();
    fireEvent.keyDown(first, { key: "Enter" });
    expect(search().get("company")).toBe(ID(1));
    fireEvent.keyDown(first, { key: "ArrowDown" });
    expect(document.activeElement).toBe(rowsOf()[1]);
    expect(search().get("company")).toBe(ID(2));
    fireEvent.keyDown(rowsOf()[1], { key: "ArrowUp" });
    expect(search().get("company")).toBe(ID(1));
    // the first row of the first page: nothing further up
    fireEvent.keyDown(rowsOf()[0], { key: "ArrowUp" });
    expect(search().get("company")).toBe(ID(1));
    fireEvent.keyDown(rowsOf()[0], { key: "Enter" });
    expect(search().get("company")).toBeNull();
  });

  it("with the panel closed, ↓ only moves the focus", () => {
    renderCard();
    rowsOf()[0].focus();
    fireEvent.keyDown(rowsOf()[0], { key: "ArrowDown" });
    expect(document.activeElement).toBe(rowsOf()[1]);
    expect(search().get("company")).toBeNull();
  });

  it("↓ on a page's last row steps onto the next page's first row, and ↑ back onto the last row", () => {
    renderCard(`/admin/facts-flags?company=${ID(25)}&from=sc`);
    const last = rowsOf()[24];
    expect(last).toHaveAttribute("aria-selected", "true");
    last.focus();
    fireEvent.keyDown(last, { key: "ArrowDown" });
    expect(search().get("sc.page")).toBe("2");
    expect(search().get("company")).toBe(ID(26));
    expect(document.activeElement).toBe(rowsOf()[0]);
    fireEvent.keyDown(rowsOf()[0], { key: "ArrowUp" });
    expect(search().get("sc.page")).toBeNull();
    expect(search().get("company")).toBe(ID(25));
    expect(document.activeElement).toBe(rowsOf()[24]);
  });

  it("the last row of the whole list goes nowhere", () => {
    renderCard(`/admin/facts-flags?sc.page=3&company=${ID(60)}&from=sc`);
    const rows = rowsOf();
    expect(rows).toHaveLength(10);
    rows[9].focus();
    fireEvent.keyDown(rows[9], { key: "ArrowDown" });
    expect(search().get("sc.page")).toBe("3");
    expect(search().get("company")).toBe(ID(60));
  });

  it("a panel opened from another card does not step this one", () => {
    renderCard(`/admin/facts-flags?company=${ID(1)}&from=cb`);
    expect(rowsOf()[0]).toHaveAttribute("aria-selected", "false");
    rowsOf()[0].focus();
    fireEvent.keyDown(rowsOf()[0], { key: "ArrowDown" });
    expect(search().get("company")).toBe(ID(1));
    expect(search().get("from")).toBe("cb");
  });
});
