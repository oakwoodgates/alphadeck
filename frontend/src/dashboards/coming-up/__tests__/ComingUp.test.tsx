import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { PlaybookListItemOut } from "../../../api/buildHooks";
import { setRecordStart } from "../../__tests__/recordStart";
import ComingUp from "../ComingUp";
import type { ComingUpOut } from "../useComingUp";
import { BUSY, CARDS, card, dated, event, payload, range } from "./ahead";

// The page with its one read stubbed. Every control is used from the keyboard: a fold, a count or a list that only a
// mouse reaches would hide events.

const h = vi.hoisted(() => ({ useComingUp: vi.fn(), playbooks: [] as PlaybookListItemOut[] }));
vi.mock("../useComingUp", () => ({ useComingUp: h.useComingUp }));
vi.mock("../../../api/buildHooks", async (orig) => ({
  ...(await orig<typeof import("../../../api/buildHooks")>()),
  usePlaybooks: () => ({ data: h.playbooks }),
}));
vi.mock("../../../api/hooks", async (orig) =>
  (await import("../../__tests__/recordStart")).withRecordStartStub(await orig<typeof import("../../../api/hooks")>()),
);

const read = (over: object) => h.useComingUp.mockReturnValue({ data: undefined, isLoading: false, isFetching: false, error: null, ...over });
const playbook = (...ids: string[]) =>
  ({ id: "p1", name: "Waterfront", cards: ids.map((thesis_id) => ({ thesis_id })) }) as PlaybookListItemOut;
const opened = vi.fn();
const Where = () => <i data-testid="where">{useLocation().search}</i>;

function show(data: ComingUpOut, at = "/dashboards/coming-up") {
  read({ data });
  return render(
    <MemoryRouter initialEntries={[at]}>
      <ComingUp asof={data.today} onSelectThesis={opened} />
      <Where />
    </MemoryRouter>,
  );
}

const button = (name: string | RegExp, within_: HTMLElement = document.body) => within(within_).getByRole("button", { name });
/** Focus and press Enter: fails for anything that is not a real control. */
async function press(el: HTMLElement) {
  act(() => el.focus());
  expect(el).toHaveFocus();
  await userEvent.keyboard("{Enter}");
}
const keysIn = (attr: "event" | "detail", root: ParentNode = document) => [...root.querySelectorAll<HTMLElement>(`[data-${attr}]`)].map((el) => el.dataset[attr]!);
const drawer = () => screen.getByRole("dialog");
async function closeDrawer() {
  await userEvent.keyboard("{Escape}");
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
}

beforeEach(() => {
  opened.mockReset();
  h.playbooks = [];
  setRecordStart(null);
});

