import type { ReactNode } from "react";

import { Drawer } from "../../components/Drawer";
import { KindMark, Lamp, type Target } from "./parts";
import type { CardOut } from "./useComingUp";
import { dayOf, rowsByCard, tallyOf, type Day, type EntryOut, type View } from "./view";
import { KIND_WORD, WHY_UNPLACED, againstExit, away, cardCount, cardLine, enteredWords, eventsOnCard, longDay, nothing, whenWords } from "./words";

// The one panel every event, day and card opens: the whole wording, the kind as written, the timing words as written,
// and each card with its state, its deadlines and the way to it. Nothing the page shortens is missing here.

type OpenCard = (thesisId: string) => void;
type Cards = ReadonlyMap<string, CardOut>;

function CardRow({ card, children, onOpenCard }: { card: CardOut; children?: ReactNode; onOpenCard: OpenCard }) {
  return (
    <li className="cu-oncard">
      <Lamp state={card.state} />
      <span className="cu-oncardname">{card.name}</span>
      <button type="button" className="cu-more" aria-label={`Open ${card.name}`} onClick={() => onOpenCard(card.thesis_id)}>
        Open card
      </button>
      {children}
    </li>
  );
}

/** One event in full. `only` lists one card's row; the count still says how many cards it is on. */
function EventBlock({ entry, cards, today, onOpenCard, only }: { entry: EntryOut; cards: Cards; today: string; onOpenCard: OpenCard; only?: string }) {
  const tally = tallyOf([entry]);
  const rows = rowsByCard(entry).filter(([o]) => only === undefined || o.thesis_id === only);
  return (
    <section className="cu-event" data-detail={entry.key}>
      <h2 className={entry.label.length > 90 ? "cu-disp is-long" : "cu-disp"}>{entry.label}</h2>
      <p className="cu-chips">
        <span className="cu-chip">
          <KindMark group={entry.kind_group} small />
          {KIND_WORD[entry.kind_group]}
        </span>
        <span className="cu-mid">{whenWords(entry, today)}</span>
        {tally.all > 1 && <span className="cu-mid">On {cardCount(tally)}</span>}
      </p>
      {entry.unplaced_reason && <p className="cu-mid cu-small">{WHY_UNPLACED[entry.unplaced_reason]}</p>}
      <ul>
        {rows.map((entered) => {
          const card = cards.get(entered[0].thesis_id);
          if (!card) return null;
          const against = againstExit(entry, card, today);
          return (
            <CardRow key={card.thesis_id} card={card} onOpenCard={onOpenCard}>
              <span className="cu-cardfacts">
                {cardLine(card, today)}.{against && ` ${against}`}
                {entered.length > 1 && ` ${enteredWords(entered.length)}`}
                {entered.map((o) => (
                  <span key={o.catalyst_id} className={entered.length > 1 ? "cu-dim cu-sub" : "cu-dim"}>
                    {" "}
                    {o.kind ? `Kind: ${o.kind}.` : "No kind."}
                    {o.when_label?.trim() && ` Timing as written: “${o.when_label.trim()}”.`}
                  </span>
                ))}
              </span>
            </CardRow>
          );
        })}
      </ul>
    </section>
  );
}

function CardList({ title, cards, today, onOpenCard }: { title: string; cards: readonly CardOut[]; today: string; onOpenCard: OpenCard }) {
  if (cards.length === 0) return null;
  return (
    <section>
      <h3>{title}</h3>
      <ul>
        {cards.map((c) => (
          <CardRow key={c.thesis_id} card={c} onOpenCard={onOpenCard}>
            <span className="cu-cardfacts">{cardLine(c, today)}.</span>
          </CardRow>
        ))}
      </ul>
    </section>
  );
}

/** Everything on one day. The Month Wall shows it beside the calendar, the panel everywhere else. */
export function DayDetail({ day, view, cards, onOpenCard }: { day: Day; view: View; cards: Cards; onOpenCard: OpenCard }) {
  const { today } = view;
  return (
    <>
      {day.entries.length === 0 && <p className="cu-dim">{nothing("No dated event", view.filtered)}.</p>}
      {day.entries.map((e) => (
        <EventBlock key={e.key} entry={e} cards={cards} today={today} onOpenCard={onOpenCard} />
      ))}
      <CardList title="Armed, entry window ends" cards={day.armedWindows} today={today} onOpenCard={onOpenCard} />
      <CardList title="Not Armed, entry window ends" cards={day.otherWindows} today={today} onOpenCard={onOpenCard} />
      <CardList title="Exit-by" cards={day.exits} today={today} onOpenCard={onOpenCard} />
    </>
  );
}

export function DetailPanel({ target, view, cards, onClose, onOpenCard }: { target: Target; view: View; cards: Cards; onClose: () => void; onOpenCard: OpenCard }) {
  const today = view.today;
  const events = (list: readonly EntryOut[], only?: string) =>
    list.map((e) => <EventBlock key={e.key} entry={e} only={only} cards={cards} today={today} onOpenCard={onOpenCard} />);
  let title: string;
  let body: ReactNode;
  if (target.kind === "day") {
    const day = dayOf(view, target.on);
    title = `${longDay(target.on, today)}, ${away(target.on, today)}`;
    body = <DayDetail day={day} view={view} cards={cards} onOpenCard={onOpenCard} />;
  } else if (target.kind === "card") {
    const card = cards.get(target.id);
    const holds = (e: EntryOut) => e.on_cards.some((o) => o.thesis_id === target.id);
    const mine = view.entries.filter(holds);
    title = card?.name ?? "Card";
    body = card && (
      <>
        <ul>
          <CardRow card={card} onOpenCard={onOpenCard}>
            <span className="cu-cardfacts">{cardLine(card, today)}.</span>
          </CardRow>
        </ul>
        <p className="cu-mid">{eventsOnCard(mine.length, view.all.entries.filter(holds).length)}</p>
        {events(mine, target.id)}
      </>
    );
  } else {
    const wanted = new Set(target.keys);
    const list = view.entries.filter((e) => wanted.has(e.key));
    title = target.title || (list[0] ? whenWords(list[0], today) : "Event");
    body = (
      <>
        {target.note && <p className="cu-mid">{target.note}</p>}
        {events(list)}
      </>
    );
  }
  return (
    <Drawer open onClose={onClose} title={<span className="cu-paneltitle">{title}</span>}>
      <div className="cu-page cu-panel">{body}</div>
    </Drawer>
  );
}

