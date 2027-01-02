import { useState, type ReactNode } from "react";
import { Link } from "react-router";

import { fmtDate } from "../../util/format";
import { RecordStartNote } from "../RecordStartNote";
import type { DashboardProps } from "../registry";
import { CompanyPanel } from "./CompanyPanel";
import "./front-page.css";
import { NightMap } from "./NightMap";
import { Glyph, Lamp, LeftLines, Move, Pills, Spark, Tide, Who } from "./parts";
import { useFrontPage, type CardOut, type CompanyOut, type FrontPageOut, type Tier } from "./useFrontPage";
import {
  STATE_WORD,
  TIER_TITLE,
  armedCards,
  armedWhy,
  chipOf,
  clocksUnchecked,
  errorWords,
  headline,
  leadWords,
  leavings,
  leftCards,
  longDay,
  nameOf,
  newsHeadline,
  newsSource,
  nightSentence,
  plural,
  shortName,
  shortWhy,
  sumWords,
  tickerOf,
  weekday,
  windowWords,
} from "./words";

// Front Page (docs/dashboards/front-page.md): the night What Changed lists, told as stories. Two views of one read:
// the front page (a lead, who armed, who left and why, the filings, the cards, then the small print) and the Night
// map. Armed orange is the only loud color and marks only Armed; a name that left carries it hollow. Every tier, order
// and reason is computed server-side; a folded list always offers the rest, and a company opens on its whole record.

type View = "front" | "map";
type Mode = "last_night" | "7d" | "date";
type Open = (c: CompanyOut) => void;
type LeadKind = "newly_armed" | "left_armed";

const SINCE: readonly { mode: Mode; label: string }[] = [
  { mode: "last_night", label: "Last night" },
  { mode: "7d", label: "Last 7 days" },
  { mode: "date", label: "Since a date" },
];
const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/;
const LEAD_MAX = 9;
const SIDE_MAX = 8;
const NEWS_MAX = 7;
// past this many names a routine group prints its tickers alone until opened
const TICKERS_ONLY_FROM = 24;

/** A list cut to its first `max`, with the button that shows the rest. */
function Folded<T>({ items, max, children }: { items: readonly T[]; max: number; children: (shown: readonly T[]) => ReactNode }) {
  const [all, setAll] = useState(false);
  return (
    <>
      {children(all ? items : items.slice(0, max))}
      {items.length > max && (
        <button type="button" className="fp-more" onClick={() => setAll((v) => !v)}>
          {all ? "Show fewer" : `Show all ${items.length}`}
        </button>
      )}
    </>
  );
}

function Head({ title, note }: { title: string; note?: ReactNode }) {
  return (
    <div className="fp-sect">
      <h2>{title}</h2>
      {note !== undefined && <span className="fp-dim">{note}</span>}
    </div>
  );
}

function Mini({ company, as, onOpen }: { company: CompanyOut; as: LeadKind; onOpen: Open }) {
  return (
    <button type="button" className="fp-mini" onClick={() => onOpen(company)}>
      <span className="fp-minitop">
        <span className={company.ticker ? "fp-tk" : "fp-tk is-none"}>{tickerOf(company)}</span>
        <Move move={company.move} />
      </span>
      <span className="fp-nm" title={company.registered_name ?? undefined}>
        {nameOf(company)}
      </span>
      <Spark company={company} as={as} />
      <Pills company={company} as={as} max={1} />
    </button>
  );
}

function SideRow({ data, company, as, onOpen }: { data: FrontPageOut; company: CompanyOut; as: LeadKind; onOpen: Open }) {
  return (
    <button type="button" className="fp-row" onClick={() => onOpen(company)}>
      <span className="fp-rowtext">
        <span className="fp-rowname">
          <Who company={company} />
        </span>
        <span className="fp-rowsub">
          {as === "left_armed" ? (
            <LeftLines data={data} cards={leftCards(company)} />
          ) : (
            <>
              On {armedCards(company).map((k) => shortName(data, k.thesis_id)).join(", ")}
              <span className="fp-leftline">{armedWhy(data, company)}</span>
            </>
          )}
        </span>
      </span>
      <Spark company={company} as={as} w={78} h={34} />
    </button>
  );
}

