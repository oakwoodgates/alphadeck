import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { AdminMasterConflictOut, AdminMasterRefreshOut } from "../../api/hooks";
import { CompanyListConflicts, conflictsOwed } from "../CompanyListConflicts";

// S28 — the Company list conflicts card: read-only, loud only for the rows touching a live basket, the rest in a
// quiet fold (never removed, WB#2), the successor link only where the nightly scan names the CIK. The rows follow
// shapes the refresh produces, with fictional tickers, names and placeholder CIKs; typed against the generated API.

const holder = (over: Partial<AdminMasterConflictOut["holders"][number]>) => ({
  cik: "0001990036",
  security_id: "11111111-1111-4111-8111-111111111111",
  ticker: "SXPN",
  name: "Example Therapeutics",
  listed_in_file: false,
  lists_ticker: false,
  cards: 0,
  current_ticker: "SXPN",
  current_cik: "0001990036",
  last_bar: "2026-07-02",
  ...over,
});

const row = (over: Partial<AdminMasterConflictOut>): AdminMasterConflictOut => ({
  kind: "rename",
  cik: "0001990035",
  ticker: "SXPN",
  old_ticker: "IXPH",
  security_id: "22222222-2222-4222-8222-222222222222",
  name: "Example Pharma PLC",
  detail: "rename IXPH -> SXPN (CIK 0001990035) NOT applied",
  holders: [holder({})],
  first_seen: "2026-11-14",
  refreshes_seen: 3,
  reading: "held_by_delisted_row",
  touches_basket: false,
  cards: 0,
  current_ticker: "IXPH",
  last_bar: "2026-11-27",
  moved_since: false,
  successor: null,
  ...over,
});

const refresh = (conflicts: AdminMasterConflictOut[], over: Partial<AdminMasterRefreshOut> = {}) =>
  ({
    line: `Company list · refreshed Nov 28 · 0 new · 0 renames · ${conflicts.length} conflicts`,
    ran_at: "2026-11-28T14:05:00Z",
    attention: conflicts.length > 0,
    refreshed_on: "2026-11-28",
    conflicts_from: null,
    conflicts_error: null,
    conflicts,
    ...over,
  }) as AdminMasterRefreshOut;

const SUCCESSOR = row({
  kind: "new_company",
  cik: "0001990021",
  ticker: "XMPL",
  old_ticker: null,
  security_id: null,
  name: "Example Holdings Inc",
  holders: [holder({ cik: "0001990020", ticker: "XMPL", name: "Example Holdings /OLD", cards: 2 })],
  reading: "possible_successor",
  touches_basket: true,
  successor: {
    holder_security_id: "11111111-1111-4111-8111-111111111111",
    holder_ticker: "XMPL",
    state: "recommended",
  },
});
const SXAT = row({
  kind: "new_class",
  cik: "0001990033",
  ticker: "SXAT",
  old_ticker: null,
  security_id: null,
  name: "Example Treasury, Inc.",
  holders: [
    holder({ cik: "0001990034", ticker: "SXAT", name: "Example Satellite Corp", listed_in_file: true, lists_ticker: true }),
  ],
  reading: "listed_twice",
  refreshes_seen: 1,
  first_seen: "2026-11-28",
});

