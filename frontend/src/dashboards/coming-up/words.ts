import { addMonths, daysBetween, firstDay, lastDay, monthOf, say } from "./days";
import type { CardOut, ComingUpOut, EntryOut, KindGroup } from "./useComingUp";
import { hiddenBy, tallyOf, type Day, type Tally, type View } from "./view";

// Every sentence and date the page prints. Facts only, never advice.

export const KIND_GROUPS: readonly KindGroup[] = ["law", "earnings", "company", "deals", "other"];
export const KIND_WORD: Record<KindGroup, string> = {
  law: "Rules and law",
  earnings: "Earnings and data",
  company: "Company news",
  deals: "Deals and filings",
  other: "Other",
};

export const WHY_UNPLACED: Record<NonNullable<EntryOut["unplaced_reason"]>, string> = {
  no_year: "No year in the words, so the page does not guess one.",
  one_day: "The words name one day. Only a date on the card puts an event on the calendar.",
  not_read: "The words hold a year, but not in a form this page reads as a range.",
};

export const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

// --- days and ranges ----------------------------------------------------------------------------------------

const otherYear = (iso: string, today: string) => iso.slice(0, 4) !== today.slice(0, 4);

/** "Jan 14", with its year when it is not today's. */
export const shortDay = (iso: string, today: string): string =>
  say(iso, { month: "short", day: "numeric", ...(otherYear(iso, today) ? { year: "numeric" } : {}) });

/** "Thursday, January 14", with its year when it is not today's. */
export const longDay = (iso: string, today: string): string =>
  say(iso, { weekday: "long", month: "long", day: "numeric", ...(otherYear(iso, today) ? { year: "numeric" } : {}) });

export const monthName = (month: string, today: string): string =>
  say(firstDay(month), { month: "long", ...(otherYear(month, today) ? { year: "numeric" } : {}) });

/** "today", "tomorrow", "12 days", "3 days ago". */
export function away(iso: string, today: string): string {
  const n = daysBetween(today, iso);
  if (n === 0) return "today";
  if (n === 1) return "tomorrow";
  return n > 0 ? `${n} days` : `${plural(-n, "day")} ago`;
}

/** A range in dates: whole months and years by name, the rest day to day. */
export function rangeName(start: string | null, end: string | null, today: string): string {
  if (end === null) return `From ${shortDay(start!, today)}`;
  if (start === null) return `By ${shortDay(end, today)}`;
  const wholeMonths = start.endsWith("-01") && end === lastDay(monthOf(end));
  if (wholeMonths && start.slice(5) === "01-01" && end.slice(5) === "12-31") {
    return start.slice(0, 4) === end.slice(0, 4) ? start.slice(0, 4) : `${start.slice(0, 4)} to ${end.slice(0, 4)}`;
  }
  // a year is written once, on the last date, unless the range crosses into another
  const crosses = start.slice(0, 4) !== end.slice(0, 4);
  const ref = crosses ? start : today;
  if (wholeMonths) {
    const last = monthName(monthOf(end), ref);
    if (monthOf(start) === monthOf(end)) return last;
    return `${say(start, { month: "long", ...(crosses ? { year: "numeric" } : {}) })} to ${last}`;
  }
  const first = say(start, { month: "short", day: "numeric", ...(crosses ? { year: "numeric" } : {}) });
  return `${first} to ${shortDay(end, ref)}`;
}

/** When an event is, in words: its day, its range, or the timing words as written. */
export function whenWords(e: EntryOut, today: string): string {
  if (e.on !== null) return `${shortDay(e.on, today)}, ${away(e.on, today)}`;
  if (e.start !== null || e.end !== null) return rangeName(e.start, e.end, today);
  return e.on_cards[0]?.when_label?.trim() || "no timing";
}

/** Months as runs: "June 2027", "August to October 2027". */
export function monthRuns(months: readonly string[], today: string): string {
  const runs: [string, string][] = [];
  for (const m of months) {
    const run = runs[runs.length - 1];
    if (run && addMonths(run[1], 1) === m) run[1] = m;
    else runs.push([m, m]);
  }
  return runs.map(([a, b]) => (a === b ? monthName(a, today) : `${monthName(a, today)} to ${monthName(b, today)}`)).join(", ");
}

// --- cards --------------------------------------------------------------------------------------------------

const STATE_WORD: Record<string, string> = {
  armed: "Armed",
  warming: "Warming",
  incubating: "Incubating",
  managing: "Managing",
};
export const stateWord = (state: string | null): string => (state === null ? "No recorded call" : (STATE_WORD[state] ?? state));

