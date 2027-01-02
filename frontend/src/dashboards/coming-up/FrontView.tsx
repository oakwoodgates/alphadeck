import { useState } from "react";

import { addDays, addMonths, daysBetween, firstDay, monthOf, say, weekdayOf } from "./days";
import { BigRow, CardNames, Deadlines, EventLine, Folded, Head, KindMark, cardWords, openEvent, type Open } from "./parts";
import type { CardOut } from "./useComingUp";
import { LEAD_DAYS, NEAR_RANGE_DAYS, frontOf, inPlace, isEmptyDay, tallyOf, type Day, type EntryOut, type Lead, type RangeRow, type View } from "./view";
import { KIND_GROUPS, WHY_UNPLACED, cardCount, longDay, monthName, nothing, plural, rangeName, shortDay } from "./words";

// The Coming Up view: a lead, what is next, three weeks as a calendar, the months after, the ranges on a
// track, and the events only the user can place. Every event is on it once besides the lead and Next up; a list that
// is cut always offers the rest.

type Cards = ReadonlyMap<string, CardOut>;
type Props = { view: View; cards: Cards; onOpen: Open; onView: (v: "runway" | "wall") => void };

const MONTH_ROWS = 8;
const DAY_ROWS = 3;
// the track is as long as the ranges it holds: the near ones, or a year once the rest are shown
const TRACK_DAYS = 365;

function LeadStory({ lead, view, cards }: { lead: Lead; view: View; cards: Cards }) {
  const n = daysBetween(view.today, lead.on);
  const tally = tallyOf(lead.entries);
  return (
    <div className="cu-hero">
      <div className="cu-count">
        {n}
        <small>
          {n === 0 ? "days away: today," : n === 1 ? "day to" : "days to"}
          <br />
          {longDay(lead.on, view.today)}
        </small>
      </div>
      <div className="cu-herotext">
        <h2 className="cu-disp">{lead.entries[0].label}</h2>
        <p className="cu-deck">
          {tally.all > 1 ? `${tally.all} of your cards share this date` : "On one card"}
          {tally.hidden > 0 && `, ${tally.hidden} hidden by your filters`}.
        </p>
        {lead.entries.map((e) => (
          <div className="cu-word" key={e.key}>
            {lead.entries.length > 1 && <p>{e.label}</p>}
            <CardNames entry={e} cards={cards} />
          </div>
        ))}
      </div>
    </div>
  );
}

function DayCell({ day, today, onOpen }: { day: Day; today: string; onOpen: Open }) {
  // one over the limit would hide a single event behind a button as tall as the event
  const shown = day.entries.length > DAY_ROWS ? day.entries.slice(0, DAY_ROWS - 1) : day.entries;
  const more = day.entries.length - shown.length;
  const marks = [
    "cu-day",
    day.on === today ? "is-today" : day.on < today ? "is-past" : "",
    isEmptyDay(day) ? "is-empty" : "",
    weekdayOf(day.on) > 4 ? "is-weekend" : "",
  ];
  return (
    <div className={marks.filter(Boolean).join(" ")} data-day={day.on}>
      <div className="cu-dn">
        <b>{Number(day.on.slice(8))}</b>
        <span>
          {(day.on.endsWith("-01") || day.on === today) && `${say(day.on, { month: "short" })} `}
          {say(day.on, { weekday: "short" })}
        </span>
      </div>
      <div>
        {shown.map((e) => (
          <EventLine key={e.key} entry={e} onOpen={onOpen} />
        ))}
        {more > 0 && (
          <button type="button" className="cu-more is-tight" onClick={() => onOpen({ kind: "day", on: day.on })}>
            {more} more this day
          </button>
        )}
        <Deadlines day={day} onOpen={onOpen} />
      </div>
    </div>
  );
}

/** A range on the track of `days` days. One that starts past the track is said in words, because a mark at its edge would
 *  give it a false place; one that runs past the edge ends in an arrow. */
function RangeTrack({ row, today, days }: { row: RangeRow; today: string; days: number }) {
  const last = addDays(today, days);
  const start = row.start === null || row.start < today ? today : row.start;
  if (start > last) return <span className="cu-track cu-dim cu-small">starts {shortDay(start, today)}, past this track</span>;
  const end = row.end === null || row.end > last ? last : row.end;
  const pct = (d: string) => (daysBetween(today, d) / days) * 100;
  const left = Math.min(pct(start), 96);
  return (
    <span className="cu-track">
      <span className="cu-bar" style={{ left: `${left}%`, width: `${Math.max(pct(end) - left, 2)}%` }} />
      {(row.end === null || row.end > last) && <span className="cu-runson">→</span>}
    </span>
  );
}