function Story({ data, company, as, onOpen }: { data: FrontPageOut; company: CompanyOut; as: LeadKind; onOpen: Open }) {
  const left = as === "left_armed";
  const on = (left ? leftCards(company) : armedCards(company)).map((k) => shortName(data, k.thesis_id)).join(", ");
  const groups = left ? leavings(leftCards(company)) : [];
  const named = groups.length > 1; // each line then opens with its own cards
  const title = headline(company, as);
  // the headline can be the whole reason already
  const why = named || !groups[0] || !title.toLowerCase().includes(shortWhy(groups[0].left).toLowerCase());
  return (
    <button type="button" className="fp-story" onClick={() => onOpen(company)}>
      <span className="fp-storytop">
        <span className={company.ticker ? "fp-tk" : "fp-tk is-none"}>{tickerOf(company)}</span>
        <Move move={company.move} />
      </span>
      <span className="fp-disp">{title}</span>
      <Spark company={company} as={as} w={250} h={58} />
      <span className="fp-by">
        {left ? <LeftLines data={data} cards={leftCards(company)} why={why} /> : <span className="fp-leftline">{armedWhy(data, company)}</span>}
        {!named && on}
      </span>
    </button>
  );
}

function CardLine({ card, left, note, onOpenCard }: { card: CardOut; left?: boolean; note?: string; onOpenCard: (id: string) => void }) {
  const title = card.state_before ? `${card.name}: ${STATE_WORD[card.state_before]} to ${STATE_WORD[card.state]}` : card.name;
  return (
    <button type="button" className="fp-cardline" title={title} onClick={() => onOpenCard(card.thesis_id)}>
      <Lamp state={card.state} left={left} />
      <span>
        {card.short_name}
        {note && <span className="fp-dim"> {note}</span>}
      </span>
    </button>
  );
}

function CardsColumn({ data, onOpenCard }: { data: FrontPageOut; onOpenCard: (id: string) => void }) {
  const byName = (a: CardOut, b: CardOut) => b.armed - a.armed || a.name.localeCompare(b.name);
  const moved = data.cards.filter((c) => c.state_before !== null && c.state_before !== c.state).sort(byName);
  const fresh = data.cards.filter((c) => c.new).sort(byName);
  const turned = data.cards.filter((c) => c.keys.length > 0).sort((a, b) => a.name.localeCompare(b.name));
  const groups: [string, CardOut[], (c: CardOut) => string | undefined][] = [
    ["Into Armed", moved.filter((c) => c.state === "armed"), (c) => `${c.armed} armed`],
    ["Out of Armed", moved.filter((c) => c.state_before === "armed"), (c) => `now ${STATE_WORD[c.state]}`],
    ["Other moves", moved.filter((c) => c.state !== "armed" && c.state_before !== "armed"), (c) => `now ${STATE_WORD[c.state]}`],
    ["New cards", fresh, (c) => STATE_WORD[c.state]],
  ];
  return (
    <div>
      <Head title="Cards that moved" note={moved.length} />
      {groups.map(
        ([title, cards, note]) =>
          cards.length > 0 && (
            <div key={title} className="fp-group">
              <h3>{title}</h3>
              <Folded items={cards} max={12}>
                {(shown) =>
                  shown.map((c) => (
                    <CardLine key={c.thesis_id} card={c} left={title === "Out of Armed"} note={note(c)} onOpenCard={onOpenCard} />
                  ))
                }
              </Folded>
            </div>
          ),
      )}
      {moved.length + fresh.length === 0 && <p className="fp-dim">No card changed column.</p>}
      {turned.length > 0 && (
        <div className="fp-group">
          <h3>Keys turned</h3>
          <Folded items={turned} max={8}>
            {(shown) =>
              shown.map((c) => (
                <CardLine
                  key={c.thesis_id}
                  card={c}
                  note={c.keys.map((k) => `${k.label} ${k.turned ? "on" : "off"}`).join(", ")}
                  onOpenCard={onOpenCard}
                />
              ))
            }
          </Folded>
        </div>
      )}
    </div>
  );
}

