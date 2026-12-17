import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { SharedFacts } from "../SharedFacts";

// W5f + separate cards: User flags renders as its own `.adm-card` (only when > 0, after Share count and before Cash
// and burn), saying "1 open flag" / "N open flags" (count only — never user email or note) without redundant
// "from a user" wording. A company with both open user flags and a waiting value appears in both cards, each showing
// only its own item. In the folded Discovered-pen-only mixed card, user flags keep "1 flag from a user" / "N flags
// from users".

interface MockRow {
  security_id: string;
  ticker: string;
  name: string;
  cards: number;
  pen_only: boolean;
  waiting_since: string;
  shares: Record<string, unknown> | null;
  cash_burn: Record<string, unknown> | null;
  open_flags: number;
  open_findings?: number;
}

const h = vi.hoisted(() => ({
  items: [] as MockRow[],
  penItems: [] as MockRow[],
}));

vi.mock("../../api/hooks", () => ({
  // the "Massive.com disagrees" card is its own read (VendorCheck.test.tsx); here it never answers
  useVendorDisagrees: () => ({ data: undefined, isLoading: true, isError: false, error: null }),
  useReplacedStewardValues: () => ({ data: undefined, isLoading: true, isError: false, error: null }),
  useShareAudit: () => ({ data: undefined, isLoading: true, isError: false, error: null }),
  useShareAuditRows: () => ({ data: undefined, isLoading: true, isError: false, error: null }),
  useRaiseAuditFindings: () => ({ mutate: () => {}, isPending: false, isError: false, data: undefined, error: null }),
  usePlatformQueue: (_o: number, pen: string, enabled = true, section = "all") => {
    if (!enabled) return { data: undefined, isLoading: false, isError: false, error: null };
    const section_counts = {
      // each company once: one with a share count, a flag or a finding (the mocks' flags are all on share counts)
      facts: h.items.filter(
        (i) => i.shares != null || i.open_flags > 0 || (i.open_findings ?? 0) > 0,
      ).length,
      user_flags: h.items.filter((i) => i.open_flags > 0).length,
      audit_findings: h.items.filter((i) => (i.open_findings ?? 0) > 0).length,
      cash_burn: h.items.filter((i) => i.cash_burn != null).length,
      shares_outstanding: h.items.filter((i) => i.shares != null).length,
    };
    const flag_counts = { cash_burn: [], shares_outstanding: [] };
    if (pen === "only") {
      return {
        data: {
          items: h.penItems,
          total: h.items.length + h.penItems.length,
          pen_only_total: h.penItems.length,
          section_counts,
          flag_counts,
        },
        isLoading: false,
        isError: false,
        error: null,
      };
    }
    const filtered =
      section === "user_flags"
        ? h.items.filter((i) => i.open_flags > 0)
        : section === "audit_findings"
          ? h.items.filter((i) => (i.open_findings ?? 0) > 0)
          : section === "cash_burn"
          ? h.items.filter((i) => i.cash_burn != null)
          : section === "shares_outstanding"
            ? h.items.filter((i) => i.shares != null)
            : h.items;
    return {
      data: {
        items: filtered,
        total: filtered.length + (section === "all" || section === "facts" ? h.penItems.length : 0),
        pen_only_total: section === "all" || section === "facts" ? h.penItems.length : 0,
        section_counts,
        flag_counts,
      },
      isLoading: false,
      isError: false,
      error: null,
    };
  },
  useResolveSecurities: () => ({ data: undefined, isFetching: false, isError: false, error: null }),
  useRecentCompanyWrites: () => [],
}));

