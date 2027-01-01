import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type {
  AdminConflictAckOut,
  AdminMasterConflictOut,
  AdminMasterRefreshOut,
  AdminTickerChangeOut,
} from "../../api/hooks";
import { CompanyListConflicts, conflictsOwed } from "../CompanyListConflicts";

// S28 — the Company list conflicts card: loud only for the OWED rows (touching a live basket, neither acknowledged
// nor renamed), the rest in a quiet fold (never removed, WB#2), the successor link only where the nightly scan names
// the CIK. PR 2's steward actions over mocked mutation hooks: nothing fires on mount or without a confirm
// (invariant #10), every action has its inverse beside it (WB#1). The rows follow shapes the refresh produces, with
// fictional tickers, names and placeholder CIKs; typed against the generated API.

const h = vi.hoisted(() => ({
  ack: {} as Record<string, unknown>,
  revoke: {} as Record<string, unknown>,
  rename: {} as Record<string, unknown>,
  undo: {} as Record<string, unknown>,
}));

vi.mock("../../api/hooks", () => ({
  useAcknowledgeConflict: () => h.ack,
  useRevokeConflictAck: () => h.revoke,
  useApplyConflictRename: () => h.rename,
  useUndoConflictRename: () => h.undo,
}));

const m = () => ({ mutate: vi.fn(), isPending: false, isError: false, error: null });

beforeEach(() => {
  h.ack = m();
  h.revoke = m();
  h.rename = m();
  h.undo = m();
});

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
  key: "rename|0001990035|SXPN|IXPH|22222222|0001990036/11111111",
  owed: false,
  acknowledgment: null,
  renamed: null,
  rename_offer: false,
  unreadable: 0,
  ...over,
});

const refresh = (conflicts: AdminMasterConflictOut[], over: Partial<AdminMasterRefreshOut> = {}) =>
  ({
    line: `Company list · refreshed Nov 28 · 0 new · 0 renames · ${conflicts.length} conflicts`,
    ran_at: "2026-11-28T14:05:00Z",
    attention: conflicts.some((c) => c.owed),
    refreshed_on: "2026-11-28",
    conflicts_from: null,
    conflicts_error: null,
    conflicts,
    renames: [],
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
  owed: true,
  key: "new_company|0001990021|XMPL||||0001990020/11111111",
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
  key: "new_class|0001990033|SXAT||||0001990034/11111111",
});
// the renamable shape: a rename blocked by a dead holder row, touching a live basket, every check passing
const GXRO = row({
  cik: "0001990001",
  ticker: "GXRO",
  old_ticker: "GXRA",
  name: "Example Gold Royalty",
  holders: [holder({ cik: "0001990002", ticker: "GXRO", name: "Example Gold /OLD", current_ticker: "GXRO", current_cik: "0001990002" })],
  touches_basket: true,
  cards: 1,
  owed: true,
  rename_offer: true,
  current_ticker: "GXRA",
  key: "rename|0001990001|GXRO|GXRA|22222222|0001990002/11111111",
});

const ACK: AdminConflictAckOut = {
  id: "33333333-3333-4333-8333-333333333333",
  action: "acknowledge",
  key: GXRO.key,
  ticker: "GXRO",
  reason: "the old row is a dead shell; keep the old ticker",
  actor: "steward@example.com",
  created_at: "2026-12-01T15:00:00Z",
  revokes: null,
};
const CHANGE: AdminTickerChangeOut = {
  id: "44444444-4444-4444-8444-444444444444",
  security_id: "22222222-2222-4222-8222-222222222222",
  action: "rename",
  old_ticker: "GXRA",
  new_ticker: "GXRO",
  cik: "0001990001",
  pinned: true,
  actor: "steward@example.com",
  created_at: "2026-12-02T15:00:00Z",
  current_ticker: "GXRO",
  undoable: true,
};

const buttons = () =>
  within(screen.getByTestId("adm-company-list-conflicts"))
    .queryAllByRole("button")
    .map((b) => b.textContent);