describe("Company list conflicts (S28)", () => {
  it("renders nothing without a conflict", () => {
    const { container } = render(<CompanyListConflicts refresh={refresh([])} />);
    expect(container).toBeEmptyDOMElement();
    expect(conflictsOwed(refresh([]))).toBe(0);
    expect(conflictsOwed(null)).toBe(0);
  });

  it("is loud only for the rows touching a live basket; the rest sit in a quiet fold, still in the page", () => {
    const r = refresh([SUCCESSOR, row({}), SXAT]);
    render(<CompanyListConflicts refresh={r} />);
    expect(conflictsOwed(r)).toBe(1);
    expect(screen.getByTestId("adm-conflicts-owed-count")).toHaveTextContent("1 touches a live basket");
    const loud = screen.getByTestId("adm-conflicts-loud");
    expect(within(loud).getAllByTestId("adm-conflict-row")).toHaveLength(1);
    const quiet = screen.getByTestId("adm-conflicts-quiet");
    expect(quiet.tagName).toBe("DETAILS");
    expect(quiet).toHaveTextContent("2 touch no live basket");
    expect(within(quiet).getAllByTestId("adm-conflict-row")).toHaveLength(2); // folded, never removed
  });

  it("with no basket-touching row the title carries no loud count", () => {
    render(<CompanyListConflicts refresh={refresh([row({}), SXAT])} />);
    expect(screen.queryByTestId("adm-conflicts-owed-count")).toBeNull();
    expect(screen.queryByTestId("adm-conflicts-loud")).toBeNull();
  });

  it("says what each change was, who holds the ticker, how long it has stood and what settles it", () => {
    render(<CompanyListConflicts refresh={refresh([row({}), SXAT])} />);
    const [sxpn, sxat] = screen.getAllByTestId("adm-conflict-row");
    expect(sxpn).toHaveTextContent("held by a delisted row");
    expect(sxpn).toHaveTextContent(
      "IXPH → SXPN — CIK 0001990035 (Example Pharma PLC) not renamed: SXPN sits on CIK 0001990036 (Example Therapeutics)",
    );
    expect(sxpn).toHaveTextContent("seen on 3 refreshes since 2026-11-14");
    expect(sxpn).toHaveTextContent("this repeats every week; nothing on Admin settles it yet");
    expect(within(sxpn).getAllByTestId("adm-conflict-holder")[0]).toHaveTextContent(
      "CIK 0001990036: out of SEC's file · row now SXPN on CIK 0001990036 · last bar 2026-07-02",
    );
    expect(sxat).toHaveTextContent("listed twice");
    expect(sxat).toHaveTextContent("new line on CIK 0001990033 (Example Treasury, Inc.) not added");
    expect(sxat).toHaveTextContent("new 2026-11-28");
    expect(within(sxat).getByTestId("adm-conflict-holder")).toHaveTextContent(
      "in SEC's file, which lists SXAT under it too",
    );
    expect(screen.queryByTestId("adm-conflict-successor-link")).toBeNull();
  });

  it("links a possible successor to the Adopt on Price feed repairs, and drops the link once adopted", () => {
    const { unmount } = render(<CompanyListConflicts refresh={refresh([SUCCESSOR])} />);
    const link = screen.getByTestId("adm-conflict-successor-link");
    expect(link).toHaveAttribute("href", "#adm-price-repairs");
    expect(link).toHaveTextContent("Adopt CIK 0001990021 on Price feed repairs › Successor CIK");
    expect(screen.getByTestId("adm-conflict-row")).toHaveTextContent("a member of 2 cards");
    unmount();

    const adopted = { ...SUCCESSOR, successor: { ...SUCCESSOR.successor!, state: "adopted" as const } };
    render(<CompanyListConflicts refresh={refresh([adopted])} />);
    expect(screen.queryByTestId("adm-conflict-successor-link")).toBeNull();
    expect(screen.getByTestId("adm-conflict-row")).toHaveTextContent("this conflict clears at the next refresh");
  });

  it("says when the rows come from an older finished run, moved since, or could not be overlaid", () => {
    render(
      <CompanyListConflicts
        refresh={refresh([row({ moved_since: true })], {
          conflicts_from: "2026-11-21",
          conflicts_error: "OperationalError: gone",
        })}
      />,
    );
    expect(screen.getByTestId("adm-conflicts-from")).toHaveTextContent("last finished one (2026-11-21)");
    expect(screen.getByTestId("adm-conflict-moved")).toBeInTheDocument();
    expect(screen.getByTestId("adm-conflicts-error")).toHaveTextContent("OperationalError: gone");
  });

  it("offers no control that changes data", () => {
    render(<CompanyListConflicts refresh={refresh([SUCCESSOR, row({}), SXAT])} />);
    const card = screen.getByTestId("adm-company-list-conflicts");
    const buttons = within(card).queryAllByRole("button").map((b) => b.textContent);
    expect(buttons).toEqual(["expand all evidence"]); // the fold toggle only
  });
});