function Ranges({ near, other, view, onOpen }: { near: RangeRow[]; other: RangeRow[]; view: View; onOpen: Open }) {
  const { today } = view;
  const [all, setAll] = useState(false);
  const [openKey, setOpenKey] = useState<string | null>(null);
  const rows = all ? [...near, ...other] : near;
  const more = other.reduce((n, r) => n + r.entries.length, 0);
  const days = all ? TRACK_DAYS : NEAR_RANGE_DAYS;
  const months = Array.from({ length: all ? 12 : 3 }, (_, i) => firstDay(addMonths(monthOf(today), i + 1)));
  const at = (d: string) => (daysBetween(today, d) / days) * 100;
  return (
    <>
      {rows.length > 0 && (
        <div className="cu-span" aria-hidden="true">
          <span />
          <span className="cu-axis">
            <i style={{ left: 0 }}>Today</i>
            {months
              .filter((d) => at(d) < 97)
              .map((d) => (
                <i key={d} style={{ left: `${at(d)}%` }}>
                  {at(d) > 6 && say(d, { month: "short" })}
                </i>
              ))}
          </span>
        </div>
      )}
      {near.length === 0 && !all && <p className="cu-dim">{nothing(`No range ends in the next ${NEAR_RANGE_DAYS} days`, view.filtered)}.</p>}
      {rows.map((r) => (
        <div key={r.key}>
          <button type="button" className="cu-wrow" aria-expanded={openKey === r.key} onClick={() => setOpenKey((k) => (k === r.key ? null : r.key))}>
            <span className="cu-w">
              {rangeName(r.start, r.end, today)} <span className="cu-dim">{plural(r.entries.length, "event")}</span>
              <span className="cu-groups">
                {KIND_GROUPS.filter((k) => r.entries.some((e) => e.kind_group === k)).map((k) => (
                  <KindMark key={k} group={k} small />
                ))}
              </span>
            </span>
            <RangeTrack row={r} today={today} days={days} />
          </button>
          {openKey === r.key && (
            <div className="cu-wopen">
              {r.entries.map((e) => (
                <EventLine key={e.key} entry={e} onOpen={onOpen} />
              ))}
            </div>
          )}
        </div>
      ))}
      {more > 0 && (
        <button type="button" className="cu-more" aria-expanded={all} onClick={() => setAll((v) => !v)}>
          {all ? `Show only ranges that end in the next ${NEAR_RANGE_DAYS} days` : `${more} more with a later or open end`}
        </button>
      )}
    </>
  );
}

const PENCIL = [
  ["passed", "with a date that passed"],
  ["range_passed", "with a range that passed"],
  ["unplaced", "that cannot be placed"],
  ["no_timing", "with no timing"],
] as const;
type PencilKey = (typeof PENCIL)[number][0];

function PencilList({ which, entries, today, onOpen }: { which: PencilKey; entries: EntryOut[]; today: string; onOpen: Open }) {
  const lead = (e: EntryOut) => (e.on ? shortDay(e.on, today) : e.on_cards[0]?.when_label?.trim());
  const line = (e: EntryOut) => <EventLine key={e.key} entry={e} lead={lead(e)} onOpen={onOpen} />;
  if (which !== "unplaced") return <div className="cu-desklist">{entries.map(line)}</div>;
  return (
    <>
      {(["one_day", "not_read", "no_year"] as const).map((why) => {
        const here = entries.filter((e) => e.unplaced_reason === why);
        if (here.length === 0) return null;
        return (
          <section key={why} className="cu-why">
            <h3>
              {WHY_UNPLACED[why]} <span className="cu-dim">{plural(here.length, "event")}</span>
            </h3>
            <div className="cu-desklist">{here.map(line)}</div>
          </section>
        );
      })}
    </>
  );
}

function Pencil({ lists, view, onOpen }: { lists: Record<PencilKey, EntryOut[]>; view: View; onOpen: Open }) {
  const [openKey, setOpenKey] = useState<PencilKey | null>(null);
  return (
    <section className="cu-band is-last">
      <Head title="Needs your pencil" note={`You change these on their cards. ${view.filtered ? "Your filters may hide some." : "Nothing here is hidden or removed."}`} />
      <div className="cu-desk">
        {PENCIL.map(([key, words]) => {
          const list = lists[key];
          const entered = list.reduce((n, e) => n + e.on_cards.length + (e.hidden_on?.length ?? 0), 0);
          return (
            <button type="button" key={key} disabled={list.length === 0} aria-expanded={openKey === key} onClick={() => setOpenKey((k) => (k === key ? null : key))}>
              <b>{list.length}</b>
              <span>
                {list.length === 1 ? "event" : "events"} {words}
                {entered !== list.length && <span className="cu-dim">, entered {entered} times across your cards</span>}
              </span>
            </button>
          );
        })}
      </div>
      {openKey && <PencilList which={openKey} entries={lists[openKey]} today={view.today} onOpen={onOpen} />}
    </section>
  );
}

