import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { SharedFacts } from "../SharedFacts";

// The share-count audit on the Audit findings card (AuditRun.tsx), over mocked hooks: the header line in the server's
// words, "May show a wrong number (N)" (N = the owed ones: it joins the card's count) with its button, rows listed but
// not owed kept in the list grayed with why (WB#2), and the two quiet folds, collapsed by default, never a badge
// (WB#3), each read only when opened. Generic fixture: T1..T6.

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
  kept: false,
  user_flag: false,
  card: "on_card",
  owed: true,
  ...over,
});

const RUN = {
  state: "ok",
  ran_at: "2026-12-14T04:05:00Z",
  market_day: "2026-12-13",
  code_sha: "abc1234",
  stale: false,
  code_differs: false,
  summary: "The share-count audit last ran 2026-12-13 23:05 EST: 40 share counts checked; 1 may show a wrong number.",
  counts: { audited: 40, loud: 5, must_see: 6, needs_reader: 1, quiet: 2, unaudited: 2, kept: 0 },
  must_see: [
    auditRow(1),
    auditRow(2, { changed: true, owed: false }),
    auditRow(3, { kept: true, owed: false }),
    auditRow(4, { user_flag: true, owed: false }),
    auditRow(5, { card: "no_card", owed: false }),
    auditRow(6, { card: "pen_only", owed: false }),
  ],
  must_see_total: 1,
  must_see_listed: 6,
  must_see_more: 0,
  must_see_changed: 1,
  must_see_with_finding: 0,
  raisable: 2,
  can_raise: true,
  raise_blocked: null,
  needs_reader_total: 1,
  unaudited_total: 2,
};

const ROWS = {
  needs_reader: [auditRow(7, { reason: null, needs_reader: ["the value is one class of a cover that prints several"] })],
  unaudited: [
    auditRow(8, { reason: null, unaudited: ["companyfacts/CIK0000000008.json not cached"] }),
    auditRow(9, { reason: null, unaudited: ["no CIK"] }),
  ],
};

const h = vi.hoisted(() => ({
  run: undefined as unknown,
  runError: null as unknown,
  mustSee: 1,
  mutate: vi.fn(),
  raised: undefined as unknown,
  rowsAsked: [] as string[],
}));

