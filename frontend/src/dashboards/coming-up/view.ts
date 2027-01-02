import { addDays, addMonths, daysBetween, firstDay, lastDay, mondayOf, monthOf } from "./days";
import type { CardOut, ComingUpOut, EntryOut as Entry, KindGroup, OnCardOut, Place } from "./useComingUp";

// What each view shows, worked out from the one payload (docs/dashboards/coming-up.md). Pure. The browser does this
// and not the API because a filter changes which day the most cards share, so the lead has to follow the filter.

// --- the filters --------------------------------------------------------------------------------------------

export type Filters = {
  /** kind groups switched off; a card's own deadlines have no kind, so this never touches them */
  off: ReadonlySet<KindGroup>;
  /** a case-insensitive match on the event's wording or the card's name */
  text: string;
  /** the chosen playbook's cards; null = every card */
  cardIds: ReadonlySet<string> | null;
};

/** An event as the filters leave it: `on_cards` passes them, `hidden_on` is the rest of the cards it is on. */
export type EntryOut = Entry & { hidden_on?: readonly OnCardOut[] };

/** What is left after the filters. */
export type View = {
  today: string;
  cards: readonly CardOut[];
  entries: readonly EntryOut[];
  /** everything there is, for the counts that say what is hidden */
  all: Pick<ComingUpOut, "cards" | "entries">;
  filtered: boolean;
};

/** An event stays when its kind is on and one of its cards passes; it then lists only the cards that pass. Text found in
 *  the wording keeps every card of the event; text found in a card's name keeps that card. */
export function viewOf(data: ComingUpOut, f: Filters): View {
  const needle = f.text.trim().toLowerCase();
  const filtered = f.off.size > 0 || needle !== "" || f.cardIds !== null;
  const base = { today: data.today, all: data, filtered };
  if (!filtered) return { ...base, cards: data.cards, entries: data.entries };

  const inPlaybook = (id: string) => f.cardIds === null || f.cardIds.has(id);
  const named = new Set(data.cards.filter((c) => c.name.toLowerCase().includes(needle)).map((c) => c.thesis_id));
  const byText = data.entries.flatMap((e) => {
    const worded = e.label.toLowerCase().includes(needle);
    const passes = (o: OnCardOut) => inPlaybook(o.thesis_id) && (worded || named.has(o.thesis_id));
    const on_cards = e.on_cards.filter(passes);
    return on_cards.length > 0 ? [{ ...e, on_cards, hidden_on: e.on_cards.filter((o) => !passes(o)) }] : [];
  });
  const entries = byText.filter((e) => !f.off.has(e.kind_group));
  const withEvent = new Set(byText.flatMap((e) => e.on_cards.map((o) => o.thesis_id)));
  return {
    ...base,
    entries,
    cards: data.cards.filter((c) => inPlaybook(c.thesis_id) && (named.has(c.thesis_id) || withEvent.has(c.thesis_id))),
  };
}

/** A catalyst entered twice on one card is one card here. */
const cardIds = (rows: readonly OnCardOut[]): string[] => [...new Set(rows.map((o) => o.thesis_id))];

/** The cards the filters leave these events on. */
export const cardsOn = (entries: readonly EntryOut[]): string[] => cardIds(entries.flatMap((e) => e.on_cards));

/** How many cards these events are on in all, and how many of those the filters hide. */
export type Tally = { all: number; hidden: number };
export function tallyOf(entries: readonly EntryOut[]): Tally {
  const all = cardIds(entries.flatMap((e) => [...e.on_cards, ...(e.hidden_on ?? [])])).length;
  return { all, hidden: all - cardsOn(entries).length };
}

/** An event's rows by card, in order: more than one row = the same catalyst entered again on that card. */
export const rowsByCard = (e: EntryOut): OnCardOut[][] =>
  cardIds(e.on_cards).map((id) => e.on_cards.filter((o) => o.thesis_id === id));