function DatesColumn({ data }: { data: FrontPageOut }) {
  const closing = new Map<string, CardOut[]>();
  const due = data.cards.filter((c) => c.entry_window !== null).sort((a, b) => a.entry_window!.on.localeCompare(b.entry_window!.on) || a.name.localeCompare(b.name));
  for (const c of due) closing.set(c.entry_window!.on, [...(closing.get(c.entry_window!.on) ?? []), c]);
  const unchecked = clocksUnchecked(data);
  const exits = data.cards.filter((c) => c.exit_by !== null).sort((a, b) => a.name.localeCompare(b.name));
  return (
    <div>
      <Head title="Entry windows closing" />
      {[...closing].map(([on, cards]) => {
        return (
          <div className="fp-news" key={on}>
            <Glyph name="clock" />
            <div>
              <div className="fp-newshead">{windowWords(cards[0].entry_window!)}</div>
              <div className="fp-rowsub">{cards.map((c) => c.short_name).join(", ")}</div>
            </div>
          </div>
        );
      })}
      {due.length === 0 && <p className="fp-dim">{unchecked.length === 0 ? "None within three days." : "None within three days on the cards checked."}</p>}
      {unchecked.length > 0 && (
        <p className="fp-dim fp-small" title={unchecked.join(", ")}>
          {plural(unchecked.length, "card")} not checked: new, or with no call that could be read.
        </p>
      )}
      {exits.length > 0 && (
        <div className="fp-group">
          <h3>Exit-by reached</h3>
          {exits.map((c) => (
            <p key={c.thesis_id} className="fp-rowsub">
              {c.short_name}, {fmtDate(c.exit_by!.on)}
            </p>
          ))}
        </div>
      )}
    </div>
  );
}

const SMALL_PRINT: Tier[] = ["broke_out", "fell_back", "other_new", "still_below", "still_firing", "stopped"];

function SmallGroup({ tier, companies, onOpen }: { tier: Tier; companies: CompanyOut[]; onOpen: Open }) {
  const long = tier === "still_below" && companies.length >= TICKERS_ONLY_FROM;
  const [moves, setMoves] = useState(!long);
  return (
    <section data-testid={`fp-small-${tier}`}>
      <h3>
        {TIER_TITLE[tier]} <span className="fp-dim">{companies.length}</span>
      </h3>
      {long && (
        <button type="button" className="fp-more is-tight" aria-expanded={moves} onClick={() => setMoves((v) => !v)}>
          {moves ? "Tickers only" : "Show names and moves"}
        </button>
      )}
      <div className={moves ? undefined : "fp-tickers"}>
        {companies.map((c) => {
          const armed = c.also_armed_on.length > 0 || c.cards.some((k) => k.armed);
          return (
            <button
              type="button"
              className="fp-agateline"
              key={c.security_id}
              title={nameOf(c)}
              aria-label={`${tickerOf(c)}, ${nameOf(c)}${armed ? ", armed" : ""}`}
              onClick={() => onOpen(c)}
            >
              <span>
                {armed && <Lamp state="armed" />}
                {moves ? tickerOf(c) : (c.ticker ?? nameOf(c))}
              </span>
              {moves && (
                <>
                  <span className="fp-nm">{nameOf(c)}</span>
                  <Move move={c.move} />
                </>
              )}
            </button>
          );
        })}
      </div>
    </section>
  );
}