export function FrontView({ view, cards, onOpen, onView }: Props) {
  const { today } = view;
  const f = frontOf(view);
  const soon = inPlace(view, "dated").filter((e) => daysBetween(today, e.on!) < 14);
  const ranged = inPlace(view, "range").length;
  // the weeks start on this week's Monday, so they can hold days already past
  const threeWeeks = `Three weeks, ${rangeName(f.calendar[0].on, f.calendar[f.calendar.length - 1].on, today)}`;
  const later = [
    f.later.windows > 0 ? (f.later.windows === 1 ? "1 entry window ends" : `${f.later.windows} entry windows end`) : null,
    f.later.exits > 0 ? plural(f.later.exits, "exit-by") : null,
  ].filter(Boolean);
  return (
    <>
      <p className="cu-say">
        <b>{nothing(`${plural(soon.length, "event")} in the next two weeks`, view.filtered)}</b>
        {soon.length > 0 && `, on ${cardCount(tallyOf(soon))}`}. {ranged > 0 && `Another ${ranged} ${ranged === 1 ? "has" : "have"} a range but no day yet.`}
      </p>
      <section className="cu-band cu-top">
        <div data-testid="cu-lead">
          {view.filtered && (
            <p className="cu-filtered" role="note">
              Filtered. This lead is picked only from the events and cards your filters leave.
            </p>
          )}
          {f.lead ? <LeadStory lead={f.lead} view={view} cards={cards} /> : <h2 className="cu-disp cu-nolead">{nothing(`Nothing dated in the next ${LEAD_DAYS} days`, view.filtered)}</h2>}
          <p className="cu-rule">The lead is the date in the next {LEAD_DAYS} days that the most cards share, the soonest on a tie.</p>
        </div>
        <aside>
          <Head title="Next up" />
          {f.nextUp.length === 0 && <p className="cu-dim">{nothing(f.lead ? "Nothing else dated" : "Nothing dated", view.filtered)}.</p>}
          {f.nextUp.map((d) => (
            <BigRow
              key={d.on}
              big={daysBetween(today, d.on)}
              small={shortDay(d.on, today)}
              entry={d.entries[0]}
              sub={cardWords(d.entries, cards) + (d.entries.length > 1 ? `. ${d.entries.length} events this day` : "")}
              onClick={() => onOpen({ kind: "day", on: d.on })}
            />
          ))}
        </aside>
      </section>

      <section className="cu-band" aria-label={threeWeeks}>
        <Head title={threeWeeks} />
        {f.calendar.every(isEmptyDay) && <p className="cu-dim">{nothing("Nothing on these days", view.filtered)}.</p>}
        <div className="cu-cal">
          {f.calendar.map((d) => (
            <DayCell key={d.on} day={d} today={today} onOpen={onOpen} />
          ))}
        </div>
        {later.length > 0 && (
          <p className="cu-rule">
            After these weeks: {later.join(", ")}. They are on{" "}
            <button type="button" className="cu-link" onClick={() => onView("runway")}>
              Runway
            </button>{" "}
            and{" "}
            <button type="button" className="cu-link" onClick={() => onView("wall")}>
              Month Wall
            </button>
            .
          </p>
        )}
      </section>

      {f.months.length > 0 && (
        <section className="cu-band cu-months" aria-label="The months after">
          {f.months.map((m) => (
            <div key={m.month}>
              <h3>{monthName(m.month, today)}</h3>
              <Folded items={m.entries} max={MONTH_ROWS} noun="event">
                {(shown) =>
                  shown.map((e) => (
                    <div key={e.key} data-event={e.key}>
                      <BigRow big={Number(e.on!.slice(8))} small={say(e.on!, { weekday: "short" })} entry={e} sub={cardWords([e], cards)} onClick={() => onOpen(openEvent(e))} />
                    </div>
                  ))
                }
              </Folded>
            </div>
          ))}
        </section>
      )}

      <section className="cu-band" aria-label="A range, not a day">
        <Head title="A range, not a day" note={ranged > 0 ? `${plural(ranged, "event")} timed in words. Open a row to read them.` : undefined} />
        {ranged === 0 ? <p className="cu-dim">{nothing("No event has a range ahead", view.filtered)}.</p> : <Ranges near={f.nearRanges} other={f.otherRanges} view={view} onOpen={onOpen} />}
      </section>

      {f.further.length > 0 && (
        <section className="cu-band" aria-label="Further out">
          <Head title="Further out" />
          <div className="cu-fine">
            {f.further.map((e) => (
              <EventLine key={e.key} entry={e} lead={shortDay(e.on!, today)} onOpen={onOpen} />
            ))}
          </div>
        </section>
      )}

      <Pencil lists={f.pencil} view={view} onOpen={onOpen} />
    </>
  );
}
