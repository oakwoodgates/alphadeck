import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { SharedFacts, supersededWords } from "../SharedFacts";

// An audit finding on a share count since replaced (the server's `superseded_findings` section): listed on the
// Audit findings card in its own quiet fold, "On a value since replaced (N)", collapsed by default, muted, never a
// badge and never owed (WB#2 keep it visible, WB#3 honest loudness). Opened, each row says the value the finding was
// about and the value shown now.

interface MockRow {
  security_id: string;
  ticker: string;
  name: string;
  cards: number;
  pen_only: boolean;
  waiting_since: string;
  shares: null;
  cash_burn: null;
  open_flags: number;
  open_findings: number;
  superseded_findings: Record<string, unknown>[];
}

const h = vi.hoisted(() => ({ items: [] as MockRow[] }));

vi.mock("../../api/hooks", () => ({
  useVendorDisagrees: () => ({ data: undefined, isLoading: true, isError: false, error: null }),
  useReplacedStewardValues: () => ({ data: undefined, isLoading: true, isError: false, error: null }),
  useShareAudit: () => ({ data: undefined, isLoading: true, isError: false, error: null }),
  useShareAuditRows: () => ({ data: undefined, isLoading: true, isError: false, error: null }),
  useRaiseAuditFindings: () => ({ mutate: () => {}, isPending: false, isError: false, data: undefined, error: null }),
  usePlatformQueue: (_o: number, _pen: string, enabled = true, section = "all") => {
    if (!enabled) return { data: undefined, isLoading: false, isError: false, error: null };
    const current = h.items.filter((i) => i.open_findings > 0);
    const replaced = h.items.filter((i) => i.superseded_findings.length > 0);
    const section_counts = {
      facts: current.length,
      user_flags: 0,
      audit_findings: current.length,
      superseded_findings: replaced.length,
      cash_burn: 0,
      shares_outstanding: 0,
    };
    const items =
      section === "audit_findings" ? current : section === "superseded_findings" ? replaced : h.items;
    return {
      data: {
        items,
        total: items.length,
        pen_only_total: 0,
        section_counts,
        flag_counts: { cash_burn: [], shares_outstanding: [] },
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

const value = (n: number, shares: number, validFrom: string) => ({
  id: ID(n),
  valid_from: validFrom,
  recorded_at: `${validFrom}T00:00:00Z`,
  shares,
});

const SUPERSEDED = {
  opened_at: "2026-12-02T15:00:00Z",
  seen_value: { ...value(500, 10_000_000, "2026-03-31"), set_aside: false },
  shown_value: value(501, 12_000_000, "2026-12-09"),
};

const row = (n: number, over: Partial<MockRow> = {}): MockRow => ({
  security_id: ID(n),
  ticker: `T${n}`,
  name: `Company ${n}`,
  cards: 1,
  pen_only: false,
  waiting_since: "2026-12-02T15:00:00Z",
  shares: null,
  cash_burn: null,
  open_flags: 0,
  open_findings: 0,
  superseded_findings: [],
  ...over,
});

function Where() {
  const loc = useLocation();
  return <span data-testid="where">{loc.pathname + loc.search}</span>;
}

beforeEach(() => {
  h.items = [];
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-12-14T12:00:00Z"));
});
afterEach(() => vi.useRealTimers());

function renderCard(path = "/admin/facts-flags") {
  render(
    <MemoryRouter initialEntries={[path]}>
      <SharedFacts />
      <Where />
    </MemoryRouter>,
  );
}

describe("the Audit findings card: findings on a value since replaced", () => {
  it("says the value it was about and the value shown now", () => {
    expect(supersededWords(SUPERSEDED as never)).toBe(
      "a finding raised 2026-12-02 about 10,000,000 shares, dated 2026-03-31; shown now: 12,000,000 shares, " +
        "dated 2026-12-09",
    );
    expect(supersededWords({ opened_at: "2026-12-02T15:00:00Z" } as never)).toBe(
      "a finding raised 2026-12-02 about a value no longer on file; shown now: no share count",
    );
  });

  it("folds them quietly under the card, collapsed with its count, never owed and never a badge", async () => {
    h.items = [row(1, { open_findings: 1 }), row(2, { superseded_findings: [SUPERSEDED] })];
    renderCard();
    const card = screen.getByTestId("sf-section-audit-findings");
    // the owed count is the finding on the value shown only
    expect(within(card).getByTestId("sf-section-audit-findings-count")).toHaveTextContent("1 owed");
    const fold = within(card).getByTestId("sf-superseded");
    expect(fold).toHaveClass("adm-quiet");
    expect(fold.querySelector(".adm-loud")).toBeNull();
    const toggle = within(fold).getByTestId("sf-superseded-toggle");
    expect(toggle).toHaveTextContent("On a value since replaced (1): show");
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(within(fold).queryByText("T2")).toBeNull(); // collapsed: no rows asked for

    await userEvent.click(toggle);
    expect(toggle).toHaveTextContent("On a value since replaced (1): hide");
    expect(screen.getByTestId("where")).toHaveTextContent("afs.open=1");
    expect(within(fold).getByText("T2")).toBeInTheDocument();
    expect(
      within(fold).getByText(/about 10,000,000 shares, dated 2026-03-31; shown now: 12,000,000 shares/),
    ).toBeInTheDocument();

    await userEvent.click(toggle); // the inverse, one click (WB#1)
    expect(within(fold).queryByText("T2")).toBeNull();
    expect(screen.getByTestId("where")).not.toHaveTextContent("afs.open");
  });

  it("keeps the card when only findings on replaced values are open: nothing owed, the fold still there", () => {
    h.items = [row(2, { superseded_findings: [SUPERSEDED] })];
    renderCard();
    const card = screen.getByTestId("sf-section-audit-findings");
    expect(within(card).getByTestId("sf-section-audit-findings-count")).toHaveTextContent("nothing owed now");
    expect(within(card).getByTestId("sf-superseded-toggle")).toHaveTextContent(
      "On a value since replaced (1): show",
    );
  });

  it("shows no fold when no finding is on a replaced value", () => {
    h.items = [row(1, { open_findings: 1 })];
    renderCard();
    expect(screen.queryByTestId("sf-superseded")).toBeNull();
  });
});