function Front({
  data,
  lastNight,
  controls,
  onOpen,
  onOpenCard,
}: {
  data: FrontPageOut;
  lastNight: boolean;
  controls: ReactNode;
  onOpen: Open;
  onOpenCard: (id: string) => void;
}) {
  const byId = new Map(data.companies.map((c) => [c.security_id, c]));
  const lead = data.lead;
  const led = (lead?.company_ids ?? []).map((id) => byId.get(id)).filter((c) => c !== undefined);
  const used = new Set(led.map((c) => c.security_id));
  const kind: LeadKind = lead?.kind ?? "newly_armed";
  const other: LeadKind = kind === "newly_armed" ? "left_armed" : "newly_armed";
  // every company that armed, or left, on any card: one that did both is in both lists, so each list is its count
  const having = (k: LeadKind) =>
    data.companies.filter((c) => c.told.some((t) => t.tier === k)).sort((a, b) => Number(a.tier !== k) - Number(b.tier !== k));
  const rest = having(kind).filter((c) => !used.has(c.security_id));
  const side = having(other);
  const small = SMALL_PRINT.map((t) => [t, data.companies.filter((c) => c.tier === t)] as const).filter(([, cs]) => cs.length > 0);
  const { title, deck } = leadWords(data);
  const night = nightSentence(data, lastNight);
  return (
    <>
      <header className="fp-mast">
        <h1>Front Page</h1>
        {data.latest && (
          <p className="fp-date">
            <b>
              {weekday(data.latest)}, {longDay(data.latest)}
            </b>
            {data.baseline ? `against ${fmtDate(data.baseline)}` : "the first recorded night"}
            {data.opens_on && `, for ${weekday(data.opens_on)}'s open, ${fmtDate(data.opens_on)}`}
          </p>
        )}
      </header>
      {controls}
      <div className="fp-night">
        <div>
          <p>
            <b>{night.armed}</b>
            {night.rest}
          </p>
          {sumWords(data) && <p className="fp-sums">{sumWords(data)}</p>}
        </div>
        <Tide data={data} />
      </div>

      <div className="fp-front">
        <article className="fp-lead" data-testid="fp-lead">
          <h2 className="fp-disp">{title}</h2>
          <p className="fp-deck">{deck}</p>
          {lead?.thesis_id ? (
            <Folded items={led} max={LEAD_MAX}>
              {(shown) => (
                <div className={led.length < 4 ? "fp-multi is-few" : "fp-multi"}>
                  {shown.map((c) => (
                    <Mini key={c.security_id} company={c} as={kind} onOpen={onOpen} />
                  ))}
                </div>
              )}
            </Folded>
          ) : (
            led.map((c) => (
              <button type="button" className="fp-leadchart" key={c.security_id} onClick={() => onOpen(c)} aria-label={`${tickerOf(c)}, ${nameOf(c)}: open the record`}>
                <Spark company={c} as={kind} w={640} h={190} label />
                <span className="fp-leadfoot">
                  <Move move={c.move} />
                  <Pills company={c} as={kind} />
                </span>
              </button>
            ))
          )}
        </article>
        <aside className="fp-side">
          <Head title={TIER_TITLE[other]} note={side.length} />
          {side.length === 0 && <p className="fp-dim">None.</p>}
          <Folded items={side} max={SIDE_MAX}>
            {(shown) => shown.map((c) => <SideRow key={c.security_id} data={data} company={c} as={other} onOpen={onOpen} />)}
          </Folded>
        </aside>
      </div>

      {rest.length > 0 && (
        <section className="fp-band">
          <Head title={kind === "newly_armed" ? "Also newly armed" : "Also left Armed"} note={rest.length} />
          <Folded items={rest} max={SIDE_MAX}>
            {(shown) => (
              <div className="fp-stories">
                {shown.map((c) => (
                  <Story key={c.security_id} data={data} company={c} as={kind} onOpen={onOpen} />
                ))}
              </div>
            )}
          </Folded>
        </section>
      )}

      <section className={data.news.length > 0 ? "fp-band fp-three" : "fp-band fp-three is-two"}>
        {data.news.length > 0 && (
          <div>
            <Head title="Filings and company news" note={data.news.length} />
            <Folded items={data.news} max={NEWS_MAX}>
              {(shown) =>
                shown.map((ref) => {
                  const c = byId.get(ref.security_id);
                  const e = c?.events[ref.event];
                  if (!c || !e) return null;
                  return (
                    <button type="button" className="fp-news" key={`${ref.security_id}-${ref.event}`} onClick={() => onOpen(c)}>
                      <Glyph name={chipOf(e).glyph} />
                      <span>
                        <span className="fp-newshead">{newsHeadline(nameOf(c), e)}</span>
                        <span className="fp-rowsub">
                          <span className={c.ticker ? "fp-tk" : "fp-tk is-none"}>{tickerOf(c)}</span> · {newsSource(e)}
                        </span>
                      </span>
                    </button>
                  );
                })
              }
            </Folded>
          </div>
        )}
        <CardsColumn data={data} onOpenCard={onOpenCard} />
        <DatesColumn data={data} />
      </section>

      {small.length > 0 && (
        <section className="fp-band is-last">
          <Head title="The fine print" note="every other company that changed, with its move that day" />
          <div className="fp-agate">
            {small.map(([tier, companies]) => (
              <SmallGroup key={tier} tier={tier} companies={companies} onOpen={onOpen} />
            ))}
          </div>
        </section>
      )}
      <p className="fp-rule">
        The lead is the bigger of newly armed and left Armed, on the card with the most such names. Stories go by how many cards a name
        changed on, then by the size of its move that day. An orange dot in the fine print marks a name armed on a card.
      </p>
    </>
  );
}

