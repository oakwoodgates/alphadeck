import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { setRecordStart } from "../../__tests__/recordStart";
import FrontPage from "../FrontPage";
import { mapRows } from "../NightMap";
import type { CompanyOut, FrontPageOut } from "../useFrontPage";
import { card, company, event, figures, left, night, onCard, routine, signal, telling } from "./night";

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
      sources: [{ source: "schedule13", ref: "0000000000-26-000001", url: "https://www.sec.gov/Archives/edgar/data/1/000000000026000001/" }],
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
    card("t-coal", "Coal tar", { state: "warming", state_before: "armed", exit_by: { on: "2026-10-28", days: null }, lines: 0 }),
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
    await userEvent.click(within(group).getByRole("button", { name: "Show names and moves" }));
    expect(within(group).getAllByText("−1.1%")).toHaveLength(30);
    expect(within(group).getByText("Z7 Works")).toBeInTheDocument();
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
    expect(within(panel).getByRole("link", { name: "Schedule 13D/G 0000000000-26-000001" })).toHaveAttribute("href", expect.stringContaining("sec.gov"));
    await userEvent.click(within(panel).getByRole("button", { name: "Company view" }));
    expect(select).toHaveBeenCalledWith("t-grid", "s-FILE");
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("says in the record why a name left, and for how long it was armed", async () => {
    shown(BUSY);
    open();
    await userEvent.click(screen.getByText("GONE Works"));
    const panel = screen.getByRole("dialog");
    expect(within(panel).getByText(/It closed below the level its entry depends on/)).toHaveTextContent("Armed 5 sessions, −6.0% since Oct 21");
  });

  it("gives a leaver's reason, its run and when its return counts from, in its row", () => {
    shown(BUSY);
    open();
    const row = screen.getByText("GONE Works").closest("button")!;
    expect(row).toHaveTextContent("Closed below its level. Armed 5 sessions, −6.0% since Oct 21");
  });

  it("a name that armed here and left there is in both lists, so each heading is its count", () => {
    const lost = onCard({ thesis_id: "t-coal", tier: "left_armed", side: "lost", changes: ["no_longer_armed"], armed: false, left: left() });
    const both = company("BOTH", { cards: [onCard(), lost] });
    shown({ ...BUSY, companies: [...BUSY.companies, both], counts: { ...BUSY.counts, left_armed: 2, newly_armed: 3 } });
    open();
    expect(screen.getAllByText("BOTH Works", { exact: false }).length).toBeGreaterThanOrEqual(2);
    const side = screen.getByRole("heading", { name: "Left Armed" }).parentElement!;
    expect(side).toHaveTextContent("2");
    expect(screen.getByRole("heading", { name: "Also newly armed" }).parentElement).toHaveTextContent("1"); // 3, less the lead's 2
  });

  it("a leaving lead draws the leaver's side: no armed chart end, the pill of what it left on", () => {
    const lost = onCard({ thesis_id: "t-coal", tier: "left_armed", side: "lost", changes: ["no_longer_armed"], armed: false, left: left() });
    const both = company("BOTH", { cards: [onCard(), lost], told: [telling("newly_armed", { event: 0, level: 11 }), telling("left_armed", { level: 10 })] });
    shown(night({ lines: 2, lead: { kind: "left_armed", thesis_id: null, company_ids: ["s-BOTH"], broke_out: 0, why: { below_level: 1 } }, companies: [both] }));
    open();
    const lead = screen.getByTestId("fp-lead");
    expect(within(lead).getByRole("heading", { name: "BOTH Works falls back below 10.00" })).toBeInTheDocument();
    expect(lead.querySelector(".fp-end")).toHaveClass("is-left");
    expect(lead.querySelector(".fp-last")).not.toHaveClass("is-armed");
    expect(within(lead).getByText("Fell back")).toBeInTheDocument();
    expect(within(lead).getByText("10.00")).toBeInTheDocument(); // the level drawn is the one in the headline
  });

  it("names the next open on a live view and no open on a past one", () => {
    shown(BUSY);
    const { unmount } = render(<MemoryRouter><FrontPage asof="2026-10-28" onSelectThesis={vi.fn()} /></MemoryRouter>);
    expect(screen.getByText(/for Thursday's open, Oct 29/)).toBeInTheDocument();
    unmount();
    shown({ ...BUSY, opens_on: null });
    open();
    expect(screen.queryByText(/'s open/)).toBeNull();
  });

  it("a story whose headline names the standing risk does not repeat it, and a side row names it", () => {
    const stands = (t: string) =>
      company(t, {
        tier: "left_armed",
        events: [],
        cards: [onCard({ tier: "left_armed", side: "lost", changes: ["no_longer_armed"], armed: false, left: left({ code: "risk_stands" }) })],
      });
    shown({ ...BUSY, companies: [...BUSY.companies, stands("SIDE")] });
    const { unmount } = render(<MemoryRouter><FrontPage asof="2026-10-28" onSelectThesis={vi.fn()} /></MemoryRouter>);
    expect(screen.getByText("SIDE Works").closest("button")).toHaveTextContent("10% under its base. Armed 5 sessions");
    unmount();
    shown(night({ lead: { kind: "left_armed", thesis_id: null, company_ids: ["s-GONE"], broke_out: 0, why: { below_level: 1 } }, companies: [gone, stands("ALSO")] }));
    open();
    const story = screen.getByText("ALSO Works leaves Armed, 10% under its base").closest("button")!;
    expect(story.textContent!.match(/under its base/g)).toHaveLength(1);
    expect(story).toHaveTextContent("Armed 5 sessions, −6.0% since Oct 21");
  });

  it("a live view of an older night dates the open it is for", () => {
    shown({ ...BUSY, latest: "2026-12-24", session: "2026-12-24", opens_on: "2027-01-04" });
    open();
    expect(screen.getByText(/for Monday's open, Jan 4/)).toBeInTheDocument();
  });

  it("a name that armed on an earlier signal says so on its tile and in its record", async () => {
    const old = company("OLDIE", { cards: [onCard({ earlier: [signal({ label: "the older breakout sentence" })] })], events: [] });
    shown({ ...BUSY, lead: { ...BUSY.lead!, company_ids: ["s-AAA", "s-OLDIE"] }, companies: [...BUSY.companies, old] });
    open();
    const tile = screen.getByText("OLDIE Works").closest("button")!;
    expect(tile).toHaveTextContent("Earlier breakoutOct 14");
    expect(tile.querySelector(".fp-chip")).not.toHaveClass("is-hot"); // Armed orange marks the night's own signal
    await userEvent.click(tile);
    const record = screen.getByRole("dialog");
    expect(record).toHaveTextContent("Armed on an earlier signal: breakout Oct 14.");
    expect(within(record).getByText("the older breakout sentence")).toBeInTheDocument();
  });

  it("while another night loads, fades the old one and names both", () => {
    shown(BUSY, { isFetching: true, isPlaceholderData: true });
    const at = (asof: string) => (
      <MemoryRouter>
        <FrontPage asof={asof} onSelectThesis={vi.fn()} />
      </MemoryRouter>
    );
    const { rerender, container } = render(at("2026-10-30"));
    expect(screen.getByRole("status")).toHaveTextContent("Loading the newest night up to Oct 30 against the night before… Still showing Oct 28 against Oct 27.");
    expect(container.querySelector(".fp-wrap")).toHaveClass("is-stale");
    expect(container.querySelector(".fp-wrap")).toHaveAttribute("aria-busy", "true");
    // the same night re-read in the background is not another night
    shown(BUSY, { isFetching: true, isPlaceholderData: false });
    rerender(at("2026-10-28"));
    expect(screen.queryByRole("status")).toBeNull();
    expect(screen.getByText("updating…")).toBeInTheDocument();
    expect(container.querySelector(".fp-wrap")).not.toHaveClass("is-stale");
  });

  it("does not say a card's clock is quiet when the card was not checked", () => {
    shown(night({ cards: [card("t-grid", "Grid"), card("t-new", "Fresh", { new: true })] }));
    open();
    expect(screen.getByText("None within three days on the cards checked.")).toBeInTheDocument();
    expect(screen.getByTitle("Fresh")).toHaveTextContent("1 card not checked");
  });

  it("links the sources of the record a leaving rests on", async () => {
    const url = "https://www.sec.gov/Archives/edgar/data/1/000000000026000002/";
    const reason = { ...left().reasons[0], kind: "corporate_risk" as const, label: "8-K item 4.02", sources: [{ source: "8-k", ref: "0000000000-26-000002", url }] };
    const held = company("HELD", {
      tier: "left_armed",
      cards: [onCard({ tier: "left_armed", side: "lost", changes: ["no_longer_armed"], armed: false, left: left({ code: "blocked", reasons: [reason] }) })],
      events: [],
    });
    shown({ ...BUSY, companies: [...BUSY.companies, held] });
    open();
    await userEvent.click(screen.getByText("HELD Works"));
    expect(within(screen.getByRole("dialog")).getByRole("link", { name: /0000000000-26-000002/ })).toHaveAttribute("href", url);
  });

  describe("the record of a name armed on two cards", () => {
    const filing = (n: number) => {
      const ref = `0000000000-26-0000${10 + n}`;
      return { source: "form4", ref, url: `https://www.sec.gov/Archives/edgar/data/1/${ref.replace(/-/g, "")}/` };
    };
    const bought = signal({ kind: "insider", on: "2026-09-02", label: "ten insider filings", sources: Array.from({ length: 10 }, (_, i) => filing(i)) });
    const broke = signal({ label: "the older breakout", sources: [{ source: "price", ref: "price:00000000-0000-0000-0000-000000000007:2026-10-14", url: null }] });
    const record = async (...cards: CompanyOut["cards"]) => {
      shown({ ...BUSY, companies: [...BUSY.companies, company("TWICE", { cards, events: [] })] });
      open();
      await userEvent.click(screen.getByText("TWICE Works", { exact: false }).closest("button")!);
      return screen.getByRole("dialog");
    };

    it("prints the same evidence once, and names the cards", async () => {
      const r = await record(onCard({ earlier: [broke, bought] }), onCard({ thesis_id: "t-coal", earlier: [broke, bought] }));
      expect(within(r).getAllByText("the older breakout")).toHaveLength(1);
      expect(within(r).getAllByText("ten insider filings")).toHaveLength(1);
      expect(within(r).getAllByText(/Armed on earlier signals/)).toHaveLength(1);
      expect(r).toHaveTextContent("Grid parts and Coal tar: Armed on earlier signals: breakout Oct 14, insider buying Sep 2.");
      expect(within(r).getAllByText("Grid parts, Coal tar")).toHaveLength(2);
      expect(within(r).getAllByRole("button", { name: "Company view" })).toHaveLength(2);
    });

    it("keeps evidence that differs by card apart", async () => {
      const r = await record(onCard({ earlier: [broke] }), onCard({ thesis_id: "t-coal", earlier: [bought] }));
      expect(r).toHaveTextContent("Armed on an earlier signal: breakout Oct 14.");
      expect(r).toHaveTextContent("Armed on an earlier signal: insider buying Sep 2.");
      expect(within(r).getByText("the older breakout").closest(".fp-rec")).toHaveTextContent("Grid parts");
      expect(within(r).getByText("the older breakout").closest(".fp-rec")).not.toHaveTextContent("Coal tar");
      expect(within(r).getByText("ten insider filings").closest(".fp-rec")).toHaveTextContent("Coal tar");
    });

    it("words a price source, and folds many filings behind their number with every link kept", async () => {
      const r = await record(onCard({ earlier: [broke, bought] }));
      expect(within(r).getByText("Daily closes, Oct 14")).toBeInTheDocument();
      expect(r.textContent).not.toMatch(/price:|00000000-0000/);
      const fold = within(r).getByText("10 filings").closest("details")!;
      expect(fold.open).toBe(false);
      await userEvent.click(within(r).getByText("10 filings"));
      expect(fold.open).toBe(true);
      expect(fold.querySelectorAll("a")).toHaveLength(10);
      expect(fold.querySelectorAll("a")[9]).toHaveAttribute("href", filing(9).url);
    });

    it("does not deny a signal it just listed, and says so when there is none", async () => {
      const r = await record(onCard({ earlier: [broke] }));
      expect(r.textContent).not.toMatch(/No new signal|started or stopped/);
      fireEvent.keyDown(document, { key: "Escape" });
    });

    it("says there is no new signal when the record holds none", async () => {
      expect(await record(onCard())).toHaveTextContent("No new signal this night.");
    });
  });

  it("prints a leaving's reason once when it is also a line of the night", async () => {
    const fall = left().reasons[0];
    const both = company("ONCE", {
      tier: "left_armed",
      cards: [onCard({ tier: "left_armed", side: "lost", changes: ["no_longer_armed"], armed: false, left: left() })],
      events: [event({ kind: fall.kind, change: "risk_new", entry: false, label: fall.label, on: fall.on, figures: fall.figures, sources: fall.sources })],
    });
    shown({ ...BUSY, companies: [...BUSY.companies, both] });
    open();
    await userEvent.click(screen.getByText("ONCE Works"));
    expect(within(screen.getByRole("dialog")).getAllByText(fall.label)).toHaveLength(1);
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
    shown(night({ lines: 0 }));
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

describe("no line of the payload is lost on the way to the page", () => {
  const change = (e: Parameters<typeof event>[0]) => event({ label: "", ...e });
  const on = (thesis_id: string, tier: CompanyOut["tier"], over = {}) => onCard({ thesis_id, tier, changes: [], armed: false, ...over });
  // one company per tier and per kind of change, the busy ones with several events, more per list than it first shows
  const all: CompanyOut[] = [
    ...Array.from({ length: 12 }, (_, i) => company(`ARM${i}`, { events: [change({ label: `arm breakout ${i}` }), change({ kind: "laggard", label: `arm laggard ${i}` })] })),
    ...Array.from({ length: 11 }, (_, i) =>
      company(`OUT${i}`, {
        tier: "left_armed",
        cards: [
          on("t-grid", "left_armed", { changes: ["no_longer_armed"], side: "lost", left: left({ reasons: [{ ...left().reasons[0], label: `left reason ${i}` }] }) }),
          on("t-coal", "left_armed", { changes: ["no_longer_armed"], side: "lost", left: left({ code: "stopped", reasons: [{ ...left().reasons[0], label: `stopped reason ${i}` }] }) }),
        ],
        events: [change({ change: "trigger_gone", label: `gone ${i}` }), change({ kind: "breakdown", change: "risk_new", entry: false, label: `fall ${i}` })],
      }),
    ),
    ...Array.from({ length: 9 }, (_, i) =>
      company(`NEWS${i}`, { ...routine("news"), events: [change({ kind: "insider", news: true, label: `bought ${i}` }), change({ kind: "dilution_risk", change: "risk_new", news: true, entry: false, label: `diluted ${i}` })] }),
    ),
    company("WATCH", { tier: "other_new", cards: [on("t-grid", "other_new", { changes: ["new_watch"] })], events: [] }),
    company("REDATE", { ...routine("still_firing"), events: [change({ change: "trigger_redated", previous_on: "2026-10-20", label: "redated" })] }),
    company("STOP", { ...routine("stopped"), events: [change({ change: "trigger_gone", label: "stopped firing" })] }),
    company("FALL", { ...routine("fell_back"), events: [change({ kind: "breakdown", change: "risk_new", entry: false, label: "fell" })] }),
    company("BROKE", { ...routine("broke_out"), events: [change({ label: "broke" })] }),
    company(null, { ...routine("broke_out"), events: [change({ label: "broke with no name" })] }),
    ...Array.from({ length: 26 }, (_, i) =>
      company(`LOW${i}`, { ...routine("still_below"), events: [change({ kind: "breakdown", change: "risk_new", entry: false, continuing: true, label: `below ${i}` })] }),
    ),
  ];
  const d = night({
    lines: 99,
    lead: { kind: "newly_armed", thesis_id: "t-grid", company_ids: all.slice(0, 10).map((c) => c.security_id), broke_out: 10, why: {} },
    companies: all,
    news: all.flatMap((c) => c.events.flatMap((e, i) => (e.news ? [{ security_id: c.security_id, event: i }] : []))),
    cards: [
      card("t-grid", "Grid parts", { state_before: "warming", entry_window: { on: "2026-10-30", days: 1 } }),
      card("t-coal", "Coal tar", { state: "warming", state_before: "armed", exit_by: { on: "2026-10-28", days: null } }),
      card("t-new", "Fresh card", { new: true, state_before: null, armed_before: null }),
      ...Array.from({ length: 10 }, (_, i) => card(`t-key${i}`, `Key card ${i}`, { keys: [{ label: "Confirmation", turned: i % 2 === 0 }] })),
    ],
  });

  it("every company opens from the front view, and its record holds each of its events, reasons and cards", async () => {
    shown(d);
    open();
    for (const more of screen.getAllByRole("button", { name: /^Show (all|names)/ })) fireEvent.click(more);
    const front = screen.getByTestId("fp-lead").closest(".fp-wrap")!;
    for (const c of all) {
      const name = c.name ?? "A company with no name on file";
      const story = [...front.querySelectorAll<HTMLButtonElement>("button")].find((b) => b.textContent!.includes(name));
      expect(story, `${name} is on the front view`).toBeDefined();
      fireEvent.click(story!);
      const record = screen.getByRole("dialog");
      for (const e of c.events) expect(within(record).getByText(e.label)).toBeInTheDocument();
      for (const k of c.cards) {
        expect(within(record).getAllByText(d.cards.find((x) => x.thesis_id === k.thesis_id)!.name).length).toBeGreaterThan(0);
        for (const r of k.left?.reasons ?? []) expect(within(record).getByText(r.label)).toBeInTheDocument();
        if (k.changes.includes("armed")) expect(record).toHaveTextContent("newly armed");
        if (k.changes.includes("no_longer_armed")) expect(record).toHaveTextContent("left Armed");
        if (k.changes.includes("new_watch")) expect(record).toHaveTextContent("new on watch");
      }
      fireEvent.keyDown(document, { key: "Escape" });
      expect(screen.queryByRole("dialog")).toBeNull();
    }
  });

  it("every change of a card itself is on the front view", () => {
    shown(d);
    open();
    for (const more of screen.getAllByRole("button", { name: /^Show all/ })) fireEvent.click(more);
    const under = (title: string) => screen.getByRole("heading", { name: title }).parentElement!;
    expect(under("Into Armed")).toHaveTextContent("Grid parts");
    expect(under("Out of Armed")).toHaveTextContent("Coal tar");
    expect(under("New cards")).toHaveTextContent("Fresh card");
    for (let i = 0; i < 10; i++) expect(under("Keys turned")).toHaveTextContent(`Key card ${i} Confirmation ${i % 2 === 0 ? "on" : "off"}`);
    expect(under("Exit-by reached")).toHaveTextContent("Coal tar, Oct 28");
    expect(screen.getByText("1 day left, closes Oct 30").parentElement).toHaveTextContent("Grid parts");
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

  it("a card whose only change is a closing entry window says so", async () => {
    shown(night({ cards: [card("t-grid", "Grid", { entry_window: { on: "2026-10-30", days: 1 } })] }));
    open();
    await userEvent.click(screen.getByRole("button", { name: "Night map" }));
    expect(screen.getByRole("complementary", { name: "Grid" })).toHaveTextContent("Entry window: 1 day left, closes Oct 30");
  });

  it("gives the reason beside the run in the picked card's rows", async () => {
    shown(BUSY);
    open();
    await userEvent.click(screen.getByRole("button", { name: "Night map" }));
    const pane = screen.getByRole("complementary", { name: "Grid parts: small" });
    expect(within(pane).getByText("GONE Works").closest("button")).toHaveTextContent("Closed below its level. Armed 5 sessions, −6.0% since Oct 21");
  });

  it("places a square on the side its change speaks for, the loudest nearest the middle", () => {
    const [row] = mapRows(BUSY);
    expect(row.gained.map((s) => s.on.tier)).toEqual(["newly_armed", "newly_armed", "news"]);
    expect(row.lost.at(-1)!.on.tier).toBe("left_armed");
    expect(row.lost.length + row.gained.length).toBe(BUSY.companies.length);
  });
});
