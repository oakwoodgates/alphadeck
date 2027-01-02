import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { setRecordStart } from "../../__tests__/recordStart";
import FrontPage from "../FrontPage";
import { mapRows } from "../NightMap";
import type { FrontPageOut } from "../useFrontPage";
import { card, company, event, figures, left, night, onCard, routine } from "./night";

// The Front Page body with its one hook stubbed. The hook's request has its own test (useFrontPage.test.tsx), the
// words theirs (words.test.ts).

const h = vi.hoisted(() => ({ useFrontPage: vi.fn() }));
vi.mock("../useFrontPage", () => ({ useFrontPage: h.useFrontPage }));
vi.mock("../../../api/hooks", async (orig) =>
  (await import("../../__tests__/recordStart")).withRecordStartStub(await orig<typeof import("../../../api/hooks")>()),
);

const gone = company("GONE", {
  tier: "left_armed",
  move: { ret: -0.05, gap: null },
  cards: [onCard({ tier: "left_armed", side: "lost", changes: ["no_longer_armed"], armed: false, left: left() })],
  events: [event({ kind: "breakdown", change: "risk_new", entry: false, label: "Closed 9 below its base 10", figures: figures({ level: 10, level_kind: "recent_high", close: 9 }) })],
});
const stake = company("FILE", {
  ...routine("news"),
  events: [
    event({
      kind: "activist_stake",
      news: true,
      label: "13D filed by North Fund",
      figures: figures({ filer: "North Fund", pct_of_class: 6.1 }),
      sources: [{ source: "13d", ref: "0000000000-26-000001", url: "https://www.sec.gov/Archives/edgar/data/1/000000000026000001/" }],
    }),
  ],
});
const split = company("SPLT", {
  move: { ret: null, gap: { code: "split_unconfirmed", on: null, closes: null } },
  chart: { ...company("SPLT").chart, closes: [], gap: { code: "split_unconfirmed", on: null, closes: null } },
});

const BUSY: FrontPageOut = night({
  lead: { kind: "newly_armed", thesis_id: "t-grid", company_ids: ["s-AAA", "s-SPLT"], broke_out: 2, why: {} },
  companies: [
    company("AAA"),
    split,
    gone,
    stake,
    company("FELL", { ...routine("fell_back", { side: "lost" }), also_armed_on: ["t-coal"] }),
    ...Array.from({ length: 30 }, (_, i) => company(`Z${i}`, { ...routine("still_below", { side: "lost" }), move: { ret: -0.011, gap: null } })),
  ],
  news: [{ security_id: "s-FILE", event: 0 }],
  cards: [
    card("t-grid", "Grid parts: small", { state_before: "warming", keys: [{ label: "Conviction", turned: true }], entry_window: { on: "2026-10-29", days: 0 }, lines: 35 }),
    card("t-coal", "Coal tar", { state: "warming", state_before: "armed", exit_by: { on: "2026-10-28" } as never, lines: 0 }),
  ],
});

const shown = (data: FrontPageOut | undefined, over: object = {}) =>
  h.useFrontPage.mockReturnValue({ data, isLoading: false, isFetching: false, error: null, ...over });

const open = (onSelectThesis = vi.fn()) => {
  render(
    <MemoryRouter>
      <FrontPage asof="2026-10-28" onSelectThesis={onSelectThesis} />
    </MemoryRouter>,
  );
  return onSelectThesis;
};

beforeEach(() => h.useFrontPage.mockReset());

