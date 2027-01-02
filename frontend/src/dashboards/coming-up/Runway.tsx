import { useLayoutEffect, useRef, useState, type FocusEvent, type MouseEvent } from "react";

import { addDays, addMonths, addMonthsTo, daysBetween, firstDay, monthOf, say } from "./days";
import { KindMark, Lamp, type Open } from "./parts";
import { LANE_RANGE_DAYS, isOpen, joinClose, runwayOf, stack, type EntryOut, type Lane, type View } from "./view";
import { cardLine, nothing, plural, rangeName, shortDay, stateWord } from "./words";

// The Runway view: one lane per card, its events over how long its signal stays valid. An event too long or too late
// for the lane is counted on the card's own row, in a list that opens.

type Span = "6w" | "4m" | "1y";
const SPANS: readonly { key: Span; label: string; end: (today: string) => string }[] = [
  { key: "6w", label: "6 weeks", end: (t) => addDays(t, 42) },
  { key: "4m", label: "4 months", end: (t) => addMonthsTo(t, 4) },
  { key: "1y", label: "1 year", end: (t) => addMonthsTo(t, 12) },
];

// pixels: a pin's width with a little air, the least a range is drawn at, and the room a month's name needs
const PIN = 25;
const MIN_BAR = 18;
const TICK = 46;
// the track's width until it is measured (and where nothing can be, as in a test)
const DEFAULT_WIDTH = 900;

type Tip = { x: number; y: number; words: string };

/** The track's own width, so marks that would touch on this screen are joined. */
function useTrackWidth() {
  const ref = useRef<HTMLSpanElement>(null);
  const [width, setWidth] = useState(DEFAULT_WIDTH);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const read = () => setWidth(el.clientWidth || DEFAULT_WIDTH);
    read();
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(read);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return { ref, width };
}

const keys = (entries: readonly EntryOut[]) => entries.map((e) => e.key);

function LaneRow({ lane, today, pct, width, onOpen, tip }: { lane: Lane; today: string; pct: (d: string) => number; width: number; onOpen: Open; tip: (words: string) => object }) {
  const { card } = lane;
  const px = 100 / width;
  const pins = joinClose(lane.days, (d) => pct(d.on), PIN * px);
  const bars = lane.ranges.map((r) => {
    const from = Math.max(pct(r.start ?? today), 0);
    const to = Math.min(pct(r.end!), 100);
    const w = Math.max(to - from, MIN_BAR * px);
    return { row: r, left: Math.min(from, 100 - w), width: w };
  });
  const left = [...lane.tooLong, ...lane.after];
  const armed = card.state === "armed";
  return (
    <div className="cu-lane" data-lane={card.thesis_id}>
      <div className="cu-lanelabel">
        <button type="button" className="cu-lanecard" title={card.name} aria-label={`${card.name}: ${cardLine(card, today)}`} onClick={() => onOpen({ kind: "card", id: card.thesis_id })}>
          <Lamp state={card.state} />
          <span>{card.short_name}</span>
        </button>
        <span className="cu-lanestate">{stateWord(card.state)}</span>
        {left.length > 0 && (
          <button
            type="button"
            className="cu-left"
            aria-label={`${plural(left.length, "event")} not drawn for ${card.name}`}
            onClick={() =>
              onOpen({
                kind: "events",
                title: `Not drawn: ${card.short_name}`,
                keys: keys(left),
                note: [
                  lane.tooLong.length > 0 ? `${plural(lane.tooLong.length, "range")} too long or open-ended for a lane.` : "",
                  lane.after.length > 0 ? `${plural(lane.after.length, "event")} after this span.` : "",
                ]
                  .filter(Boolean)
                  .join(" "),
              })
            }
          >
            +{left.length} not drawn
          </button>
        )}
      </div>
      <div className="cu-lanebody">
        <div className="cu-pins">
          {isOpen(card.exit_by, today) && <span className="cu-sig" style={{ width: `${Math.min(pct(card.exit_by), 100)}%` }} />}
          {isOpen(card.entry_window_end, today) && (
            <span className={armed ? "cu-window is-armed" : "cu-window"} style={{ width: `${Math.max(Math.min(pct(card.entry_window_end), 100), 0.6)}%` }} />
          )}
          {pins.map((group) => {
            const entries = group.flatMap((d) => d.entries);
            const first = group[0].on;
            const last = group[group.length - 1].on;
            const when = first === last ? shortDay(first, today) : `${shortDay(first, today)} to ${shortDay(last, today)}`;
            const words = `${when}: ${entries.length > 1 ? `${entries.length} events, ` : ""}${entries.map((e) => e.label).join("; ")}`;
            return (
              <button
                type="button"
                key={first}
                className="cu-pin"
                style={{ left: `${pct(first)}%` }}
                aria-label={words}
                {...tip(words)}
                onClick={() => onOpen({ kind: "events", title: `${card.short_name}, ${when}`, keys: keys(entries) })}
              >
                <KindMark group={entries[0].kind_group} />
                {entries.length > 1 && <span className="cu-pincount">{entries.length}</span>}
              </button>
            );
          })}
        </div>
        {stack(bars, 2 * px).map((row, i) => (
          <div className="cu-bars" key={i}>
            {row.map(({ row: r, left: at, width: w }) => {
              const when = rangeName(r.start, r.end, today);
              const words = `${when}: ${r.entries.map((e) => e.label).join("; ")}`;
              return (
                <button
                  type="button"
                  key={r.key}
                  className={`cu-fuzzy is-${r.entries[0].kind_group}`}
                  style={{ left: `${at}%`, width: `${w}%` }}
                  aria-label={words}
                  {...tip(words)}
                  onClick={() => onOpen({ kind: "events", title: `${card.short_name}, ${when}`, keys: keys(r.entries) })}
                >
                  {r.entries.length > 1 && r.entries.length}
                </button>
              );
            })}
          </div>
        ))}
      </div>
    </div>
  );
}

