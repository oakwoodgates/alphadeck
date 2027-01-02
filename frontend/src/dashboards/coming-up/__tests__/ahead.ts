import type { CardOut, ComingUpOut, EntryOut, Place } from "../useComingUp";

// Invented cards and events for the Coming Up tests. `payload` derives the counts from the entries the way the API
// does, so a fixture cannot disagree with itself.

export const TODAY = "2027-01-02"; // a Saturday

export const card = (id: string, name: string, over: Partial<CardOut> = {}): CardOut => ({
  thesis_id: id,
  name,
  short_name: name.split(":")[0],
  state: null,
  entry_window_end: null,
  exit_by: null,
  catalysts: 0,
  ...over,
});

let n = 0;
/** An event on `ids`, once per id: a repeated id is the same catalyst entered again on that card. `words` and `kind`
 *  are what every row holds. */
export const event = (
  label: string,
  ids: string[],
  over: Partial<EntryOut> & { words?: string; kind?: string | null } = {},
): EntryOut => {
  const { words = null, kind = "regulatory", ...rest } = over;
  const key = `e${++n}`;
  return {
    key,
    place: "dated",
    label,
    kind_group: "law",
    on: null,
    start: null,
    end: null,
    unplaced_reason: null,
    on_cards: ids.map((thesis_id, i) => ({ thesis_id, catalyst_id: `${key}-${i}`, kind, when_label: words })),
    ...rest,
  };
};

export const dated = (label: string, on: string, ids: string[], over: Parameters<typeof event>[2] = {}) =>
  event(label, ids, { on, ...over });
export const range = (label: string, start: string | null, end: string | null, ids: string[], over: Parameters<typeof event>[2] = {}) =>
  event(label, ids, { place: "range", start, end, ...over });

export function payload(cards: CardOut[], entries: EntryOut[], over: Partial<ComingUpOut> = {}): ComingUpOut {
  const lines = (place: Place) => entries.filter((e) => e.place === place).reduce((sum, e) => sum + e.on_cards.length, 0);
  const held = (id: string) => entries.flatMap((e) => e.on_cards).filter((o) => o.thesis_id === id).length;
  const places: Place[] = ["dated", "range", "passed", "range_passed", "unplaced", "no_timing"];
  const by = Object.fromEntries(places.map((p) => [p, lines(p)])) as Record<Place, number>;
  const full = cards.map((c) => ({ ...c, catalysts: held(c.thesis_id) }));
  return {
    today: TODAY,
    live_cards: cards.length,
    cards_without_calls: cards.filter((c) => c.state === null).length,
    cards_without_catalysts: full.filter((c) => c.catalysts === 0).length,
    counts: { all: Object.values(by).reduce((a, b) => a + b, 0), ...by },
    cards: full,
    entries,
    ...over,
  };
}

export const CARDS = [
  card("t-harbor", "Harbor cranes: the rebuild", { state: "armed", entry_window_end: "2027-01-08", exit_by: "2027-02-15" }),
  card("t-kites", "Kite makers", { state: "warming", entry_window_end: "2027-01-08", exit_by: "2027-01-20" }),
  card("t-lamps", "Lantern oil", { state: "armed", entry_window_end: "2026-12-20", exit_by: "2026-12-31" }),
  card("t-moss", "Moss gardens"),
  card("t-nets", "Fishing nets", { state: "incubating" }),
];

const six = Array.from({ length: 6 }, (_, i) => dated(`Canal hearing ${i + 1}`, "2027-01-12", ["t-moss"], { kind_group: "deals", kind: "filing" }));
const march = Array.from({ length: 10 }, (_, i) => dated(`Weaving fair ${i + 1}`, `2027-03-${10 + i}`, ["t-moss"], { kind_group: "company", kind: "launch" }));
const someday = Array.from({ length: 12 }, (_, i) => range(`Loom trial ${i + 1}`, "2027-02-01", "2027-02-28", ["t-kites"], { words: "February 2027", kind_group: "company", kind: "milestone" }));

/** Every place, every fold: a busy day, a busy month, a busy range month, late and open ranges, far dates. */
export const BUSY = payload(CARDS, [
  dated("Port vote", "2027-01-14", ["t-harbor", "t-kites"]),
  dated("The port authority votes on the crane order", "2027-01-14", ["t-lamps"], { words: "mid-month" }),
  dated("Dock ruling", "2027-01-05", ["t-harbor"], { kind_group: "other", kind: "a kind nobody listed" }),
  ...six,
  dated("Kite results", "2027-02-09", ["t-kites"], { kind_group: "earnings", kind: "earnings" }),
  ...march,
  dated("Lantern fair", "2027-05-20", ["t-lamps"]),
  dated("Harbor bridge opens", "2028-04-11", ["t-harbor"]),
  range("Dredging permit", "2027-01-01", "2027-01-20", ["t-harbor"], { words: "early to mid January 2027" }),
  range("Crane order", "2027-01-01", "2027-03-31", ["t-harbor"], { words: "Q1 2027" }),
  range("Crane steel", "2027-01-01", "2027-03-31", ["t-harbor"], { words: "first quarter of 2027", kind_group: "deals", kind: "deal" }),
  range("Kite permit", null, "2027-01-19", ["t-kites"], { words: "by Jan 19, 2027" }),
  ...someday,
  range("New pier", "2027-01-01", "2027-12-31", ["t-harbor"], { words: "2027" }),
  range("Net quotas", "2027-04-01", null, ["t-nets"], { words: "no earlier than April 2027" }),
  range("Tunnel", "2028-07-01", "2028-07-31", ["t-moss"], { words: "July 2028" }),
  event("Old hearing", ["t-moss", "t-kites"], { place: "passed", on: "2026-12-30" }),
  event("Older hearing", ["t-moss"], { place: "passed", on: "2026-11-03" }),
  event("Old permit", ["t-moss"], { place: "range_passed", start: "2026-10-01", end: "2026-12-31", words: "Q4 2026" }),
  event("Tariff note", ["t-kites"], { place: "unplaced", unplaced_reason: "no_year", words: "early Oct" }),
  event("Keel laying", ["t-harbor"], { place: "unplaced", unplaced_reason: "one_day", words: "about Aug 19, 2027" }),
  event("Wind study", ["t-kites"], { place: "unplaced", unplaced_reason: "not_read", words: "winter 2027" }),
  event("Union talks", ["t-harbor"], { place: "no_timing", words: "unscheduled" }),
  event("Rope supply", ["t-nets"], { place: "no_timing" }),
]);
