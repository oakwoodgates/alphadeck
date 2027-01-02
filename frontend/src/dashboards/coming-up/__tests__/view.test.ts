import { describe, expect, it } from "vitest";

import { addDays, daysBetween, mondayOf } from "../days";
import type { ComingUpOut, EntryOut } from "../useComingUp";
import { dayOf, frontOf, hiddenBy, joinClose, leadOf, runwayOf, stack, tallyOf, viewOf, wallOf, type Filters } from "../view";
import { BUSY, CARDS, TODAY, card, dated, event, payload, range } from "./ahead";

const NONE: Filters = { off: new Set(), text: "", cardIds: null };
const whole = (d: ComingUpOut) => viewOf(d, NONE);
const keys = (list: readonly EntryOut[]) => list.map((e) => e.key);

/** Every event of the Coming Up view, once per place that holds it. */
function placed(d: ComingUpOut): string[] {
  const f = frontOf(whole(d));
  return keys([
    ...f.calendar.flatMap((x) => x.entries),
    ...f.months.flatMap((m) => m.entries),
    ...f.further,
    ...[...f.nearRanges, ...f.otherRanges].flatMap((r) => r.entries),
    ...Object.values(f.pencil).flat(),
  ]);
}

describe("the Coming Up view holds every event once", () => {
  it("on a busy workspace", () => {
    expect(placed(BUSY).sort()).toEqual(keys(BUSY.entries).sort());
  });

  // today moves over a year end, a month end and both US clock changes
  it.each(["2026-12-28", "2026-12-31", "2027-01-01", "2027-02-28", "2027-03-07", "2027-03-14", "2026-11-01"])("when today is %s", (today) => {
    const entries = Array.from({ length: 420 }, (_, i) => dated(`Day ${i}`, addDays(today, i), ["t-moss"]));
    for (let i = 0; i < 200; i++) entries.push(range(`Range ${i}`, i % 7 ? addDays(today, i * 3 - 30) : null, i % 5 || i % 7 === 0 ? addDays(today, i * 3) : null, ["t-moss"]));
    const d = payload([card("t-moss", "Moss gardens")], entries, { today });
    expect(placed(d).sort()).toEqual(keys(entries).sort());
  });
});

describe("the three-week calendar", () => {
  it.each([
    ["2026-12-30", "2026-12-28", "2027-01-17"],
    ["2027-03-10", "2027-03-08", "2027-03-28"],
    ["2026-10-28", "2026-10-26", "2026-11-15"],
  ])("from %s runs 21 days in a row, Monday first", (today, first, last) => {
    const days = frontOf(whole(payload(CARDS, [], { today }))).calendar.map((d) => d.on);
    expect(days).toHaveLength(21);
    expect([days[0], days[20]]).toEqual([first, last]);
    expect(days[0]).toBe(mondayOf(today));
    days.slice(1).forEach((d, i) => expect(daysBetween(days[i], d)).toBe(1));
  });
});

describe("the lead", () => {
  const lead = (...entries: EntryOut[]) => leadOf(whole(payload(CARDS, entries)));
  it("is the date the most cards share, over all of that day's events", () => {
    expect(leadOf(whole(BUSY))).toMatchObject({ on: "2027-01-14", cards: 3 });
  });
  it("is the soonest on a tie", () => {
    expect(lead(dated("Late", "2027-01-20", ["t-moss", "t-nets"]), dated("Soon", "2027-01-08", ["t-moss", "t-kites"]))?.on).toBe("2027-01-08");
  });
  it("counts a card once when it holds two of the day's events", () => {
    const got = lead(dated("A", "2027-01-08", ["t-moss"]), dated("B", "2027-01-08", ["t-moss"]), dated("C", "2027-01-20", ["t-moss", "t-nets"]));
    expect(got).toMatchObject({ on: "2027-01-20", cards: 2 });
  });
  it("looks 30 days ahead and no further", () => {
    expect(lead(dated("Edge", "2027-02-01", ["t-moss"]))?.on).toBe("2027-02-01");
    expect(lead(dated("Past the edge", "2027-02-02", ["t-moss"]))).toBeNull();
  });
  it("never comes from a range or from words", () => {
    expect(lead(range("Whole month", "2027-01-01", "2027-01-31", ["t-moss", "t-nets"]), event("Words", ["t-moss"], { place: "no_timing" }))).toBeNull();
  });
});

describe("a day", () => {
  it("marks an open window as Armed only for an Armed card", () => {
    const d = dayOf(whole(BUSY), "2027-01-08");
    expect(d.armedWindows.map((c) => c.thesis_id)).toEqual(["t-harbor"]);
    expect(d.otherWindows.map((c) => c.thesis_id)).toEqual(["t-kites"]);
  });
  it("holds no passed deadline", () => {
    expect(dayOf(whole(BUSY), "2026-12-31").exits).toEqual([]);
  });
});