describe("Coming Up", () => {
  it("reaches every catalyst of every card by keyboard, and the counts add up", async () => {
    const { container } = show(BUSY);
    const seen = new Set<string>();
    const look = () => keysIn("event", container).forEach((k) => seen.add(k));

    for (const el of screen.getAllByRole("button", { name: /more this day$/ })) {
      await press(el);
      keysIn("detail", drawer()).forEach((k) => seen.add(k));
      await closeDrawer();
      expect(el).toHaveFocus();
    }
    await press(button(/more with a later or open end$/));
    for (const el of screen.queryAllByRole("button", { name: /^\d+ more events?$/ })) await press(el);
    for (const el of container.querySelectorAll<HTMLElement>(".cu-wrow")) {
      await press(el);
      look();
    }
    for (const el of container.querySelectorAll<HTMLButtonElement>(".cu-desk button")) {
      await press(el);
      look();
    }

    expect([...seen].sort()).toEqual(BUSY.entries.map((e) => e.key).sort());
    const lines = BUSY.entries.filter((e) => seen.has(e.key)).reduce((n, e) => n + e.on_cards.length, 0);
    expect(lines).toBe(BUSY.counts.all);
    expect(BUSY.cards.reduce((n, c) => n + c.catalysts, 0)).toBe(BUSY.counts.all);
  });

  it("leads with the date the most cards share and says the rule", () => {
    show(BUSY);
    const lead = screen.getByTestId("cu-lead");
    expect(lead).toHaveTextContent("12days to");
    expect(lead).toHaveTextContent("3 of your cards share this date.");
    expect(lead).toHaveTextContent("The lead is the date in the next 30 days that the most cards share, the soonest on a tie.");
    expect(within(lead).queryByRole("note")).toBeNull();
  });

  it("says so when nothing is dated soon", () => {
    show(payload(CARDS, [dated("Far", "2027-08-01", ["t-moss"])]));
    expect(screen.getByRole("heading", { name: "Nothing dated in the next 30 days" })).toBeInTheDocument();
  });

  it("gives a busy day's events and deadlines in one panel", async () => {
    show(BUSY);
    await press(button("4 more this day"));
    expect(keysIn("detail", drawer())).toHaveLength(6);
  });

  it("opens an event with each card's own words and leads to the card", async () => {
    const { container } = show(BUSY);
    const second = BUSY.entries[1];
    await press(container.querySelector<HTMLElement>(`.cu-cal [data-event="${second.key}"]`)!);
    expect(drawer()).toHaveTextContent("Timing as written: “mid-month”.");
    await press(button("Open Lantern oil", drawer()));
    expect(opened).toHaveBeenCalledWith("t-lamps");
  });

  it("prints words it cannot place as written, by reason, and never as a day", async () => {
    const { container } = show(BUSY);
    await press(button(/^3 ?events that cannot be placed$/));
    const list = container.querySelector<HTMLElement>(".cu-band.is-last")!;
    expect(list).toHaveTextContent("about Aug 19, 2027 Keel laying");
    expect(list).toHaveTextContent("The words name one day. Only a date on the card puts an event on the calendar.");
    expect(within(list).getAllByRole("heading", { level: 3 })).toHaveLength(3);
  });

  it("marks orange only for an Armed card's window", () => {
    const { container } = show(BUSY);
    const day = container.querySelector<HTMLElement>('[data-day="2027-01-08"]')!;
    expect([...day.querySelectorAll(".is-armed")].map((e) => e.textContent)).toEqual(["1 entry window ends"]);
    expect(container.querySelectorAll(".cu-cal .is-armed")).toHaveLength(1);
  });

  it("counts the deadlines after the calendar and leads to them", async () => {
    show(BUSY);
    expect(screen.getByText(/After these weeks: 2 exit-bys/)).toBeInTheDocument();
    await press(screen.getAllByRole("button", { name: "Runway" })[1]);
    expect(screen.getByRole("heading", { level: 1, name: "Runway" })).toBeInTheDocument();
  });

  it("runs the calendar over a year end without losing or repeating a day", () => {
    const today = "2026-12-30";
    const { container } = show(payload(CARDS, [dated("New year hearing", "2027-01-01", ["t-moss"])], { today }));
    const days = [...container.querySelectorAll<HTMLElement>("[data-day]")].map((d) => d.dataset.day!);
    expect(days).toHaveLength(21);
    expect(new Set(days).size).toBe(21);
    expect(container.querySelector('[data-day="2027-01-01"] .cu-h')).toHaveTextContent("New year hearing");
  });

  it("runs the calendar over the spring clock change", () => {
    const { container } = show(payload(CARDS, [dated("Sunday fair", "2027-03-14", ["t-moss"])], { today: "2027-03-12" }));
    const week = [...container.querySelectorAll<HTMLElement>("[data-day]")].slice(5, 9).map((d) => d.dataset.day);
    expect(week).toEqual(["2027-03-13", "2027-03-14", "2027-03-15", "2027-03-16"]);
    expect(container.querySelector('[data-day="2027-03-14"] .cu-h')).toHaveTextContent("Sunday fair");
  });
});