const ID = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`;

const row = (n: number, over: Partial<MockRow> = {}): MockRow => ({
  security_id: ID(n),
  ticker: `T${n}`,
  name: `Company ${n}`,
  cards: 1,
  pen_only: false,
  waiting_since: "2026-11-12T00:00:00Z",
  shares: null,
  cash_burn: null,
  open_flags: 0,
  ...over,
});

function Where() {
  const loc = useLocation();
  return <span data-testid="where">{loc.pathname + loc.search}</span>;
}

beforeEach(() => {
  h.items = [];
  h.penItems = [];
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-11-15T12:00:00Z"));
});
afterEach(() => vi.useRealTimers());

function renderCard() {
  render(
    <MemoryRouter initialEntries={["/admin/facts-flags"]}>
      <SharedFacts />
      <Where />
    </MemoryRouter>,
  );
}

describe("the queue cards: User flags card", () => {
  it("renders Share count card before User flags card, says '1 open flag' / '3 open flags', and isolates each item", () => {
    h.items = [
      row(1, { open_flags: 1 }),
      row(2, {
        open_flags: 3,
        shares: {
          state: "awaiting_steward",
          candidate: {
            id: ID(900),
            security_id: ID(2),
            fact_type: "shares_outstanding",
            outcome: "flag",
            flags: [],
            passages_unreadable: 0,
            recorded_at: "2026-11-01T00:00:00Z",
            shares: 1000,
            event_date: "2026-09-30",
          },
          value: null,
        },
      }),
    ];
    renderCard();
    const shCard = screen.getByTestId("sf-section-shares");
    const ufCard = screen.getByTestId("sf-section-user-flags");
    // Share count sits above User flags
    expect(shCard.compareDocumentPosition(ufCard) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(ufCard.tagName).toBe("SECTION");
    expect(ufCard.className).toContain("adm-card");
    const ufCount = within(ufCard).getByTestId("sf-section-user-flags-count");
    expect(ufCount).toHaveTextContent("2 owed");
    expect(ufCount.className).toContain("adm-loud");
    // No flag filter pills on User flags
    expect(within(ufCard).queryByTestId("sf-section-user-flags-pills")).toBeNull();

    const [a, b] = within(ufCard).getAllByTestId("sf-row");
    expect(a).toHaveTextContent("1 open flag");
    expect(a).not.toHaveTextContent("from a user");
    expect(b).toHaveTextContent("3 open flags");
    expect(b).not.toHaveTextContent("from users");
    expect(b).not.toHaveTextContent("1,000 shares");

    const shRow = within(shCard).getByTestId("sf-row");
    expect(shRow).toHaveTextContent("T2");
    expect(shRow).toHaveTextContent("1,000 shares, dated 2026-09-30");
    expect(shRow).not.toHaveTextContent("open flag");
  });

  it("hides the User flags card when no company has open flags", () => {
    h.items = [
      row(1, {
        open_flags: 0,
        shares: {
          state: "awaiting_steward",
          candidate: {
            id: ID(901),
            security_id: ID(1),
            fact_type: "shares_outstanding",
            outcome: "flag",
            flags: [],
            passages_unreadable: 0,
            recorded_at: "2026-11-01T00:00:00Z",
            shares: 5000,
            event_date: "2026-09-30",
          },
          value: null,
        },
      }),
    ];
    renderCard();
    expect(screen.queryByTestId("sf-section-user-flags")).toBeNull();
    expect(within(screen.getByTestId("sf-section-shares")).getByTestId("sf-row")).not.toHaveTextContent(/flag/i);
  });

  it("renders a flag-only company (both values null) in User flags card; a click opens it in the side panel", async () => {
    h.items = [row(7, { open_flags: 2 })];
    renderCard();
    const ufCard = screen.getByTestId("sf-section-user-flags");
    const r = within(ufCard).getByTestId("sf-row");
    expect(within(r).getByRole("link", { name: "T7" })).toBeInTheDocument();
    expect(within(r).getByRole("link", { name: "Company 7" })).toBeInTheDocument();
    expect(r).toHaveTextContent("2 open flags");
    expect(within(ufCard).getByTestId("sf-section-user-flags-count")).toHaveTextContent("1 owed");
    await userEvent.setup({ advanceTimers: vi.advanceTimersByTime }).click(within(r).getByRole("link", { name: "T7" }));
    expect(screen.getByTestId("where")).toHaveTextContent(`company=${ID(7)}&from=uf`);
  });

  it("keeps '1 flag from a user' / '2 flags from users' inside the mixed Discovered-pen-only card", async () => {
    h.penItems = [row(8, { pen_only: true, open_flags: 1 }), row(9, { pen_only: true, open_flags: 2 })];
    renderCard();
    await userEvent.setup({ advanceTimers: vi.advanceTimersByTime }).click(screen.getByTestId("sf-pen-toggle"));
    const [r1, r2] = within(screen.getByTestId("sf-pen-list")).getAllByTestId("sf-row");
    expect(r1).toHaveTextContent("1 flag from a user");
    expect(r2).toHaveTextContent("2 flags from users");
  });
});

describe("the queue cards: Audit findings card (0228)", () => {
  it("renders its own card after User flags, counts findings only, never says 'user', and no Cash and burn card follows", () => {
    h.items = [
      row(1, { open_flags: 1 }),
      row(2, { open_findings: 1 }),
      row(3, { open_findings: 2 }),
      row(4, {
        cash_burn: {
          state: "awaiting_steward",
          candidate: {
            id: ID(902),
            security_id: ID(4),
            fact_type: "cash_burn",
            outcome: "flag",
            flags: [],
            passages_unreadable: 0,
            recorded_at: "2026-11-01T00:00:00Z",
            event_date: "2026-09-30",
          },
          value: null,
        },
      }),
    ];
    renderCard();
    const uf = screen.getByTestId("sf-section-user-flags");
    const af = screen.getByTestId("sf-section-audit-findings");
    expect(uf.compareDocumentPosition(af) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    // cash and burn is the Cash & burn tab's (SharedFacts.test.tsx)
    expect(screen.queryByTestId("sf-section-cash-burn")).toBeNull();
    // styled like its siblings: an .adm-card section with one loud "N owed" count, no flag pills
    expect(af.tagName).toBe("SECTION");
    expect(af.className).toContain("adm-card");
    expect(af).toHaveTextContent("Audit findings");
    const count = within(af).getByTestId("sf-section-audit-findings-count");
    expect(count).toHaveTextContent("2 owed");
    expect(count.className).toContain("adm-loud");
    expect(within(af).queryByTestId("sf-section-audit-findings-pills")).toBeNull();
    const [a, b] = within(af).getAllByTestId("sf-row");
    expect(a).toHaveTextContent("1 open finding");
    expect(b).toHaveTextContent("2 open findings");
    expect(af).not.toHaveTextContent(/user/i);
    // the User flags card counts the user's flag alone
    expect(within(uf).getByTestId("sf-section-user-flags-count")).toHaveTextContent("1 owed");
    expect(within(uf).getAllByTestId("sf-row")).toHaveLength(1);
  });

  it("opens a finding's company with the card's own URL prefix", async () => {
    h.items = [row(5, { open_findings: 1 })];
    renderCard();
    const r = within(screen.getByTestId("sf-section-audit-findings")).getByTestId("sf-row");
    await userEvent.setup({ advanceTimers: vi.advanceTimersByTime }).click(within(r).getByRole("link", { name: "T5" }));
    expect(screen.getByTestId("where")).toHaveTextContent(`company=${ID(5)}&from=af`);
  });

  it("says '1 audit finding' / '2 audit findings' inside the mixed Discovered-pen-only card", async () => {
    h.penItems = [row(8, { pen_only: true, open_findings: 1 }), row(9, { pen_only: true, open_findings: 2 })];
    renderCard();
    await userEvent.setup({ advanceTimers: vi.advanceTimersByTime }).click(screen.getByTestId("sf-pen-toggle"));
    const [r1, r2] = within(screen.getByTestId("sf-pen-list")).getAllByTestId("sf-row");
    expect(r1).toHaveTextContent("1 audit finding");
    expect(r2).toHaveTextContent("2 audit findings");
    expect(r1).not.toHaveTextContent("from a user");
  });
});