/** What the filters hide: whole events, cards, and cards of events that are still shown. */
export function hiddenBy(v: View): { events: number; cards: number; partly: EntryOut[] } {
  return {
    events: v.all.entries.length - v.entries.length,
    cards: v.all.cards.length - v.cards.length,
    partly: v.entries.filter((e) => tallyOf([e]).hidden > 0),
  };
}

export const inPlace = (v: View, place: Place): EntryOut[] => v.entries.filter((e) => e.place === place);

// --- days ---------------------------------------------------------------------------------------------------

export type Day = {
  on: string;
  entries: EntryOut[];
  /** the cards whose entry window ends that day, Armed ones apart because only they are marked */
  armedWindows: CardOut[];
  otherWindows: CardOut[];
  exits: CardOut[];
};

/** The cards share of a day: most cards first, then the shorter wording. */
const byCards = (a: EntryOut, b: EntryOut) =>
  cardsOn([b]).length - cardsOn([a]).length || a.label.length - b.label.length || a.label.localeCompare(b.label);

/** One day's events and card deadlines. A passed day holds neither: passed dates are listed apart, and a passed
 *  deadline is not listed at all. */
export function dayOf(v: View, on: string): Day {
  const ahead = on >= v.today;
  const windows = ahead ? v.cards.filter((c) => c.entry_window_end === on) : [];
  return {
    on,
    entries: v.entries.filter((e) => e.place === "dated" && e.on === on).sort(byCards),
    armedWindows: windows.filter((c) => c.state === "armed"),
    otherWindows: windows.filter((c) => c.state !== "armed"),
    exits: ahead ? v.cards.filter((c) => c.exit_by === on) : [],
  };
}

export const isEmptyDay = (d: Day): boolean =>
  d.entries.length + d.armedWindows.length + d.otherWindows.length + d.exits.length === 0;

const datedDays = (v: View): string[] => [...new Set(inPlace(v, "dated").map((e) => e.on!))].sort();

// --- the Coming Up view ------------------------------------------------------------------------------------

export const LEAD_DAYS = 30;
const NEXT_UP = 6;
const CALENDAR_DAYS = 21;
const MONTHS_SHOWN = 3;
export const NEAR_RANGE_DAYS = 90;

/** `cards` = the cards the filters leave, which is what picks the day. */
export type Lead = Day & { cards: number };
export type RangeRow = { key: string; start: string | null; end: string | null; entries: EntryOut[] };
export type Month = { month: string; entries: EntryOut[] };

/** The date in the next LEAD_DAYS days that the most cards share, the soonest on a tie. */
export function leadOf(v: View): Lead | null {
  let best: Lead | null = null;
  for (const on of datedDays(v)) {
    if (daysBetween(v.today, on) > LEAD_DAYS) break;
    const day = dayOf(v, on);
    const cards = cardsOn(day.entries).length;
    if (best === null || cards > best.cards) best = { ...day, cards };
  }
  return best;
}

/** One row per range, the events that share it together: by last day, one with no last day at the end. */
export function rangeRows(entries: readonly EntryOut[]): RangeRow[] {
  const rows = new Map<string, RangeRow>();
  for (const e of entries) {
    const key = `${e.start ?? ""}/${e.end ?? ""}`;
    const row = rows.get(key);
    if (row) row.entries.push(e);
    else rows.set(key, { key, start: e.start, end: e.end, entries: [e] });
  }
  const last = (r: RangeRow) => r.end ?? "9999";
  return [...rows.values()].sort((a, b) => last(a).localeCompare(last(b)) || (a.start ?? "").localeCompare(b.start ?? ""));
}

export type Front = {
  lead: Lead | null;
  nextUp: Day[];
  calendar: Day[];
  months: Month[];
  further: EntryOut[];
  nearRanges: RangeRow[];
  otherRanges: RangeRow[];
  pencil: Record<"passed" | "range_passed" | "unplaced" | "no_timing", EntryOut[]>;
  /** card deadlines after the calendar's last day, which this view only counts */
  later: { windows: number; exits: number };
};