describe("the filters", () => {
  const field = () => screen.getByRole("searchbox", { name: "Filter by card or wording" });

  it("say they are on beside the lead and how much they hide, and Clear gives back the same page", async () => {
    h.playbooks = [playbook("t-harbor")];
    const { container } = show(BUSY);
    const before = container.innerHTML;

    await press(button("Company news Company news"));
    const off = BUSY.entries.filter((e) => e.kind_group === "company").length;
    expect(screen.getByRole("status")).toHaveTextContent(`Your filters hide ${off} of ${BUSY.entries.length} events. Clear filters`);
    expect(within(screen.getByTestId("cu-lead")).getByRole("note")).toHaveTextContent("Filtered. This lead is picked only from the events and cards your filters leave.");

    await userEvent.type(field(), "crane");
    await userEvent.selectOptions(screen.getByRole("combobox"), "p1");
    expect(container.innerHTML).not.toBe(before);

    await press(button("Clear filters"));
    expect(screen.queryByRole("status")).toBeNull();
    expect(container.innerHTML).toBe(before);
  });

  it("keep an event's own number of cards, in the lead, the calendar and the panel", async () => {
    h.playbooks = [playbook("t-kites")];
    const { container } = show(BUSY);
    await userEvent.selectOptions(screen.getByRole("combobox"), "p1");
    const lead = screen.getByTestId("cu-lead");
    expect(lead).toHaveTextContent("2 of your cards share this date, 1 hidden by your filters.");
    expect(lead).not.toHaveTextContent("On one card");
    const line = container.querySelector<HTMLElement>('.cu-cal [data-day="2027-01-14"] .cu-ev')!;
    expect(line).toHaveTextContent("Port vote 2 cards, 1 hidden by your filters");
    expect(screen.getByRole("status")).toHaveTextContent("and 4 of 5 cards. 2 events shown are also on 2 cards your filters hide.");
    await press(line);
    expect(drawer()).toHaveTextContent("On 2 cards, 1 hidden by your filters");
  });

  it("do the same for a card found by its name", async () => {
    show(BUSY);
    await userEvent.type(field(), "kite makers");
    expect(screen.getByTestId("cu-lead")).toHaveTextContent("2 of your cards share this date, 1 hidden by your filters.");
  });

  it("say on an opened card how many of its events they hide", async () => {
    const data = payload([CARDS[3]], [
      dated("Canal vote", "2027-01-12", ["t-moss"]),
      dated("Canal results", "2027-01-13", ["t-moss"], { kind_group: "earnings" }),
      dated("Canal launch", "2027-01-14", ["t-moss"], { kind_group: "company" }),
    ]);
    show(data, "/dashboards/coming-up?view=runway");
    await press(button("Earnings and data Earnings and data"));
    await press(button("Company news Company news"));
    await press(button("Moss gardens: No recorded call"));
    expect(drawer()).toHaveTextContent("1 of 3 events on this card, 2 hidden by your filters.");
  });

  it.each([
    ["", ["Nothing dated in the next 30 days with your filters on", "Nothing dated with your filters on.", "Nothing on these days with your filters on.", "No event has a range ahead with your filters on."]],
    ["?view=runway", ["No card has anything to draw in this span with your filters on."]],
    ["?view=wall", ["No dated event with your filters on."]],
  ])("are named wherever they leave nothing (%s)", async (q, lines) => {
    show(BUSY, `/dashboards/coming-up${q}`);
    await userEvent.type(field(), "no such words");
    for (const line of lines) expect(screen.getByText(line)).toBeInTheDocument();
    expect(screen.queryByText(/Nothing here is hidden/)).toBeNull();
  });

  it("hold across the three views", async () => {
    show(BUSY);
    await userEvent.type(field(), "tunnel");
    for (const name of ["Runway", "Month Wall", "Coming Up"]) {
      await press(within(screen.getByRole("group", { name: "View" })).getByRole("button", { name }));
      expect(screen.getByRole("status")).toHaveTextContent(`hide ${BUSY.entries.length - 1} of`);
    }
  });
});

