import { useState } from "react";

import { say, weekdayOf } from "./days";
import { DayDetail } from "./DetailPanel";
import { DeadlineWords, EventLine, Folded, KindMark, type Open } from "./parts";
import type { CardOut } from "./useComingUp";
import { dayOf, isEmptyDay, leadOf, wallOf, type Day, type View, type WallMonth } from "./view";
import { away, daySummary, longDay, monthName, monthRuns, plural } from "./words";

// The Month Wall: one calendar per month, a day's content beside it on a wide screen and in the shared panel on a
// narrow one. Four months to begin with; a button brings every later month that holds anything.

const CELL_ROWS = 2;
const RANGE_ROWS = 10;
// the width under which the day pane is not on screen; `.cu-pane` in coming-up.css hides at the same width
const NARROW = "(max-width: 1000px)";

function WallDay({ day, today, chosen, onChoose }: { day: Day; today: string; chosen: boolean; onChoose: (on: string) => void }) {
  const marks = [
    "cu-day",
    day.on === today ? "is-today" : day.on < today ? "is-past" : "",
    weekdayOf(day.on) > 4 ? "is-weekend" : "",
    chosen ? "is-chosen" : "",
  ];
  const number = (
    <span className="cu-dn">
      <b>{Number(day.on.slice(8))}</b>
    </span>
  );
  if (isEmptyDay(day)) return <div className={[...marks, "is-empty"].filter(Boolean).join(" ")}>{number}</div>;
  return (
    <button type="button" className={marks.filter(Boolean).join(" ")} aria-label={daySummary(day, today)} aria-pressed={chosen} onClick={() => onChoose(day.on)}>
      {number}
      {day.entries.slice(0, CELL_ROWS).map((e) => (
        <span className="cu-ev" key={e.key}>
          <KindMark group={e.kind_group} small />
          <span className="cu-h">{e.label}</span>
        </span>
      ))}
      {day.entries.length > CELL_ROWS && <span className="cu-sub">{day.entries.length - CELL_ROWS} more</span>}
      <span className="cu-clocks">
        <DeadlineWords day={day} />
      </span>
    </button>
  );
}

function MonthBlock({ m, today, chosen, onChoose, onOpen }: { m: WallMonth; today: string; chosen: string; onChoose: (on: string) => void; onOpen: Open }) {
  return (
    <section className="cu-mon" aria-label={monthName(m.month, today)}>
      <h2>
        {monthName(m.month, today)} <span>{plural(m.dated, "dated event")}</span>
      </h2>
      <div className="cu-cal is-wall">
        {m.days.slice(0, 7).map((_, i) => (
          <span key={i} className="cu-wd" aria-hidden="true">
            {say(`2024-01-0${i + 1}`, { weekday: "short" })}
          </span>
        ))}
        {Array.from({ length: weekdayOf(m.days[0].on) }, (_, i) => (
          <div key={i} className="cu-day is-empty" />
        ))}
        {m.days.map((d) => (
          <WallDay key={d.on} day={d} today={today} chosen={chosen === d.on} onChoose={onChoose} />
        ))}
      </div>
      {m.ranges.length > 0 && (
        <div className="cu-any">
          <b>Sometime this month</b>
          <Folded items={m.ranges} max={RANGE_ROWS} noun="event">
            {(shown) => shown.map((e) => <EventLine key={e.key} entry={e} onOpen={onOpen} />)}
          </Folded>
        </div>
      )}
    </section>
  );
}

export function MonthWall({ view, cards, onOpen, onOpenCard, onView }: { view: View; cards: ReadonlyMap<string, CardOut>; onOpen: Open; onOpenCard: (id: string) => void; onView: (v: "front") => void }) {
  const { today } = view;
  const [picked, setPicked] = useState<string | null>(null);
  const [all, setAll] = useState(false);
  const chosen = picked ?? leadOf(view)?.on ?? today;
  const wall = wallOf(view);
  const months = all ? [...wall.first, ...wall.later] : wall.first;
  const last = wall.later[wall.later.length - 1];
  const choose = (on: string) => {
    setPicked(on);
    if (window.matchMedia?.(NARROW).matches) onOpen({ kind: "day", on });
  };
  return (
    <div className="cu-wall">
      <div>
        {wall.wider > 0 && (
          <p className="cu-rule is-first">
            {plural(wall.wider, "event")} with a range over more than one month or an open end {wall.wider === 1 ? "is" : "are"} not on this wall.{" "}
            <button type="button" className="cu-link" onClick={() => onView("front")}>
              See them on Coming Up
            </button>
          </p>
        )}
        {months.map((m) => (
          <MonthBlock key={m.month} m={m} today={today} chosen={chosen} onChoose={choose} onOpen={onOpen} />
        ))}
        {all && wall.skipped.length > 0 && <p className="cu-rule">Left out, with nothing on them: {monthRuns(wall.skipped, today)}.</p>}
        {last && (
          <button type="button" className="cu-more" aria-expanded={all} onClick={() => setAll((v) => !v)}>
            {all ? "Show fewer months" : `${plural(wall.later.length, "later month")} with entries, to ${say(`${last.month}-01`, { month: "long", year: "numeric" })}`}
          </button>
        )}
      </div>
      <aside className="cu-pane" aria-label="The chosen day">
        <p className="cu-mid">{away(chosen, today)}</p>
        <h2 className="cu-disp">{longDay(chosen, today)}</h2>
        <DayDetail day={dayOf(view, chosen)} view={view} cards={cards} onOpenCard={onOpenCard} />
      </aside>
    </div>
  );
}