/** The whole Coming Up view. Every event is in exactly one of calendar, months, further, nearRanges, otherRanges and
 *  pencil; the lead and Next up repeat some of the calendar. */
export function frontOf(v: View): Front {
  const lead = leadOf(v);
  const monday = mondayOf(v.today);
  const calendarEnd = addDays(monday, CALENDAR_DAYS - 1);
  const after = inPlace(v, "dated").filter((e) => e.on! > calendarEnd);
  const months = [...new Set(after.map((e) => monthOf(e.on!)))].slice(0, MONTHS_SHOWN);
  const ranges = rangeRows(inPlace(v, "range"));
  const near = (r: RangeRow) => r.end !== null && daysBetween(v.today, r.end) <= NEAR_RANGE_DAYS;
  return {
    lead,
    nextUp: datedDays(v)
      .filter((on) => on !== lead?.on)
      .slice(0, NEXT_UP)
      .map((on) => dayOf(v, on)),
    calendar: Array.from({ length: CALENDAR_DAYS }, (_, i) => dayOf(v, addDays(monday, i))),
    months: months.map((month) => ({ month, entries: after.filter((e) => monthOf(e.on!) === month) })),
    further: after.filter((e) => !months.includes(monthOf(e.on!))),
    nearRanges: ranges.filter(near),
    otherRanges: ranges.filter((r) => !near(r)),
    pencil: {
      passed: inPlace(v, "passed").reverse(),
      range_passed: inPlace(v, "range_passed").reverse(),
      unplaced: inPlace(v, "unplaced"),
      no_timing: inPlace(v, "no_timing"),
    },
    later: {
      windows: v.cards.filter((c) => (c.entry_window_end ?? "") > calendarEnd).length,
      exits: v.cards.filter((c) => (c.exit_by ?? "") > calendarEnd).length,
    },
  };
}

// --- the Runway view --------------------------------------------------------------------------------------

/** The longest range a lane draws: a calendar quarter. */
export const LANE_RANGE_DAYS = 92;

export type Lane = {
  card: CardOut;
  /** the card's events by day, inside the span */
  days: { on: string; entries: EntryOut[] }[];
  /** its ranges inside the span, one per distinct range */
  ranges: RangeRow[];
  /** ranges left off for their length or an open end, and events that start after the span */
  tooLong: EntryOut[];
  after: EntryOut[];
};

/** Whether a deadline is still ahead. */
export const isOpen = (on: string | null, today: string): on is string => on !== null && on >= today;

/** One lane per card that has something to draw, and the cards that have nothing. A card whose only mark is an open
 *  entry window or an exit-by still gets a lane. */
export function runwayOf(v: View, end: string): { lanes: Lane[]; rest: Lane[] } {
  const byCard = new Map<string, EntryOut[]>();
  for (const e of v.entries) {
    if (e.place !== "dated" && e.place !== "range") continue;
    for (const id of cardsOn([e])) {
      const list = byCard.get(id);
      if (list) list.push(e);
      else byCard.set(id, [e]);
    }
  }
  const all = v.cards.map((card): Lane => {
    const lane: Lane = { card, days: [], ranges: [], tooLong: [], after: [] };
    const drawn: EntryOut[] = [];
    for (const e of byCard.get(card.thesis_id) ?? []) {
      if ((e.on ?? e.start ?? v.today) > end) lane.after.push(e);
      else if (e.on !== null) {
        const day = lane.days.find((d) => d.on === e.on);
        if (day) day.entries.push(e);
        else lane.days.push({ on: e.on, entries: [e] });
      } else if (e.end === null || daysBetween(e.start ?? v.today, e.end) >= LANE_RANGE_DAYS) lane.tooLong.push(e);
      else drawn.push(e);
    }
    lane.ranges = rangeRows(drawn);
    return lane;
  });
  const events = (l: Lane) => l.days.length + l.ranges.length > 0;
  const clocks = (l: Lane) => isOpen(l.card.entry_window_end, v.today) || isOpen(l.card.exit_by, v.today);
  // by the next dated event, then the next range to end, then the cards with only a deadline
  const order = (l: Lane) => (l.days[0] ? `0${l.days[0].on}` : l.ranges[0] ? `1${l.ranges[0].end}` : "2");
  return {
    lanes: all
      .filter((l) => events(l) || clocks(l))
      .sort((a, b) => order(a).localeCompare(order(b)) || a.card.name.localeCompare(b.card.name)),
    rest: all.filter((l) => !events(l) && !clocks(l)),
  };
}