vi.mock("../../api/hooks", () => ({
  useVendorDisagrees: () => ({ data: undefined, isLoading: true, isError: false, error: null }),
  useReplacedStewardValues: () => ({ data: undefined, isLoading: true, isError: false, error: null }),
  useShareAudit: () => ({
    data: h.run,
    isLoading: h.run === undefined && h.runError === null,
    isError: h.runError !== null,
    error: h.runError,
    dataUpdatedAt: 1,
  }),
  useShareAuditRows: (list: "needs_reader" | "unaudited", _offset: number, _limit: number, enabled: boolean) => {
    if (!enabled) return { data: undefined, isLoading: false, isError: false, error: null };
    h.rowsAsked.push(list);
    const rows = ROWS[list];
    return { data: { list, total: rows.length, offset: 0, rows }, isLoading: false, isError: false, error: null };
  },
  useRaiseAuditFindings: () => ({
    mutate: h.mutate,
    isPending: false,
    isError: false,
    isSuccess: h.raised !== undefined,
    submittedAt: h.raised !== undefined ? 2 : 0,
    data: h.raised,
    error: null,
  }),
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
          audit_must_see_listed: 6,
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
  h.rowsAsked = [];
});

describe("the Audit findings card: the share-count audit", () => {
  it("says when it ran, owes the owed value and lists it with its reason", () => {
    renderTab();
    const card = screen.getByTestId("sf-section-audit-findings");
    expect(within(card).getByTestId("sf-audit-summary")).toHaveTextContent(RUN.summary);
    expect(within(card).getByTestId("sf-section-audit-findings-count")).toHaveTextContent("1 owed");
    const list = within(card).getByTestId("sf-audit-must-see");
    expect(list).toHaveTextContent("May show a wrong number (1)");
    const rows = within(list).getAllByTestId("sf-audit-must-see-row");
    expect(rows).toHaveLength(6);
    expect(rows[0]).toHaveTextContent("T1 Company 1: shown 64,000,000 (ADS 1:1), dated 2025-12-31.");
    expect(rows[0]).toHaveAttribute("data-owed", "true");
    expect(within(rows[0]).getByTestId("sf-audit-reason")).toHaveTextContent(
      "May be wrong: the stored ADS ratio of 1 has evidence against it in the filing.",
    );
    expect(within(rows[0]).queryByTestId("sf-audit-not-owed")).toBeNull();
  });

  it("keeps every row that is listed but not owed, grayed, saying why", () => {
    renderTab();
    const rows = within(screen.getByTestId("sf-audit-must-see")).getAllByTestId("sf-audit-must-see-row");
    const why = (i: number) => within(rows[i]).getByTestId("sf-audit-not-owed").textContent;
    for (const i of [1, 2, 3, 4, 5]) expect(rows[i]).toHaveAttribute("data-owed", "false");
    expect(rows[1]).toHaveClass("sf-left");
    expect(why(1)).toContain("has changed since the audit read it");
    expect(why(2)).toContain("Kept since the audit");
    expect(why(3)).toContain("A user's flag is open on this value");
    expect(why(4)).toContain("On no card, so not owed.");
    expect(why(5)).toContain("Only in a Discovered pen, so not owed.");
  });

  it("raises with one click, and the company link opens the side panel", async () => {
    renderTab();
    const user = userEvent.setup();
    await user.click(screen.getByTestId("sf-audit-raise"));
    expect(h.mutate).toHaveBeenCalledTimes(1);
    await user.click(within(screen.getByTestId("sf-audit-must-see")).getByRole("link", { name: "T1" }));
    expect(screen.getByTestId("where")).toHaveTextContent(`company=${ID(1)}`);
  });

  it("says where the raised rows went, and the button waits for the fresh read", () => {
    h.raised = {
      raised: 1, skipped_user_flag: 1, skipped_finding: 0, skipped_changed: 0, not_on_card: 2, stopped: null,
      summary: "1 raised under your account: they are in the findings below. Skipped 1 with a user's flag open on the share count.",
    };  // prettier-ignore
    renderTab();
    expect(screen.getByTestId("sf-audit-raised")).toHaveTextContent(
      "1 raised under your account: they are in the findings below.",
    );
    expect(screen.queryByTestId("sf-audit-raise")).toBeNull();
  });

  it("shows no button while nothing listed can be raised", () => {
    h.run = { ...RUN, raisable: 0, can_raise: false, raise_blocked: "Nothing listed can be raised now." };
    renderTab();
    expect(screen.queryByTestId("sf-audit-raise")).toBeNull();
  });

  it("disables the button with the reason beside it when the run is old or by an earlier version", () => {
    h.run = {
      ...RUN, stale: true, can_raise: false,
      raise_blocked: "The last run is more than 4 days old, so nothing is raised from it: the next nightly run replaces it.",
    };  // prettier-ignore
    renderTab();
    expect(screen.getByTestId("sf-audit-raise")).toBeDisabled();
    expect(screen.getByTestId("sf-audit-raise-blocked")).toHaveTextContent("more than 4 days old");
    expect(screen.getAllByTestId("sf-audit-must-see-row")).toHaveLength(6); // the list still shows
  });

  it("keeps the two quiet folds collapsed and unread, with no badge, and reads each on open", async () => {
    renderTab();
    const reader = screen.getByTestId("sf-audit-reader");
    const unaudited = screen.getByTestId("sf-audit-unaudited");
    expect(reader).toHaveTextContent("Needs a reader (1): show");
    expect(unaudited).toHaveTextContent("Could not be checked (2): show");
    expect(h.rowsAsked).toEqual([]); // nothing read while closed
    expect(reader.querySelector(".adm-loud")).toBeNull();
    await userEvent.setup().click(within(unaudited).getByTestId("sf-audit-unaudited-toggle"));
    expect(h.rowsAsked).toContain("unaudited");
    expect(h.rowsAsked).not.toContain("needs_reader");
    const rows = within(screen.getByTestId("sf-audit-unaudited")).getAllByTestId("sf-audit-unaudited-row");
    expect(rows.map((r) => r.textContent)).toEqual([
      "T8 Company 8: 64,000,000 (ADS 1:1), dated 2025-12-31. companyfacts/CIK0000000008.json not cached",
      "T9 Company 9: 64,000,000 (ADS 1:1), dated 2025-12-31. no CIK",
    ]);
  });

  it("says plainly when the audit has not run, with no badge", () => {
    h.mustSee = 0;
    h.run = { ...RUN, state: "missing", stale: true, summary: "The share-count audit has not run yet: no stored run was found.",
              counts: null, must_see: [], must_see_total: 0, must_see_listed: 0, raisable: 0, can_raise: false,
              raise_blocked: "There is no stored run to raise findings from.", needs_reader_total: 0, unaudited_total: 0 };  // prettier-ignore
    renderTab();
    const card = screen.getByTestId("sf-section-audit-findings");
    expect(within(card).getByTestId("sf-audit-summary")).toHaveTextContent("has not run yet");
    expect(within(card).getByTestId("sf-section-audit-findings-count")).toHaveTextContent("nothing owed now");
    expect(within(card).getByTestId("sf-audit-must-see-empty")).toHaveTextContent("No list until the audit runs.");
    expect(within(card).queryByTestId("sf-audit-raise")).toBeNull();
  });

  it("a fresh run that found nothing is one quiet line in the calm card", () => {
    h.mustSee = 0;
    h.run = { ...RUN, must_see: [], must_see_total: 0, must_see_listed: 0, must_see_changed: 0, raisable: 0,
              needs_reader_total: 0, unaudited_total: 0,
              summary: "The share-count audit last ran 2026-12-13 23:05 EST: 40 share counts checked." };  // prettier-ignore
    renderTab();
    expect(screen.queryByTestId("sf-section-audit-findings")).toBeNull();
    expect(screen.getByText("Nothing awaits you here")).toBeInTheDocument();
    expect(screen.getByTestId("sf-audit-summary")).toHaveTextContent("40 share counts checked");
  });

  it("says so when the audit's read fails", () => {
    h.runError = { detail: "The database cannot be reached right now." };
    h.run = undefined;
    h.mustSee = 0;
    renderTab();
    expect(screen.getByTestId("sf-audit-error")).toHaveTextContent("cannot be read");
  });
});

describe("the Audit findings card: values that could not be read", () => {
  it("counts them, and shows the card even with nothing else owed", () => {
    h.run = { ...RUN, must_see: [], must_see_total: 0, must_see_listed: 0, must_see_unreadable: 2 };
    h.mustSee = 0;
    renderTab();
    expect(screen.getByTestId("sf-audit-unreadable")).toHaveTextContent("2 values the audit listed could not be read");
    expect(screen.getByTestId("sf-audit-must-see-empty")).toHaveTextContent("Nothing else the audit found");
  });

  it("says nothing of it when every value loads", () => {
    renderTab();
    expect(screen.queryByTestId("sf-audit-unreadable")).toBeNull();
  });
});
