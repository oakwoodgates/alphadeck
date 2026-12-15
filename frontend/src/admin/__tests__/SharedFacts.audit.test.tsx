import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { SharedFacts } from "../SharedFacts";

// The share-count audit on the Audit findings card (AuditRun.tsx), over mocked hooks: the header line in the server's
// words, "May show a wrong number (N)" (owed: it joins the card's count) with its button, a changed value kept in the
// list grayed (WB#2), and the two quiet folds, collapsed by default and never a badge (WB#3). Generic fixture: T1..T5.

const ID = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`;

const auditRow = (n: number, over: Record<string, unknown> = {}) => ({
  security_id: ID(n),
  ticker: `T${n}`,
  name: `Company ${n}`,
  value_text: "64,000,000 (ADS 1:1)",
  as_of: "2025-12-31",
  set_by: "machine",
  reason: "the stored ADS ratio of 1 has evidence against it in the filing",
  evidence: "ads-one-unproven: a fraction word",
  needs_reader: [],
  unaudited: [],
  changed: false,
  user_flag: false,
  ...over,
});

const RUN = {
  state: "ok",
  ran_at: "2026-12-14T04:05:00Z",
  market_day: "2026-12-13",
  code_sha: "abc1234",
  stale: false,
  summary: "The share-count audit last ran 2026-12-13 23:05 EST: 40 share counts checked; 1 may show a wrong number.",
  counts: { audited: 40, loud: 5, must_see: 2, needs_reader: 1, quiet: 2, unaudited: 2, kept: 0 },
  must_see: [auditRow(1), auditRow(2, { changed: true })],
  must_see_total: 1,
  must_see_changed: 1,
  must_see_with_finding: 0,
  needs_reader: [auditRow(3, { reason: null, needs_reader: ["the value is one class of a cover that prints several"] })],
  unaudited: [
    auditRow(4, { reason: null, unaudited: ["companyfacts/CIK0000000004.json not cached"] }),
    auditRow(5, { reason: null, unaudited: ["no CIK"] }),
  ],
};

const h = vi.hoisted(() => ({
  run: undefined as unknown,
  runError: null as unknown,
  mustSee: 1,
  mutate: vi.fn(),
  raised: undefined as unknown,
}));

vi.mock("../../api/hooks", () => ({
  useVendorDisagrees: () => ({ data: undefined, isLoading: true, isError: false, error: null }),
  useShareAudit: () => ({
    data: h.run,
    isLoading: h.run === undefined && h.runError === null,
    isError: h.runError !== null,
    error: h.runError,
  }),
  useRaiseAuditFindings: () => ({ mutate: h.mutate, isPending: false, isError: false, data: h.raised, error: null }),
  usePlatformQueue: (_o: number, _pen: string, enabled = true) => {
    if (!enabled) return { data: undefined, isLoading: false, isError: false, error: null };
    return {
      data: {
        items: [],
        total: 0,
        pen_only_total: 0,
        section_counts: {
          facts: h.mustSee,
          user_flags: 0,
          audit_findings: 0,
          superseded_findings: 0,
          audit_must_see: h.mustSee,
          cash_burn: 0,
          shares_outstanding: 0,
        },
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

function Where() {
  const loc = useLocation();
  return <span data-testid="where">{loc.pathname + loc.search}</span>;
}

function renderTab() {
  render(
    <MemoryRouter initialEntries={["/admin/facts-flags"]}>
      <SharedFacts />
      <Where />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  h.run = RUN;
  h.runError = null;
  h.mustSee = 1;
  h.mutate.mockReset();
  h.raised = undefined;
});

describe("the Audit findings card: the share-count audit", () => {
  it("says when it ran, owes the must-see value and lists it with its reason", () => {
    renderTab();
    const card = screen.getByTestId("sf-section-audit-findings");
    expect(within(card).getByTestId("sf-audit-summary")).toHaveTextContent(RUN.summary);
    expect(within(card).getByTestId("sf-section-audit-findings-count")).toHaveTextContent("1 owed");
    const list = within(card).getByTestId("sf-audit-must-see");
    expect(list).toHaveTextContent("May show a wrong number (1)");
    const rows = within(list).getAllByTestId("sf-audit-must-see-row");
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent("T1 Company 1: shown 64,000,000 (ADS 1:1), dated 2025-12-31.");
    expect(within(rows[0]).getByTestId("sf-audit-reason")).toHaveTextContent(
      "May be wrong: the stored ADS ratio of 1 has evidence against it in the filing.",
    );
    // a value changed since the audit stays listed, grayed, and says why (never owed)
    expect(rows[1]).toHaveAttribute("data-changed", "true");
    expect(within(rows[1]).getByTestId("sf-audit-changed")).toHaveTextContent("has changed since the audit");
  });

  it("raises the list as findings with one click, and the company link opens the side panel", async () => {
    renderTab();
    const user = userEvent.setup();
    await user.click(screen.getByTestId("sf-audit-raise"));
    expect(h.mutate).toHaveBeenCalledTimes(1);
    await user.click(within(screen.getByTestId("sf-audit-must-see")).getByRole("link", { name: "T1" }));
    expect(screen.getByTestId("where")).toHaveTextContent(`company=${ID(1)}`);
  });

  it("shows what the raise did", () => {
    h.raised = { raised: 1, skipped_user_flag: 0, skipped_finding: 0, skipped_changed: 0, stopped: null,
                 summary: "Raised 1 audit finding under your account." };  // prettier-ignore
    renderTab();
    expect(screen.getByTestId("sf-audit-raised")).toHaveTextContent("Raised 1 audit finding under your account.");
  });

  it("keeps the two quiet folds collapsed, with no badge, and opens each on a click", async () => {
    renderTab();
    const reader = screen.getByTestId("sf-audit-reader");
    const unaudited = screen.getByTestId("sf-audit-unaudited");
    expect(reader).toHaveTextContent("Needs a reader (1): show");
    expect(unaudited).toHaveTextContent("Could not be checked (2): show");
    expect(within(reader).queryAllByTestId("sf-audit-reader-row")).toHaveLength(0);
    expect(reader.querySelector(".adm-loud")).toBeNull();
    await userEvent.setup().click(within(unaudited).getByTestId("sf-audit-unaudited-toggle"));
    const rows = within(unaudited).getAllByTestId("sf-audit-unaudited-row");
    expect(rows.map((r) => r.textContent)).toEqual([
      "T4 Company 4: 64,000,000 (ADS 1:1), dated 2025-12-31. companyfacts/CIK0000000004.json not cached",
      "T5 Company 5: 64,000,000 (ADS 1:1), dated 2025-12-31. no CIK",
    ]);
  });

  it("says plainly when the audit has not run, with no badge", () => {
    h.mustSee = 0;
    h.run = { ...RUN, state: "missing", stale: true, summary: "The share-count audit has not run yet: no stored run was found.",
              counts: null, must_see: [], must_see_total: 0, must_see_changed: 0, needs_reader: [], unaudited: [] };  // prettier-ignore
    renderTab();
    const card = screen.getByTestId("sf-section-audit-findings");
    expect(within(card).getByTestId("sf-audit-summary")).toHaveTextContent("has not run yet");
    expect(within(card).getByTestId("sf-section-audit-findings-count")).toHaveTextContent("nothing owed now");
    expect(within(card).getByTestId("sf-audit-must-see-empty")).toHaveTextContent("No list until the audit runs.");
    expect(within(card).queryByTestId("sf-audit-raise")).toBeNull();
  });

  it("a fresh run that found nothing is one quiet line in the calm card", () => {
    h.mustSee = 0;
    h.run = { ...RUN, must_see: [], must_see_total: 0, must_see_changed: 0, needs_reader: [], unaudited: [],
              summary: "The share-count audit last ran 2026-12-13 23:05 EST: 40 share counts checked." };  // prettier-ignore
    renderTab();
    expect(screen.queryByTestId("sf-section-audit-findings")).toBeNull();
    expect(screen.getByText("Nothing awaits you here")).toBeInTheDocument();
    expect(screen.getByTestId("sf-audit-summary")).toHaveTextContent("40 share counts checked");
  });

  it("says so when the audit's read fails, and while it loads", () => {
    h.runError = { detail: "The database cannot be reached right now." };
    h.run = undefined;
    h.mustSee = 0;
    renderTab();
    expect(screen.getByTestId("sf-audit-error")).toHaveTextContent("cannot be read");
  });
});