/** Marks closer than `gap` joined into one, at the first one's place, so none hides another. `at` is ascending. */
export function joinClose<T>(items: readonly T[], at: (item: T) => number, gap: number): T[][] {
  const out: T[][] = [];
  for (const item of items) {
    const group = out[out.length - 1];
    if (group && at(item) - at(group[0]) < gap) group.push(item);
    else out.push([item]);
  }
  return out;
}

/** Bars put in as few rows as it takes for none to overlap; `gap` is the space kept between two. */
export function stack<T extends { left: number; width: number }>(bars: readonly T[], gap: number): T[][] {
  const rows: T[][] = [];
  for (const bar of [...bars].sort((a, b) => a.left - b.left)) {
    const row = rows.find((r) => {
      const last = r[r.length - 1];
      return last.left + last.width + gap <= bar.left;
    });
    if (row) row.push(bar);
    else rows.push([bar]);
  }
  return rows;
}

// --- the Month Wall ---------------------------------------------------------------------------------------

const WALL_MONTHS = 4;

export type WallMonth = { month: string; days: Day[]; ranges: EntryOut[]; dated: number };
export type Wall = {
  first: WallMonth[];
  /** the later months that hold anything, and the empty ones between them that are left out */
  later: WallMonth[];
  skipped: string[];
  /** ranges that touch more than one month, which the wall cannot place under one */
  wider: number;
};

/** The one month a range fits in, or null. A range with no first day runs from today. */
export function monthOfRange(e: EntryOut, today: string): string | null {
  const start = e.start ?? today;
  return e.end !== null && monthOf(start) === monthOf(e.end) ? monthOf(e.end) : null;
}

export function wallOf(v: View): Wall {
  const thisMonth = monthOf(v.today);
  const ranges = inPlace(v, "range");
  const held = new Set<string>([
    ...datedDays(v).map(monthOf),
    ...ranges.flatMap((e) => monthOfRange(e, v.today) ?? []),
    ...v.cards.flatMap((c) => [c.entry_window_end, c.exit_by].filter((d) => isOpen(d, v.today)).map(monthOf)),
  ]);
  const build = (month: string): WallMonth => {
    const days = Array.from({ length: daysBetween(firstDay(month), lastDay(month)) + 1 }, (_, i) =>
      dayOf(v, addDays(firstDay(month), i)),
    );
    return {
      month,
      days,
      ranges: ranges.filter((e) => monthOfRange(e, v.today) === month),
      dated: days.reduce((n, d) => n + d.entries.length, 0),
    };
  };
  const first = Array.from({ length: WALL_MONTHS }, (_, i) => addMonths(thisMonth, i));
  const lastFirst = first[first.length - 1];
  const later = [...held].filter((m) => m > lastFirst).sort();
  const skipped: string[] = [];
  const end = later[later.length - 1];
  if (end) for (let m = addMonths(lastFirst, 1); m < end; m = addMonths(m, 1)) if (!held.has(m)) skipped.push(m);
  return {
    first: first.map(build),
    later: later.map(build),
    skipped,
    wider: ranges.filter((e) => monthOfRange(e, v.today) === null).length,
  };
}