/** A card's state and its deadlines still ahead. A passed one is not listed. */
export function cardLine(c: CardOut, today: string): string {
  const said = [stateWord(c.state)];
  if (c.entry_window_end !== null && c.entry_window_end >= today) said.push(`entry window ends ${shortDay(c.entry_window_end, today)}`);
  if (c.exit_by !== null && c.exit_by >= today) said.push(`exit-by ${shortDay(c.exit_by, today)}`);
  return said.join(", ");
}

/** Where an event falls against a card's exit-by, or null when either has no place ahead. */
export function againstExit(e: EntryOut, c: CardOut, today: string): string | null {
  const exit = c.exit_by;
  if (exit === null || exit < today) return null;
  if (e.place === "dated") return e.on! < exit ? "Lands before the exit-by." : e.on === exit ? "Lands on the exit-by." : "Lands after the exit-by.";
  if (e.place !== "range") return null;
  if (e.end !== null && e.end <= exit) return "The whole range ends by the exit-by.";
  if (e.start !== null && e.start > exit) return "The whole range is after the exit-by.";
  return "The exit-by falls inside the range.";
}

/** "3 cards", "3 cards, 2 hidden by your filters". */
export const cardCount = (t: Tally): string => plural(t.all, "card") + (t.hidden > 0 ? `, ${t.hidden} hidden by your filters` : "");

/** The same catalyst on a card more than once, which the user can clean up there. Null for one. */
export const enteredWords = (times: number): string | null =>
  times > 1 ? `Entered ${times === 2 ? "twice" : `${times} times`} on this card.` : null;

// --- the filters --------------------------------------------------------------------------------------------

/** A sentence that nothing is there, with the filters named when they may be why. No full stop. */
export const nothing = (sentence: string, filtered: boolean): string => (filtered ? `${sentence} with your filters on` : sentence);

/** Everything the filters hide: whole events, whole cards, and cards of events still shown. */
export function hideWords(v: View): string {
  const h = hiddenBy(v);
  const gone = [
    ...(h.events > 0 ? [`${h.events} of ${plural(v.all.entries.length, "event")}`] : []),
    ...(h.cards > 0 ? [`${h.cards} of ${plural(v.all.cards.length, "card")}`] : []),
  ];
  if (gone.length === 0 && h.partly.length === 0) return "Your filters hide nothing.";
  const said = gone.length > 0 ? [`Your filters hide ${gone.join(" and ")}.`] : [];
  if (h.partly.length > 0) {
    said.push(`${plural(h.partly.length, "event")} shown ${h.partly.length === 1 ? "is" : "are"} also on ${plural(tallyOf(h.partly).hidden, "card")} your filters hide.`);
  }
  return said.join(" ");
}

/** "1 of 3 events on this card, 2 hidden by your filters." */
export function eventsOnCard(shown: number, all: number): string {
  if (shown === all) return `${plural(all, "event")} on this card.`;
  return `${shown} of ${plural(all, "event")} on this card, ${all - shown} hidden by your filters.`;
}

// --- a day's deadlines --------------------------------------------------------------------------------------

const windowsEnd = (n: number) => (n === 1 ? "1 entry window ends" : `${n} entry windows end`);

/** A day's card deadlines, each with whether it carries the Armed mark. */
export function deadlineLines(d: Day): { words: string; armed: boolean }[] {
  const out: { words: string; armed: boolean }[] = [];
  if (d.armedWindows.length > 0) out.push({ words: windowsEnd(d.armedWindows.length), armed: true });
  if (d.otherWindows.length > 0) out.push({ words: `${windowsEnd(d.otherWindows.length)}, not Armed`, armed: false });
  if (d.exits.length > 0) out.push({ words: plural(d.exits.length, "exit-by"), armed: false });
  return out;
}

/** A day's content in one spoken line, for a control that shows only icons. */
export const daySummary = (d: Day, today: string): string =>
  [
    longDay(d.on, today),
    ...(d.entries.length > 0 ? [plural(d.entries.length, "event")] : []),
    ...deadlineLines(d).map((l) => l.words),
  ].join(", ");

// --- the foot line ------------------------------------------------------------------------------------------

/** What the page rests on, from the unfiltered payload. Catalysts are counted once per card. */
export function workWords(d: ComingUpOut): string[] {
  const c = d.counts;
  return [
    plural(d.live_cards, "live card"),
    `${plural(c.all, "catalyst")} on them: ${c.dated} dated, ${c.range} with a range, ${c.passed} passed, ` +
      `${c.range_passed} with a range that passed, ${c.unplaced} that cannot be placed, ${c.no_timing} with no timing`,
    ...(d.cards_without_catalysts > 0 ? [`${plural(d.cards_without_catalysts, "card")} with no catalysts`] : []),
    ...(d.cards_without_calls > 0 ? [`${plural(d.cards_without_calls, "card")} with no recorded call`] : []),
  ];
}
