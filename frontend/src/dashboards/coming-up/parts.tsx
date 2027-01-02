import { useState, type ReactNode } from "react";

import type { CardOut, KindGroup } from "./useComingUp";
import { cardsOn, tallyOf, type Day, type EntryOut } from "./view";
import { KIND_WORD, cardCount, deadlineLines, plural } from "./words";

// The marks all three views share. Every event control opens the one detail panel through `onOpen`.

/** What the detail panel is asked to show: a list of events, one day, or one card. */
export type Target =
  | { kind: "events"; title: string; keys: string[]; note?: string }
  | { kind: "day"; on: string }
  | { kind: "card"; id: string };
export type Open = (target: Target) => void;

export const openEvent = (e: EntryOut): Target => ({ kind: "events", title: "", keys: [e.key] });

const GLYPH: Record<KindGroup | "clock" | "exit", ReactNode> = {
  law: <path d="M8 2v12M4 14h8M3 5h10M3 5l-1.5 4h3zM13 5l-1.5 4h3z" />,
  earnings: <path d="M3 14V9M8 14V3M13 14V6" />,
  company: <path d="M8 1.5l1.8 4.3 4.7.4-3.6 3 1.1 4.6L8 11.3l-4 2.5 1.1-4.6-3.6-3 4.7-.4z" />,
  deals: <path d="M3.5 1.5h6l3 3v10h-9zM5.5 8h5M5.5 11h5" />,
  other: <circle cx="8" cy="8" r="3" />,
  clock: (
    <>
      <circle cx="8" cy="8" r="6" />
      <path d="M8 4.5V8l2.5 1.5" />
    </>
  ),
  exit: <path d="M3.5 14.5V2M3.5 2.5h9v6h-9" />,
};

export function Glyph({ name }: { name: keyof typeof GLYPH }) {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {GLYPH[name]}
    </svg>
  );
}

/** A kind group's colored tile. The icon carries the group too, and its word is read out. */
export function KindMark({ group, small = false }: { group: KindGroup; small?: boolean }) {
  return (
    <span className={`cu-kind is-${group}${small ? " is-small" : ""}`} role="img" aria-label={KIND_WORD[group]} title={KIND_WORD[group]}>
      <Glyph name={group} />
    </span>
  );
}

/** A card's state as a color only, hidden from a screen reader: print the state's word next to it. */
export function Lamp({ state }: { state: string | null }) {
  return <span className={`cu-lamp is-${state ?? "none"}`} aria-hidden="true" />;
}

export function Head({ title, note }: { title: string; note?: ReactNode }) {
  return (
    <div className="cu-sect">
      <h2>{title}</h2>
      {note !== undefined && <span className="cu-dim">{note}</span>}
    </div>
  );
}

/** A list cut to its first `max`, with the button that shows the rest in place. */
export function Folded<T>({ items, max, noun, children }: { items: readonly T[]; max: number; noun: string; children: (shown: readonly T[]) => ReactNode }) {
  const [all, setAll] = useState(false);
  return (
    <>
      {children(all ? items : items.slice(0, max))}
      {items.length > max && (
        <button type="button" className="cu-more" aria-expanded={all} onClick={() => setAll((v) => !v)}>
          {all ? "Show fewer" : `${plural(items.length - max, `more ${noun}`, `more ${noun}s`)}`}
        </button>
      )}
    </>
  );
}

/** One event as a line: its kind, its wording and, when it is on several, how many cards and how many of them the
 *  filters hide. */
export function EventLine({ entry, lead, onOpen }: { entry: EntryOut; lead?: string; onOpen: Open }) {
  const tally = tallyOf([entry]);
  return (
    <button type="button" className="cu-ev" data-event={entry.key} onClick={() => onOpen(openEvent(entry))}>
      <KindMark group={entry.kind_group} small />
      <span className="cu-h">
        {lead !== undefined && <span className="cu-dim">{lead} </span>}
        {entry.label}
        {tally.all > 1 && <span className="cu-dim"> {cardCount(tally)}</span>}
      </span>
    </button>
  );
}

/** A day's card deadlines. Orange marks only an Armed card's window. */
export function Deadlines({ day, onOpen }: { day: Day; onOpen: Open }) {
  const lines = deadlineLines(day);
  if (lines.length === 0) return null;
  return (
    <button type="button" className="cu-clocks" onClick={() => onOpen({ kind: "day", on: day.on })}>
      <DeadlineWords day={day} />
    </button>
  );
}

export function DeadlineWords({ day }: { day: Day }) {
  return (
    <>
      {deadlineLines(day).map((l) => (
        <span key={l.words} className={l.armed ? "cu-clock is-armed" : "cu-clock"}>
          <Glyph name={l.words.includes("exit-by") ? "exit" : "clock"} />
          <span>{l.words}</span>
        </span>
      ))}
    </>
  );
}

/** The cards an event is on, by short name; the full name on hover. Hidden ones are counted. */
export function CardNames({ entry, cards }: { entry: EntryOut; cards: ReadonlyMap<string, CardOut> }) {
  const { hidden } = tallyOf([entry]);
  return (
    <span className="cu-cards">
      {cardsOn([entry]).map((id) => (
        <span key={id} title={cards.get(id)?.name}>
          {cards.get(id)?.short_name}
        </span>
      ))}
      {hidden > 0 && <span>{hidden} hidden by your filters</span>}
    </span>
  );
}

/** "Harbor cranes, Kite makers and 3 more" for a line that stays short, then how many cards the filters hide. */
export function cardWords(entries: readonly EntryOut[], cards: ReadonlyMap<string, CardOut>): string {
  const names = cardsOn(entries).map((id) => cards.get(id)?.short_name ?? "");
  const { hidden } = tallyOf(entries);
  const said = names.length > 2 ? `${names.slice(0, 2).join(", ")} and ${names.length - 2} more` : names.join(", ");
  return hidden > 0 ? `${said}, ${hidden} hidden by your filters` : said;
}

/** A day or month column's row: a big number, the kind and the wording. */
export function BigRow({ big, small, entry, sub, onClick }: { big: string | number; small: string; entry: EntryOut; sub: string; onClick: () => void }) {
  return (
    <button type="button" className="cu-soon" onClick={onClick}>
      <span className="cu-n">
        {big}
        <small>{small}</small>
      </span>
      <KindMark group={entry.kind_group} />
      <span>
        <span className="cu-h">{entry.label}</span>
        <span className="cu-sub">{sub}</span>
      </span>
    </button>
  );
}