/** What the page rests on, and every card it could not read. */
function WorkLine({ data }: { data: FrontPageOut }) {
  const names = (cards: { thesis_name: string }[]) => cards.map((c) => c.thesis_name).join(", ");
  const rebuilt = data.cards.filter((c) => c.reconstructed && c.lines > 0);
  const said: [string, string?][] = [
    [plural(data.live_cards, "live card")],
    [`${data.cards_with_change} changed`],
    [`all ${plural(data.lines, "change", "changes")} are on this page; open a company for its full record`],
  ];
  if (data.not_yet_created > 0) said.push([`${plural(data.not_yet_created, "card")} made after this night, not counted`]);
  if (data.unrecorded.length > 0) said.push([`${plural(data.unrecorded.length, "card")} with no recorded call yet`, names(data.unrecorded)]);
  if (data.unreadable.length > 0) said.push([`${plural(data.unreadable.length, "card's", "cards'")} newest call could not be read, not shown or counted`, names(data.unreadable)]);
  if (data.baseline_unreadable.length > 0)
    said.push([`${plural(data.baseline_unreadable.length, "card's", "cards'")} earlier call could not be read, not compared or counted`, names(data.baseline_unreadable)]);
  if (rebuilt.length > 0) said.push([`${plural(rebuilt.length, "card's", "cards'")} newest row was rebuilt after a missed night`, rebuilt.map((c) => c.name).join(", ")]);
  return (
    <p className="fp-rule" data-testid="fp-work">
      {said.map(([text, title], i) => (
        <span key={i} title={title}>
          {i > 0 && " · "}
          {text}
        </span>
      ))}
    </p>
  );
}