describe("Front Page", () => {
  it("leads with the card, and tells every other story by company name", () => {
    shown(BUSY);
    open();
    const lead = screen.getByTestId("fp-lead");
    expect(within(lead).getByRole("heading", { name: "Grid parts arms, with two names at once" })).toBeInTheDocument();
    expect(within(lead).getByText("AAA Works")).toBeInTheDocument();
    expect(screen.getByText("GONE Works")).toBeInTheDocument();
    expect(screen.getByText("North Fund discloses 6.1% of FILE Works")).toBeInTheDocument();
    expect(screen.getByText("Closes on Thursday")).toBeInTheDocument();
    expect(screen.getByText("Conviction on")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /What Changed/ })).toHaveAttribute("href", "/dashboards/what-changed");
  });

  it("a company with a split not adjusted keeps its story: the reason stands where the chart and percentage go", () => {
    shown(BUSY);
    open();
    const mini = screen.getByText("SPLT Works").closest("button")!;
    expect(within(mini).getAllByText("split not adjusted yet")).toHaveLength(2);
    expect(mini.textContent).not.toMatch(/%|unconfirmed/);
  });

  it("a large 'still below' group starts as its tickers, every one present, and opens to each day's move", async () => {
    shown(BUSY);
    open();
    const group = screen.getByTestId("fp-small-still_below");
    for (let i = 0; i < 30; i++) expect(within(group).getByText(`Z${i}`)).toBeInTheDocument();
    expect(within(group).queryByText("−1.1%")).toBeNull();
    await userEvent.click(within(group).getByRole("button", { name: "Show each day's move" }));
    expect(within(group).getAllByText("−1.1%")).toHaveLength(30);
  });

  it("marks a fine-print name that is armed on another card, in words as well as color", () => {
    shown(BUSY);
    open();
    expect(screen.getByRole("button", { name: "FELL, FELL Works, armed" })).toBeInTheDocument();
  });

  it("opens a company on the record's own sentence and source, and hands a card on to the shell", async () => {
    shown(BUSY);
    const select = open();
    await userEvent.click(screen.getByText("North Fund discloses 6.1% of FILE Works"));
    const panel = screen.getByRole("dialog");
    expect(within(panel).getByText("13D filed by North Fund")).toBeInTheDocument();
    expect(within(panel).getByText("FILE WORKS, INC.")).toBeInTheDocument();
    expect(within(panel).getByRole("link", { name: /EDGAR/ })).toHaveAttribute("href", expect.stringContaining("sec.gov"));
    await userEvent.click(within(panel).getByRole("button", { name: "Company view" }));
    expect(select).toHaveBeenCalledWith("t-grid", "s-FILE");
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("says in the record why a name left, and for how long it was armed", async () => {
    shown(BUSY);
    open();
    await userEvent.click(screen.getByText("GONE Works"));
    const panel = screen.getByRole("dialog");
    expect(within(panel).getByText(/It closed below the level its entry depends on/)).toHaveTextContent("After 5 sessions armed");
  });

  it("asks for the baseline the reader picks", async () => {
    shown(BUSY);
    open();
    expect(h.useFrontPage).toHaveBeenLastCalledWith("2026-10-28", "last_night");
    await userEvent.click(screen.getByRole("button", { name: "Last 7 days" }));
    expect(h.useFrontPage).toHaveBeenLastCalledWith("2026-10-28", "7d");
    await userEvent.click(screen.getByRole("button", { name: "Since a date" }));
    expect(h.useFrontPage).toHaveBeenLastCalledWith("2026-10-28", "2026-10-27");
  });

  it("names the cards it could not read or compare", () => {
    shown({
      ...BUSY,
      unreadable: [{ thesis_id: "t-x", thesis_name: "Lost card" }],
      baseline_unreadable: [{ thesis_id: "t-y", thesis_name: "Half card" }],
      not_yet_created: 2,
    });
    open();
    const work = screen.getByTestId("fp-work");
    expect(work).toHaveTextContent("1 card's newest call could not be read");
    expect(work).toHaveTextContent("1 card's earlier call could not be read");
    expect(work).toHaveTextContent("2 cards made after this night");
    expect(within(work).getByTitle("Lost card")).toBeInTheDocument();
  });

  it("holds on a quiet night, an empty workspace, a slow read and an error", () => {
    shown(night());
    const { unmount } = render(<MemoryRouter><FrontPage asof="2026-10-28" onSelectThesis={vi.fn()} /></MemoryRouter>);
    expect(screen.getByRole("heading", { name: "A quiet night" })).toBeInTheDocument();
    unmount();

    setRecordStart(null);
    shown(night({ latest: null, baseline: null, first_recorded: null, live_cards: 0, cards: [], nights: [] }));
    const empty = render(<MemoryRouter><FrontPage asof="2026-10-28" onSelectThesis={vi.fn()} /></MemoryRouter>);
    expect(screen.getByText("No card yet, so there is no night to tell.")).toBeInTheDocument();
    empty.unmount();

    shown(undefined, { isLoading: true });
    const slow = render(<MemoryRouter><FrontPage asof="2026-10-28" onSelectThesis={vi.fn()} /></MemoryRouter>);
    expect(screen.getByText(/Reading the two nights/)).toBeInTheDocument();
    slow.unmount();

    shown(undefined, { error: new Error("boom") });
    open();
    expect(screen.getByRole("alert")).toBeInTheDocument();
  });
});

describe("Night map", () => {
  it("draws every company once per card, and its row count is the count of cards that changed", async () => {
    shown(BUSY);
    open();
    await userEvent.click(screen.getByRole("button", { name: "Night map" }));
    expect(screen.getAllByTestId("fp-maprow")).toHaveLength(BUSY.cards_with_change);
    const row = screen.getByTestId("fp-maprow");
    expect(within(row).getAllByRole("button")).toHaveLength(1 + BUSY.companies.length);
    expect(within(row).getByRole("button", { name: "GONE GONE Works, left armed on Grid parts" })).toBeInTheDocument();
  });

  it("keeps a card whose only change is its state, a key or a date, and says what it was", async () => {
    const d = night({
      cards_with_change: 1,
      cards: [card("t-coal", "Coal tar", { state: "warming", state_before: "armed", keys: [{ label: "Conviction", turned: false }] })],
    });
    shown(d);
    const select = open();
    await userEvent.click(screen.getByRole("button", { name: "Night map" }));
    expect(screen.getByTestId("fp-maprow")).toHaveTextContent("Coal tar");
    const pane = screen.getByRole("complementary", { name: "Coal tar" });
    expect(pane).toHaveTextContent("Armed → Warming");
    await userEvent.click(within(pane).getByRole("button", { name: "Open the card" }));
    expect(select).toHaveBeenCalledWith("t-coal");
  });

  it("places a square on the side its change speaks for, the loudest nearest the middle", () => {
    const [row] = mapRows(BUSY);
    expect(row.gained.map((s) => s.on.tier)).toEqual(["newly_armed", "newly_armed", "news"]);
    expect(row.lost.at(-1)!.on.tier).toBe("left_armed");
    expect(row.lost.length + row.gained.length).toBe(BUSY.companies.length);
  });
});
