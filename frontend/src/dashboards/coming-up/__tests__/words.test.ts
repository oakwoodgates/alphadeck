import { describe, expect, it } from "vitest";

import { dayOf, viewOf } from "../view";
import { WHY_UNPLACED, againstExit, away, cardCount, cardLine, daySummary, enteredWords, eventsOnCard, hideWords, longDay, monthRuns, nothing, rangeName, shortDay, whenWords, workWords } from "../words";
import { BUSY, CARDS, TODAY, card, dated, event, range } from "./ahead";

describe("dates in words", () => {
  it("name the year only when it is not this one", () => {
    expect(shortDay("2027-01-14", TODAY)).toBe("Jan 14");
    expect(shortDay("2026-12-30", TODAY)).toBe("Dec 30, 2026");
    expect(longDay("2028-04-11", TODAY)).toBe("Tuesday, April 11, 2028");
  });
  it("say how far away a day is", () => {
    expect(["2027-01-02", "2027-01-03", "2027-01-14", "2027-01-01", "2026-12-30"].map((d) => away(d, TODAY))).toEqual(["today", "tomorrow", "12 days", "1 day ago", "3 days ago"]);
  });
  it.each([
    ["2027-02-01", "2027-02-28", "February"],
    ["2028-07-01", "2028-07-31", "July 2028"],
    ["2027-01-01", "2027-03-31", "January to March"],
    ["2028-01-01", "2028-03-31", "January to March 2028"],
    ["2027-12-01", "2028-02-29", "December 2027 to February 2028"],
    ["2027-01-01", "2027-12-31", "2027"],
    ["2027-01-01", "2028-12-31", "2027 to 2028"],
    ["2027-01-21", "2027-01-31", "Jan 21 to Jan 31"],
    ["2026-12-20", "2027-01-10", "Dec 20, 2026 to Jan 10, 2027"],
    [null, "2027-01-12", "By Jan 12"],
    ["2027-02-01", null, "From Feb 1"],
  ])("name the range %s to %s", (start, end, words) => expect(rangeName(start, end, TODAY)).toBe(words));
  it("join months in a row", () => {
    expect(monthRuns(["2027-06", "2027-07", "2027-08", "2028-01"], TODAY)).toBe("June to August, January 2028");
  });
});

describe("an event with no place", () => {
  it("shows its words as written, never a day", () => {
    expect(whenWords(event("A", ["t-moss"], { place: "unplaced", unplaced_reason: "one_day", words: " about Aug 19, 2027 " }), TODAY)).toBe("about Aug 19, 2027");
    expect(whenWords(event("A", ["t-moss"], { place: "no_timing" }), TODAY)).toBe("no timing");
  });
  it("is not told to enter an approximate day as an exact one", () => {
    expect(WHY_UNPLACED.one_day).toBe("The words name one day. Only a date on the card puts an event on the calendar.");
  });
});

describe("a card", () => {
  it("lists only the deadlines still ahead", () => {
    expect(cardLine(CARDS[0], TODAY)).toBe("Armed, entry window ends Jan 8, exit-by Feb 15");
    expect(cardLine(CARDS[2], TODAY)).toBe("Armed");
    expect(cardLine(CARDS[3], TODAY)).toBe("No recorded call");
  });
  it("is set against its exit-by", () => {
    const c = card("x", "X", { state: "armed", exit_by: "2027-02-15" });
    const say = (e: Parameters<typeof againstExit>[0]) => againstExit(e, c, TODAY);
    expect(say(dated("A", "2027-02-14", ["x"]))).toBe("Lands before the exit-by.");
    expect(say(dated("A", "2027-02-15", ["x"]))).toBe("Lands on the exit-by.");
    expect(say(dated("A", "2027-02-16", ["x"]))).toBe("Lands after the exit-by.");
    expect(say(range("A", "2027-02-01", "2027-02-15", ["x"]))).toBe("The whole range ends by the exit-by.");
    expect(say(range("A", "2027-02-16", null, ["x"]))).toBe("The whole range is after the exit-by.");
    expect(say(range("A", "2027-02-01", null, ["x"]))).toBe("The exit-by falls inside the range.");
    expect(againstExit(dated("A", "2027-02-14", ["x"]), CARDS[2], TODAY)).toBeNull();
  });
});

describe("what the filters hide", () => {
  const none = { off: new Set<never>(), text: "", cardIds: null };
  const total = BUSY.entries.length;
  it("is said for events, cards and the cards of an event still shown", () => {
    const kites = viewOf(BUSY, { ...none, cardIds: new Set(["t-kites"]) });
    expect(hideWords(kites)).toBe(`Your filters hide ${total - kites.entries.length} of ${total} events and 4 of 5 cards. 2 events shown are also on 2 cards your filters hide.`);
    expect(hideWords(viewOf(BUSY, { ...none, off: new Set(["earnings"]) }))).toBe(`Your filters hide 1 of ${total} events.`);
  });
  it("is nothing only when nothing is hidden", () => {
    expect(hideWords(viewOf(BUSY, { ...none, cardIds: new Set(CARDS.map((c) => c.thesis_id)) }))).toBe("Your filters hide nothing.");
  });
  it("is said on a count, a card and an empty list", () => {
    expect(cardCount({ all: 3, hidden: 0 })).toBe("3 cards");
    expect(cardCount({ all: 3, hidden: 2 })).toBe("3 cards, 2 hidden by your filters");
    expect(eventsOnCard(3, 3)).toBe("3 events on this card.");
    expect(eventsOnCard(1, 3)).toBe("1 of 3 events on this card, 2 hidden by your filters.");
    expect(nothing("No dated event", false)).toBe("No dated event");
    expect(nothing("No dated event", true)).toBe("No dated event with your filters on");
  });
});

it("says a catalyst is entered more than once", () => {
  expect([1, 2, 3].map(enteredWords)).toEqual([null, "Entered twice on this card.", "Entered 3 times on this card."]);
});

it("says a day in one line", () => {
  const v = viewOf(BUSY, { off: new Set(), text: "", cardIds: null });
  expect(daySummary(dayOf(v, "2027-01-08"), TODAY)).toBe("Friday, January 8, 1 entry window ends, 1 entry window ends, not Armed");
});

it("counts catalysts once per card, and the parts add up to the whole", () => {
  const line = workWords(BUSY).join(" ");
  const c = BUSY.counts;
  expect(line).toContain(`${c.all} catalysts on them: ${c.dated} dated`);
  expect(c.dated + c.range + c.passed + c.range_passed + c.unplaced + c.no_timing).toBe(c.all);
});