describe("the same catalyst entered twice on one card", () => {
  const twice = dated("Port vote", "2027-01-14", ["t-moss", "t-moss"]);
  const again = range("Crane order", "2027-02-01", "2027-02-28", ["t-moss", "t-moss", "t-nets"]);
  const old = event("Old hearing", ["t-moss", "t-moss"], { place: "passed", on: "2026-12-30" });
  const data = payload([CARDS[3], CARDS[4]], [twice, again, old]);

  it.each(["", "?view=runway", "?view=wall"])("gives no repeated key, its panels included (%s)", async (q) => {
    const errors = vi.spyOn(console, "error").mockImplementation(() => {});
    const { container } = show(data, `/dashboards/coming-up${q}`);
    for (const el of container.querySelectorAll<HTMLElement>("button.cu-ev, button.cu-day, .cu-pin, .cu-fuzzy, .cu-lanecard, .cu-desk button:enabled")) {
      await press(el);
      if (screen.queryByRole("dialog")) await closeDrawer();
    }
    expect(errors.mock.calls.filter((c) => String(c[0]).includes("same key"))).toEqual([]);
    errors.mockRestore();
  });

  it("is one card on the page, says it is entered twice in the panel, and stays in the totals", async () => {
    const { container } = show(data);
    expect(screen.getByTestId("cu-lead")).toHaveTextContent("On one card.");
    expect(screen.getByTestId("cu-lead").querySelectorAll(".cu-cards > span")).toHaveLength(1);
    const line = container.querySelector<HTMLElement>(`.cu-cal [data-event="${twice.key}"]`)!;
    expect(line.textContent).toBe("Port vote");
    await press(line);
    expect(within(drawer()).getAllByRole("button", { name: "Open Moss gardens" })).toHaveLength(1);
    expect(drawer()).toHaveTextContent("Entered twice on this card.");
    await closeDrawer();
    expect(screen.getByText(/7 catalysts on them: 2 dated, 3 with a range, 2 passed/)).toBeInTheDocument();
    expect(button(/with a date that passed/)).toHaveTextContent("1event with a date that passed, entered 2 times across your cards");
  });

  it("is drawn once on its lane", () => {
    const { container } = show(data, "/dashboards/coming-up?view=runway");
    expect(container.querySelectorAll('[data-lane="t-moss"] .cu-pin')).toHaveLength(1);
    expect(container.querySelector('[data-lane="t-moss"] .cu-pincount')).toBeNull();
    expect(container.querySelector('[data-lane="t-moss"] .cu-fuzzy')).toHaveTextContent(/^$/);
  });
});

describe("a card's state", () => {
  it("is a word on its lane and in a day's deadlines, not only a color", async () => {
    show(BUSY, "/dashboards/coming-up?view=runway");
    for (const [id, word] of [["t-harbor", "Armed"], ["t-kites", "Warming"], ["t-moss", "No recorded call"]]) {
      expect(document.querySelector(`[data-lane="${id}"] .cu-lanestate`)).toHaveTextContent(word);
    }
    await press(within(screen.getByRole("group", { name: "View" })).getByRole("button", { name: "Month Wall" }));
    await press(button("Wednesday, January 20, 1 exit-by"));
    const pane = screen.getByRole("complementary", { name: "The chosen day" });
    expect(within(pane).getByRole("heading", { name: "Exit-by" }).parentElement).toHaveTextContent("Warming, entry window ends Jan 8, exit-by Jan 20.");
  });
});

describe("the calendar's heading", () => {
  it.each([
    ["2027-01-02", "Three weeks, Dec 28, 2026 to Jan 17, 2027"],
    ["2027-03-14", "Three weeks, Mar 8 to Mar 28"], // a Sunday: two weeks and today are left
  ])("names its own days on %s", (today, name) => {
    show(payload(CARDS, [], { today }));
    expect(screen.getByRole("heading", { name })).toBeInTheDocument();
  });
});

describe("the address", () => {
  it("holds the view, so Back from a card returns to it, and keeps what else is there", async () => {
    show(BUSY, "/dashboards/coming-up?view=wall&asof=x");
    expect(screen.getByRole("heading", { level: 1, name: "Month Wall" })).toBeInTheDocument();
    await press(within(screen.getByRole("group", { name: "View" })).getByRole("button", { name: "Runway" }));
    expect(screen.getByTestId("where")).toHaveTextContent("?view=runway&asof=x");
    await press(within(screen.getByRole("group", { name: "View" })).getByRole("button", { name: "Coming Up" }));
    expect(screen.getByTestId("where")).toHaveTextContent("?asof=x");
  });
});