export function Runway({ view, onOpen }: { view: View; onOpen: Open }) {
  const { today } = view;
  const [span, setSpan] = useState<Span>("4m");
  const [tipAt, setTip] = useState<Tip | null>(null);
  const { ref, width } = useTrackWidth();
  const end = SPANS.find((s) => s.key === span)!.end(today);
  const { lanes, rest } = runwayOf(view, end);
  const total = daysBetween(today, end);
  const pct = (d: string) => (daysBetween(today, d) / total) * 100;
  const px = 100 / width;

  const ticks: { on: string; named: boolean }[] = [];
  let named = TICK * px; // "Today" stands at the start
  for (let m = addMonths(monthOf(today), 1); firstDay(m) < end; m = addMonths(m, 1)) {
    const at = pct(firstDay(m));
    const fits = at >= named && at <= 100 - (TICK - 12) * px;
    if (fits) named = at + TICK * px;
    ticks.push({ on: firstDay(m), named: fits });
  }

  const show = (words: string) => (e: MouseEvent | FocusEvent) => {
    const r = e.currentTarget.getBoundingClientRect();
    setTip({ x: Math.max(8, Math.min(r.left, window.innerWidth - 298)), y: r.bottom + 8, words });
  };
  const hide = () => setTip(null);
  const tip = (words: string) => ({ onMouseEnter: show(words), onMouseLeave: hide, onFocus: show(words), onBlur: hide });

  const offLanes = [...lanes, ...rest];
  const tooLong = new Set(offLanes.flatMap((l) => keys(l.tooLong))).size;
  const after = new Set(offLanes.flatMap((l) => keys(l.after))).size;
  const grayWindow = lanes.some((l) => l.card.state !== "armed" && isOpen(l.card.entry_window_end, today));

  return (
    <>
      <div className="cu-runhead">
        <p className="cu-mid">Signals and events: what lands on each card, and how long the card's signal stays valid.</p>
        <div className="cu-seg" role="group" aria-label="Span">
          {SPANS.map((s) => (
            <button type="button" key={s.key} aria-pressed={span === s.key} onClick={() => setSpan(s.key)}>
              {s.label}
            </button>
          ))}
        </div>
      </div>
      <div className="cu-legend">
        <span>
          <i className="cu-key is-armed" />
          Entry window open, Armed
        </span>
        {grayWindow && (
          <span>
            <i className="cu-key is-window" />
            Entry window open, not Armed
          </span>
        )}
        <span>
          <i className="cu-key is-sig" />
          Signal valid until exit-by
        </span>
        <span>
          <i className="cu-key is-day" />
          A dated event
        </span>
        <span>
          <i className="cu-key is-range" />A range, not a day
        </span>
      </div>
      <div className="cu-run">
        <div className="cu-lane is-axis" aria-hidden="true">
          <span />
          <span className="cu-lanebody">
            <span className="cu-axis" ref={ref}>
              <i style={{ left: 0 }}>Today</i>
              {ticks.map((t) => (
                <i key={t.on} style={{ left: `${pct(t.on)}%` }}>
                  {t.named && say(t.on, { month: "short" })}
                </i>
              ))}
            </span>
          </span>
        </div>
        {lanes.map((l) => (
          <LaneRow key={l.card.thesis_id} lane={l} today={today} pct={pct} width={width} onOpen={onOpen} tip={tip} />
        ))}
        {lanes.length === 0 && <p className="cu-dim">{nothing("No card has anything to draw in this span", view.filtered)}.</p>}
      </div>
      <p className="cu-rule">
        Cards are in the order of their next dated event, then their next range, then cards with only a deadline.
        {tooLong > 0 && ` Not drawn: ${plural(tooLong, "event")} with a range over ${LANE_RANGE_DAYS} days or an open end.`}
        {after > 0 && ` ${plural(after, "event")} after ${shortDay(end, today)}.`}
        {tooLong + after > 0 && " Each card opens its own, and all are on Coming Up."}
      </p>
      {rest.length > 0 && (
        <div className="cu-rest">
          <b>
            {plural(rest.length, "card")} with {nothing("nothing to draw in this span", view.filtered)}:
          </b>
          {rest.map((l) => {
            const n = l.tooLong.length + l.after.length;
            return (
              <button type="button" key={l.card.thesis_id} className="cu-link" title={l.card.name} onClick={() => onOpen({ kind: "card", id: l.card.thesis_id })}>
                {l.card.short_name}
                {n > 0 && ` (${n} not drawn)`}
              </button>
            );
          })}
        </div>
      )}
      {tipAt && (
        <div className="cu-tip" aria-hidden="true" style={{ left: tipAt.x, top: tipAt.y }}>
          {tipAt.words}
        </div>
      )}
    </>
  );
}