describe("Company list conflicts (S28)", () => {
  it("renders nothing without a conflict or a standing rename", () => {
    const { container } = render(<CompanyListConflicts refresh={refresh([])} />);
    expect(container).toBeEmptyDOMElement();
    expect(conflictsOwed(refresh([]))).toBe(0);
    expect(conflictsOwed(null)).toBe(0);
  });

  it("is loud only for the owed rows; the rest sit in a quiet fold, still in the page", () => {
    const r = refresh([SUCCESSOR, row({}), SXAT]);
    render(<CompanyListConflicts refresh={r} />);
    expect(conflictsOwed(r)).toBe(1);
    expect(screen.getByTestId("adm-conflicts-owed-count")).toHaveTextContent("1 owed: touches a live basket");
    const loud = screen.getByTestId("adm-conflicts-loud");
    expect(within(loud).getAllByTestId("adm-conflict-row")).toHaveLength(1);
    const quiet = screen.getByTestId("adm-conflicts-quiet");
    expect(quiet.tagName).toBe("DETAILS");
    expect(quiet).toHaveTextContent("2 owed by nobody");
    expect(within(quiet).getAllByTestId("adm-conflict-row")).toHaveLength(2); // folded, never removed
  });

  it("counts owed, not touches_basket: an acknowledged basket row is quiet", () => {
    const acked = { ...GXRO, owed: false, acknowledgment: ACK };
    const r = refresh([acked, SXAT]);
    render(<CompanyListConflicts refresh={r} />);
    expect(conflictsOwed(r)).toBe(0);
    expect(screen.queryByTestId("adm-conflicts-owed-count")).toBeNull();
    expect(screen.queryByTestId("adm-conflicts-loud")).toBeNull();
    const [gxro] = within(screen.getByTestId("adm-conflicts-quiet")).getAllByTestId("adm-conflict-row");
    expect(gxro).toHaveClass("adm-grayed");
    expect(within(gxro).getByTestId("adm-conflict-acked")).toHaveTextContent(
      "acknowledged by steward@example.com on 2026-12-01: “the old row is a dead shell; keep the old ticker” (the company list is unchanged)",
    );
  });

  it("says what each change was, who holds the ticker, how long it has stood and what settles it", () => {
    render(<CompanyListConflicts refresh={refresh([row({}), SXAT])} />);
    const [sxpn, sxat] = screen.getAllByTestId("adm-conflict-row");
    expect(sxpn).toHaveTextContent("held by a delisted row");
    expect(sxpn).toHaveTextContent(
      "IXPH → SXPN — CIK 0001990035 (Example Pharma PLC) not renamed: SXPN sits on CIK 0001990036 (Example Therapeutics)",
    );
    expect(sxpn).toHaveTextContent("seen on 3 refreshes since 2026-11-14");
    expect(sxpn).toHaveTextContent("this repeats every week; no rename is offered while a check fails");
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

  it("offers no control on quiet, unacted rows and fires nothing on mount", () => {
    render(<CompanyListConflicts refresh={refresh([row({}), SXAT])} />);
    expect(buttons()).toEqual(["expand all evidence"]); // the fold toggle only
    for (const x of [h.ack, h.revoke, h.rename, h.undo]) expect(x.mutate).not.toHaveBeenCalled();
  });

  it("Acknowledge needs a reason, then sends the row's key and reason", async () => {
    render(<CompanyListConflicts refresh={refresh([SUCCESSOR])} />);
    const btn = screen.getByTestId("adm-conflict-ack");
    expect(btn).toBeDisabled();
    await userEvent.type(screen.getByLabelText("reason to keep the XMPL conflict as it is"), "   ");
    expect(btn).toBeDisabled(); // blank is not a reason
    await userEvent.type(screen.getByLabelText("reason to keep the XMPL conflict as it is"), "waiting on the filer");
    await userEvent.click(btn);
    expect(h.ack.mutate).toHaveBeenCalledWith({ key: SUCCESSOR.key, reason: "   waiting on the filer" });
  });

  it("Revoke sits beside an acknowledgment (WB#1) and sends its id", async () => {
    render(<CompanyListConflicts refresh={refresh([{ ...GXRO, owed: false, acknowledgment: ACK }])} />);
    expect(screen.queryByTestId("adm-conflict-ack")).toBeNull(); // acknowledged: no second Acknowledge
    await userEvent.click(screen.getByRole("button", { name: "Revoke" }));
    expect(h.revoke.mutate).toHaveBeenCalledWith({ ackId: ACK.id });
  });

  it("Apply rename asks first, says exactly what it writes, and only Confirm sends it (invariant #10)", async () => {
    render(<CompanyListConflicts refresh={refresh([GXRO])} />);
    expect(screen.getByTestId("adm-conflict-row")).toHaveTextContent("Apply rename gives our row the ticker too");
    await userEvent.click(screen.getByTestId("adm-conflict-rename"));
    expect(h.rename.mutate).not.toHaveBeenCalled();
    const confirm = screen.getByTestId("adm-conflict-rename-confirm");
    expect(confirm).toHaveTextContent(
      "Renames our row for CIK 0001990001 from GXRA to GXRO, with the name and exchange from SEC's file. The row of CIK 0001990002 is not touched and keeps GXRO too",
    );
    expect(confirm).toHaveTextContent("the price feed is pinned to GXRA until the nightly probe verifies GXRO");
    expect(confirm).toHaveTextContent("Undo restores every value exactly.");
    await userEvent.click(within(confirm).getByRole("button", { name: "Cancel" }));
    expect(screen.queryByTestId("adm-conflict-rename-confirm")).toBeNull();
    expect(h.rename.mutate).not.toHaveBeenCalled();

    await userEvent.click(screen.getByTestId("adm-conflict-rename"));
    await userEvent.click(screen.getByRole("button", { name: "Confirm rename" }));
    expect(h.rename.mutate).toHaveBeenCalledWith({ key: GXRO.key });
  });

  it("no rename is offered where the read says no", () => {
    render(<CompanyListConflicts refresh={refresh([{ ...GXRO, rename_offer: false }])} />);
    expect(screen.queryByTestId("adm-conflict-rename")).toBeNull();
    expect(screen.getByTestId("adm-conflict-ack")).toBeInTheDocument();
  });

  it("a renamed row is grayed, quiet, and carries its Undo; Undo is off once the row moved", async () => {
    const renamed = { ...GXRO, owed: false, rename_offer: false, renamed: CHANGE };
    const { unmount } = render(<CompanyListConflicts refresh={refresh([renamed], { renames: [CHANGE] })} />);
    const r = within(screen.getByTestId("adm-conflicts-quiet")).getByTestId("adm-conflict-row");
    expect(r).toHaveClass("adm-grayed");
    expect(within(r).getByTestId("adm-conflict-renamed")).toHaveTextContent(
      "GXRA → GXRO on CIK 0001990001 renamed by steward@example.com on 2026-12-02 (price feed pinned to GXRA); this conflict clears at the next refresh",
    );
    expect(screen.queryByTestId("adm-conflict-renames")).toBeNull(); // shown on its row, not twice
    await userEvent.click(within(r).getByTestId("adm-conflict-undo-rename"));
    expect(h.undo.mutate).toHaveBeenCalledWith({ changeId: CHANGE.id });
    unmount();

    const moved = { ...CHANGE, undoable: false, current_ticker: "GXRZ" };
    render(<CompanyListConflicts refresh={refresh([{ ...renamed, renamed: moved }], { renames: [moved] })} />);
    expect(screen.getByTestId("adm-conflict-undo-rename")).toBeDisabled();
    expect(screen.getByTestId("adm-conflict-renamed")).toHaveTextContent("the row is now GXRZ");
    expect(screen.getByTestId("adm-conflict-renamed")).toHaveTextContent("undo unavailable");
  });

  it("a standing rename whose conflict cleared keeps its Undo in a quiet list", async () => {
    render(<CompanyListConflicts refresh={refresh([], { renames: [CHANGE] })} />);
    const list = screen.getByTestId("adm-conflict-renames");
    expect(list.tagName).toBe("DETAILS");
    expect(list).toHaveTextContent("1 steward rename in force");
    expect(screen.queryByTestId("adm-conflicts-owed-count")).toBeNull();
    await userEvent.click(within(list).getByTestId("adm-conflict-undo-rename"));
    expect(h.undo.mutate).toHaveBeenCalledWith({ changeId: CHANGE.id });
  });

  it("shows a refused action's reason", () => {
    h.rename = { ...m(), isError: true, error: { detail: "GXRO: the holder's tape is live" } };
    render(<CompanyListConflicts refresh={refresh([GXRO])} />);
    expect(screen.getByTestId("adm-company-list-conflicts")).toHaveTextContent("the holder's tape is live");
  });
});

describe("CompanyListConflicts — what could not be read", () => {
  it("shows the card when a newer finished refresh could not be read, though it lists nothing", () => {
    render(<CompanyListConflicts refresh={refresh([], { conflicts_newer_unreadable: 1 })} />);
    expect(screen.getByTestId("adm-conflicts-run-gap")).toHaveTextContent("showing the run before it");
  });

  it("shows the card and the count even when no conflict is left to list", () => {
    render(<CompanyListConflicts refresh={refresh([], { conflicts_unreadable: 2 })} />);
    expect(screen.getByTestId("adm-conflicts-unreadable")).toHaveTextContent("2 of the refresh's conflicts could not be read");
  });

  it("says which row's own record is short, and why no rename is offered", () => {
    render(
      <CompanyListConflicts
        refresh={refresh([row({ unreadable: 1 })], { successor_scan_unread: true })}
      />,
    );
    expect(screen.getByTestId("adm-conflict-unreadable")).toHaveTextContent("1 part(s) of the refresh's record");
    expect(screen.getByTestId("adm-conflicts-scan-unread")).toHaveTextContent("no rename is offered");
  });

  it("says nothing of it when everything read", () => {
    render(<CompanyListConflicts refresh={refresh([GXRO])} />);
    for (const id of ["adm-conflicts-unreadable", "adm-conflict-unreadable", "adm-conflicts-scan-unread"]) {
      expect(screen.queryByTestId(id)).toBeNull();
    }
  });
});