export default function FrontPage({ asof, onSelectThesis }: DashboardProps) {
  const [view, setView] = useState<View>("front");
  const [mode, setMode] = useState<Mode>("last_night");
  const [picked, setPicked] = useState<string | null>(null);
  // the date picker's bounds, kept from the record when it opens: a refused date must not lose them
  const [range, setRange] = useState<{ min: string | null; max: string | null }>({ min: null, max: null });
  const [openId, setOpenId] = useState<string | null>(null);
  const q = useFrontPage(asof, mode === "date" ? (picked ?? "last_night") : mode);
  const data = q.data;
  const open = data?.companies.find((c) => c.security_id === openId);

  const choose = (m: Mode) => {
    if (m === "date") {
      const min = data?.first_recorded ?? range.min;
      const start = data?.baseline ?? data?.latest ?? null;
      setPicked((p) => p ?? (start && min && start < min ? min : start));
      setRange({ min, max: data?.latest ?? range.max });
    }
    setMode(m);
  };

  // the page on screen is another night's, or another span's, until the asked one arrives
  const stale = q.isPlaceholderData && data?.latest ? data : null;
  const asked = stale && (asof === stale.asof ? fmtDate(stale.latest) : `the newest night up to ${fmtDate(asof)}`);
  const against = mode === "7d" ? "7 days earlier" : mode === "date" && picked ? fmtDate(picked) : "the night before";

  const controls = (
    <div className="fp-controls">
      <div className="fp-seg" role="group" aria-label="View">
        {(["front", "map"] as const).map((v) => (
          <button type="button" key={v} aria-pressed={view === v} onClick={() => setView(v)}>
            {v === "front" ? "Front page" : "Night map"}
          </button>
        ))}
      </div>
      <div className="fp-seg" role="group" aria-label="Compare with">
        {SINCE.map((s) => (
          <button
            type="button"
            key={s.mode}
            aria-pressed={mode === s.mode}
            disabled={s.mode === "date" && mode !== "date" && !data?.latest}
            onClick={() => choose(s.mode)}
          >
            {s.label}
          </button>
        ))}
      </div>
      {mode === "date" && (
        <input
          type="date"
          aria-label="Compare with the night of"
          value={picked ?? ""}
          min={range.min ?? undefined}
          max={range.max ?? undefined}
          onChange={(e) => {
            if (ISO_DATE.test(e.target.value)) setPicked(e.target.value);
          }}
        />
      )}
      {q.isFetching && !stale && <span className="fp-dim">updating…</span>}
      <Link className="fp-other" to="/dashboards/what-changed">
        What Changed, line by line
      </Link>
      {stale && (
        <p className="fp-loading" role="status">
          <b>
            Loading {asked} against {against}…
          </b>{" "}
          Still showing {fmtDate(stale.latest)}
          {stale.baseline && ` against ${fmtDate(stale.baseline)}`}.
        </p>
      )}
    </div>
  );

  let body: ReactNode;
  if (q.isLoading) body = <>{controls}<p className="fp-dim">Reading the two nights and the closes of every company that changed…</p></>;
  else if (q.error || !data) body = <>{controls}<p className="fp-error" role="alert">{errorWords(q.error)}</p></>;
  else if (data.latest === null)
    body = (
      <>
        <header className="fp-mast">
          <h1>Front Page</h1>
        </header>
        {controls}
        <p className="fp-deck">{data.live_cards === 0 ? "No card yet, so there is no night to tell." : "No recorded night yet."}</p>
      </>
    );
  else if (view === "map") body = <NightMap data={data} controls={controls} onOpen={(c) => setOpenId(c.security_id)} onOpenCard={(id) => onSelectThesis(id)} />;
  else
    body = (
      <Front
        // a new night starts with its lists folded
        key={`${data.latest}|${data.baseline}`}
        data={data}
        lastNight={data.since === "last_night"}
        controls={controls}
        onOpen={(c) => setOpenId(c.security_id)}
        onOpenCard={(id) => onSelectThesis(id)}
      />
    );

  return (
    <div className="fp-page fp-scroll">
      <div className={stale ? "fp-wrap is-stale" : "fp-wrap"} aria-busy={stale !== null}>
        {body}
        {data && !q.error && <WorkLine data={data} />}
        <RecordStartNote empty={data !== undefined && data.latest === null} />
      </div>
      {data && open && (
        <CompanyPanel data={data} company={open} onClose={() => setOpenId(null)} onOpenCompany={(thesisId, securityId) => {
            setOpenId(null); // the shell opens its own company drawer in this one's place
            onSelectThesis(thesisId, securityId);
          }} />
      )}
    </div>
  );
}