describe("Runway", () => {
  const at = "/dashboards/coming-up?view=runway";
  const lane = (id: string) => document.querySelector<HTMLElement>(`[data-lane="${id}"]`)!;

  it("says it is about signals and events", () => {
    show(BUSY, at);
    expect(screen.getByText("Signals and events: what lands on each card, and how long the card's signal stays valid.")).toBeInTheDocument();
  });

  it("lists by keyboard what a card's row leaves off", async () => {
    show(BUSY, at);
    const more = button("2 events not drawn for Harbor cranes: the rebuild");
    expect(more).toHaveTextContent("+2 not drawn");
    await press(more);
    expect(drawer()).toHaveTextContent("New pier");
    expect(drawer()).toHaveTextContent("Harbor bridge opens");
    await closeDrawer();
    expect(more).toHaveFocus();
  });

  it("names a card with nothing to draw and opens its events", async () => {
    show(BUSY, at);
    await press(button("Fishing nets (1 not drawn)"));
    expect(drawer()).toHaveTextContent("Net quotas");
    expect(drawer()).toHaveTextContent("Rope supply");
  });

  it.each(["6 weeks", "4 months", "1 year"])("reaches every event ahead by keyboard at %s", async (span) => {
    const { container } = show(BUSY, at);
    await press(button(span));
    const seen = new Set<string>();
    for (const el of container.querySelectorAll<HTMLElement>(".cu-pin, .cu-fuzzy, .cu-left, .cu-rest button")) {
      await press(el);
      keysIn("detail", drawer()).forEach((k) => seen.add(k));
      await closeDrawer();
    }
    const ahead = BUSY.entries.filter((e) => e.place === "dated" || e.place === "range");
    expect(ahead.filter((e) => !seen.has(e.key)).map((e) => e.label)).toEqual([]);
  });

  it("draws a window orange only when the card is Armed", () => {
    show(BUSY, at);
    expect(lane("t-harbor").querySelector(".cu-window")).toHaveClass("is-armed");
    expect(lane("t-kites").querySelector(".cu-window")).not.toHaveClass("is-armed");
    expect(lane("t-lamps").querySelector(".cu-window")).toBeNull();
  });
});

describe("Month Wall", () => {
  const at = "/dashboards/coming-up?view=wall";

  it("shows the lead's day first and any day chosen by keyboard", async () => {
    show(BUSY, at);
    const pane = screen.getByRole("complementary", { name: "The chosen day" });
    expect(pane).toHaveTextContent("Thursday, January 14");
    await press(button("Tuesday, January 12, 6 events"));
    expect(keysIn("detail", pane)).toHaveLength(6);
  });

  it("opens the day in the panel where the pane does not fit", async () => {
    vi.stubGlobal("matchMedia", () => ({ matches: true }));
    try {
      show(BUSY, at);
      await press(button("Tuesday, January 12, 6 events"));
      expect(keysIn("detail", drawer())).toHaveLength(6);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("brings the later months and the rest of a month's ranges by keyboard", async () => {
    const { container } = show(BUSY, at);
    expect(screen.queryByRole("region", { name: "April 2028" })).toBeNull();
    await press(button("3 later months with entries, to July 2028"));
    expect(screen.getByRole("region", { name: "April 2028" })).toBeInTheDocument();
    expect(screen.getByText(/^Left out, with nothing on them: June to March 2028, May 2028 to June 2028\.$/)).toBeInTheDocument();
    const feb = screen.getByRole("region", { name: "February" });
    expect(keysIn("event", feb)).toHaveLength(10);
    await press(button("2 more events", feb));
    expect(keysIn("event", feb)).toHaveLength(12);
    expect(container.querySelectorAll(".cu-mon")).toHaveLength(7);
  });

  it("counts the ranges it cannot place under one month and leads to them", async () => {
    show(BUSY, at);
    expect(screen.getByText(/^4 events with a range over more than one month/)).toBeInTheDocument();
    await press(button("See them on Coming Up"));
    expect(screen.getByRole("heading", { level: 1, name: "Coming Up" })).toBeInTheDocument();
  });
});

describe("with little to show", () => {
  it.each(["", "?view=runway", "?view=wall"])("an empty workspace gets one plain sentence (%s)", (q) => {
    show(payload([], []), `/dashboards/coming-up${q}`);
    expect(screen.getByText("No live card yet, so nothing is coming up. Catalysts are added on a card.")).toBeInTheDocument();
    expect(screen.queryByRole("searchbox")).toBeNull();
  });
  it.each(["", "?view=runway", "?view=wall"])("cards with no catalyst still draw (%s)", (q) => {
    show(payload([card("t-moss", "Moss gardens")], []), `/dashboards/coming-up${q}`);
    expect(screen.getByText(/1 card with no catalysts · 1 card with no recorded call/)).toBeInTheDocument();
  });
  it("says when it loads and when it fails", () => {
    read({ isLoading: true });
    const { rerender } = render(<MemoryRouter><ComingUp asof="2027-01-02" onSelectThesis={opened} /></MemoryRouter>);
    expect(screen.getByText("Loading…")).toBeInTheDocument();
    read({ error: new Error("down") });
    rerender(<MemoryRouter><ComingUp asof="2027-01-02" onSelectThesis={opened} /></MemoryRouter>);
    expect(screen.getByRole("alert")).toHaveTextContent("Could not load Coming Up.");
  });
});