describe("the filters", () => {
  it("unfiltered, hand back the payload's own lists", () => {
    const v = whole(BUSY);
    expect(v.entries).toBe(BUSY.entries);
    expect(v.cards).toBe(BUSY.cards);
    expect(v.filtered).toBe(false);
    expect(hiddenBy(v)).toEqual({ events: 0, cards: 0, partly: [] });
  });
  it("count what they hide", () => {
    const v = viewOf(BUSY, { ...NONE, off: new Set(["company"]) });
    expect(hiddenBy(v)).toEqual({ events: BUSY.entries.filter((e) => e.kind_group === "company").length, cards: 0, partly: [] });
  });
  it("match wording or a card's name, in any case", () => {
    expect(viewOf(BUSY, { ...NONE, text: " TUNNEL " }).entries.map((e) => e.label)).toEqual(["Tunnel"]);
    const nets = viewOf(BUSY, { ...NONE, text: "fishing" });
    expect(nets.entries.map((e) => e.label).sort()).toEqual(["Net quotas", "Rope supply"]);
  });
  it("keep only a playbook's cards on a shared event", () => {
    const v = viewOf(BUSY, { ...NONE, cardIds: new Set(["t-kites"]) });
    expect(v.cards.map((c) => c.thesis_id)).toEqual(["t-kites"]);
    expect(v.entries.find((e) => e.label === "Port vote")?.on_cards.map((o) => o.thesis_id)).toEqual(["t-kites"]);
  });
  it("keep count of the cards they take off a shared event", () => {
    for (const f of [{ cardIds: new Set(["t-kites"]) }, { text: "kite makers" }]) {
      const v = viewOf(BUSY, { ...NONE, ...f });
      expect(tallyOf(v.entries.filter((e) => e.label === "Port vote"))).toEqual({ all: 2, hidden: 1 });
      expect(hiddenBy(v).partly.map((e) => e.label).sort()).toEqual(["Old hearing", "Port vote"]);
      expect(hiddenBy(v).cards).toBe(4);
    }
  });
  it("move the lead with them", () => {
    expect(leadOf(viewOf(BUSY, { ...NONE, off: new Set(["law"]) }))?.on).not.toBe("2027-01-14");
  });
});

describe("the same catalyst entered twice on one card", () => {
  const twice = dated("Port vote", "2027-01-08", ["t-moss", "t-moss"]);
  const shared = dated("Net fair", "2027-01-20", ["t-moss", "t-nets"]);
  const v = whole(payload(CARDS, [twice, shared]));
  it("is one card: it does not win the lead", () => {
    expect(tallyOf([twice])).toEqual({ all: 1, hidden: 0 });
    expect(leadOf(v)).toMatchObject({ on: "2027-01-20", cards: 2 });
  });
  it("is drawn once on the card's lane", () => {
    const lane = runwayOf(v, "2027-05-02").lanes.find((l) => l.card.thesis_id === "t-moss")!;
    expect(lane.days.map((d) => keys(d.entries))).toEqual([[twice.key], [shared.key]]);
  });
});

describe("the Runway", () => {
  const ids = (e: EntryOut, id: string) => e.on_cards.some((o) => o.thesis_id === id);
  it.each(["2027-02-13", "2027-05-02", "2028-01-02"])("accounts for every dated and ranged event of every card up to %s", (end) => {
    const r = runwayOf(whole(BUSY), end);
    for (const lane of [...r.lanes, ...r.rest]) {
      const got = keys([...lane.days.flatMap((d) => d.entries), ...lane.ranges.flatMap((x) => x.entries), ...lane.tooLong, ...lane.after]);
      const want = BUSY.entries.filter((e) => (e.place === "dated" || e.place === "range") && ids(e, lane.card.thesis_id));
      expect(got.sort()).toEqual(keys(want).sort());
    }
    expect([...r.lanes, ...r.rest]).toHaveLength(CARDS.length);
  });
  it("leaves off a range longer than a quarter or with an open end", () => {
    const { lanes, rest } = runwayOf(whole(BUSY), "2027-05-02");
    expect(lanes.find((l) => l.card.thesis_id === "t-harbor")?.tooLong.map((e) => e.label)).toEqual(["New pier"]);
    expect(rest.find((l) => l.card.thesis_id === "t-nets")?.tooLong.map((e) => e.label)).toEqual(["Net quotas"]);
  });
  it("joins marks that would touch and loses none", () => {
    expect(joinClose([0, 2, 4, 9], (n) => n, 5)).toEqual([[0, 2, 4], [9]]);
  });
  it("never lets two bars in one row overlap", () => {
    const bars = [{ left: 0, width: 30 }, { left: 10, width: 5 }, { left: 31, width: 9 }, { left: 20, width: 40 }];
    const rows = stack(bars, 1);
    expect(rows.flat()).toHaveLength(4);
    for (const row of rows) row.slice(1).forEach((b, i) => expect(row[i].left + row[i].width + 1).toBeLessThanOrEqual(b.left));
  });
});

describe("the Month Wall", () => {
  const wall = wallOf(whole(BUSY));
  const months = [...wall.first, ...wall.later];
  it("holds every dated event, and every range that is not wider than a month", () => {
    const got = keys(months.flatMap((m) => [...m.days.flatMap((d) => d.entries), ...m.ranges]));
    const ahead = BUSY.entries.filter((e) => e.place === "dated" || e.place === "range");
    expect(new Set(got).size).toBe(got.length);
    expect(got.length + wall.wider).toBe(ahead.length);
    expect(wall.wider).toBe(4);
  });
  it("shows four months, then the later ones that hold anything, and names the gap", () => {
    expect(wall.first.map((m) => m.month)).toEqual(["2027-01", "2027-02", "2027-03", "2027-04"]);
    expect(wall.later.map((m) => m.month)).toEqual(["2027-05", "2028-04", "2028-07"]);
    expect(wall.skipped).toHaveLength(12);
  });
  it("gives each month its whole run of days over a year end and a clock change", () => {
    const w = wallOf(whole(payload(CARDS, [], { today: "2026-12-15" })));
    expect(w.first.map((m) => [m.month, m.days.length])).toEqual([["2026-12", 31], ["2027-01", 31], ["2027-02", 28], ["2027-03", 31]]);
  });
  it("starts today's month on its first day", () => expect(wall.first[0].days[0].on).toBe(`${TODAY.slice(0, 7)}-01`));
});
