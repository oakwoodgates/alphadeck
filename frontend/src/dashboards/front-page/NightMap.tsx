import { useRef, useState, type CSSProperties, type FocusEvent, type MouseEvent, type ReactNode } from "react";

import { Lamp, LeftLines, Move, Spark, Tide, Who } from "./parts";
import { STATE_WORD, TIER_TITLE, armedWhy, cardNotes, headline, nameOf, plural, shortName, tickerOf } from "./words";
import type { CardOut, CompanyOut, FrontPageOut, OnCardOut, Tier } from "./useFrontPage";

// The Night map: one row per card that changed, one square per company on it, what it lost to the left and what it
// gained to the right. A square is told by its side, its fill and its shape together; the legend names each.

type Square = { company: CompanyOut; on: OnCardOut };
type Row = { card: CardOut; lost: Square[]; gained: Square[] };

const LOST: Tier[] = ["stopped", "still_below", "other_new", "fell_back", "news", "left_armed"];
const GAINED: Tier[] = ["newly_armed", "news", "broke_out", "other_new", "still_firing"];
const LEGEND: Tier[] = ["newly_armed", "broke_out", "news", "other_new", "still_firing", "left_armed", "fell_back", "still_below", "stopped"];
const PANE_ROWS = 12;

export function mapRows(d: FrontPageOut): Row[] {
  const by = new Map<string, Square[]>();
  for (const company of d.companies) {
    for (const on of company.cards) {
      const list = by.get(on.thesis_id);
      if (list) list.push({ company, on });
      else by.set(on.thesis_id, [{ company, on }]);
    }
  }
  const order = (tiers: Tier[]) => (a: Square, b: Square) => tiers.indexOf(a.on.tier) - tiers.indexOf(b.on.tier);
  return d.cards
    .filter((c) => c.lines > 0)
    .map((card) => {
      const all = by.get(card.thesis_id) ?? [];
      return {
        card,
        lost: all.filter((s) => s.on.side === "lost").sort(order(LOST)),
        gained: all.filter((s) => s.on.side === "gained").sort(order(GAINED)),
      };
    });
}

function CardMove({ card }: { card: CardOut }) {
  const moved = card.state_before !== null && card.state_before !== card.state;
  return (
    <span className="fp-cardmove">
      <Lamp state={card.state} />
      {moved ? `${STATE_WORD[card.state_before!]} → ${STATE_WORD[card.state]}` : STATE_WORD[card.state]}
      {card.new && ", new card"}
      {card.not_compared && ", earlier call unreadable"}
      {" · "}
      {card.armed_before !== null && card.armed_before !== card.armed ? `${card.armed_before} → ${card.armed}` : card.armed} armed
    </span>
  );
}

function Pane({ data, row, onOpen, onOpenCard }: { data: FrontPageOut; row: Row; onOpen: (c: CompanyOut) => void; onOpenCard: (id: string) => void }) {
  const [all, setAll] = useState<Tier | null>(null);
  const squares = [...row.gained, ...row.lost];
  const tiers: Tier[] = ["newly_armed", "left_armed", "news", "broke_out", "fell_back", "other_new", "still_below", "still_firing", "stopped"];
  const notes = cardNotes(row.card);
  return (
    <aside className="fp-pane" aria-label={row.card.name}>
      <CardMove card={row.card} />
      <h2 className="fp-disp">{row.card.short_name}</h2>
      {row.card.name !== row.card.short_name && <p className="fp-dim fp-small">{row.card.name}</p>}
      <button type="button" className="fp-more" onClick={() => onOpenCard(row.card.thesis_id)}>
        Open the card
      </button>
      {notes.map((n) => (
        <p key={n} className="fp-small">
          {n}
        </p>
      ))}
      {row.card.reconstructed && <p className="fp-dim fp-small">This card's newest row was rebuilt after a missed night.</p>}
      {tiers.map((t) => {
        const here = squares.filter((s) => s.on.tier === t);
        if (here.length === 0) return null;
        const shown = all === t ? here : here.slice(0, PANE_ROWS);
        return (
          <section key={t}>
            <h3>
              {TIER_TITLE[t]} <span className="fp-dim">{here.length}</span>
            </h3>
            {shown.map(({ company, on }) => (
              <button type="button" className="fp-row" key={company.security_id} onClick={() => onOpen(company)}>
                <span className="fp-rowtext">
                  <span className="fp-rowname">
                    <Who company={company} />
                  </span>
                  <span className="fp-rowsub">
                    <Move move={company.move} />
                    {on.left && <LeftLines data={data} cards={[on]} />}
                    {on.changes.includes("armed") && <span className="fp-leftline">{armedWhy(data, company, [on])}</span>}
                  </span>
                </span>
                <Spark company={company} as={t} w={78} h={34} />
              </button>
            ))}
            {here.length > PANE_ROWS && (
              <button type="button" className="fp-more" onClick={() => setAll(all === t ? null : t)}>
                {all === t ? "Show fewer" : `Show all ${here.length}`}
              </button>
            )}
          </section>
        );
      })}
    </aside>
  );
}

const TIP_W = 238;
const TIP_H = 190;

export function NightMap({
  data,
  controls,
  onOpen,
  onOpenCard,
}: {
  data: FrontPageOut;
  controls: ReactNode;
  onOpen: (c: CompanyOut) => void;
  onOpenCard: (id: string) => void;
}) {
  const [picked, setPicked] = useState<string | null>(null);
  const [tip, setTip] = useState<{ company: CompanyOut; as: Tier; x: number; y: number } | null>(null);
  const paneRef = useRef<HTMLDivElement>(null);
  const rows = mapRows(data);
  const sel = rows.find((r) => r.card.thesis_id === picked) ?? rows[0];
  const c = data.counts;
  const moved = data.cards.filter((k) => k.state_before !== null && k.state_before !== k.state).length;
  const mostLost = Math.max(...rows.map((r) => r.lost.length), 4);
  const mostGained = Math.max(...rows.map((r) => r.gained.length), 4);
  // each side takes the room its longest row needs, and neither is squeezed below about a quarter
  const sides = { "--fp-l": `${Math.max(mostLost, mostGained * 0.35)}fr`, "--fp-r": `${Math.max(mostGained, mostLost * 0.35)}fr` } as CSSProperties;

  const show = ({ company, on }: Square, e: MouseEvent | FocusEvent) => {
    const box = e.currentTarget.getBoundingClientRect();
    setTip({
      company,
      as: on.tier,
      x: Math.max(8, Math.min(box.right + 10, window.innerWidth - TIP_W - 12)),
      y: Math.max(8, Math.min(box.bottom + 8, window.innerHeight - TIP_H)),
    });
  };
  const pick = (id: string) => {
    setPicked(id);
    // on a narrow screen the pane is under the map: bring it into view
    if (window.matchMedia?.("(max-width: 1080px)").matches) requestAnimationFrame(() => paneRef.current?.scrollIntoView({ block: "start" }));
  };
  const square = (s: Square) => {
    const { company, on } = s;
    return (
    <button
      type="button"
      key={company.security_id}
      className={`fp-cell is-${on.tier}`}
      aria-label={`${tickerOf(company)} ${nameOf(company)}, ${TIER_TITLE[on.tier].toLowerCase()} on ${shortName(data, on.thesis_id)}`}
      onClick={() => onOpen(company)}
      onMouseEnter={(e) => show(s, e)}
      onMouseLeave={() => setTip(null)}
      onFocus={(e) => show(s, e)}
      onBlur={() => setTip(null)}
    />
    );
  };

  return (
    <>
      <header className="fp-maphead">
        <h1>
          Night
          <br />
          map
        </h1>
        <dl className="fp-big">
          <div>
            <dt>Armed companies</dt>
            <dd>{c.armed_before !== null ? `${c.armed_before} → ${c.armed}` : c.armed}</dd>
          </div>
          <div>
            <dt>Newly armed on a card</dt>
            <dd>{c.newly_armed}</dd>
          </div>
          <div>
            <dt>Left Armed on a card</dt>
            <dd>{c.left_armed}</dd>
          </div>
          <div>
            <dt>Cards that moved</dt>
            <dd>{moved}</dd>
          </div>
        </dl>
        <Tide data={data} w={230} />
      </header>
      {controls}
      {rows.length === 0 ? (
        <p className="fp-dim">No card changed.</p>
      ) : (
        <div className="fp-mapgrid">
          <div>
            <div className="fp-legend">
              {LEGEND.map((t) => (
                <span key={t}>
                  <i className={`fp-cell is-${t}`} aria-hidden="true" />
                  {TIER_TITLE[t]}
                </span>
              ))}
            </div>
            <div style={sides}>
              <div className="fp-mapcols">
                <div>
                  {rows.length} of {plural(data.live_cards, "card")} changed
                </div>
                <div>Lost ground</div>
                <div>Gained ground</div>
              </div>
              {rows.map((r) => {
                const k = r.card;
                const on = sel?.card.thesis_id === k.thesis_id;
                const changed = k.state_before !== null && k.state_before !== k.state;
                const states = changed ? `${STATE_WORD[k.state_before!]} to ${STATE_WORD[k.state]}` : STATE_WORD[k.state];
                return (
                  <div className={`fp-maprow${changed ? " is-moved" : ""}${on ? " is-sel" : ""}`} key={k.thesis_id} data-testid="fp-maprow">
                    <button type="button" className="fp-maplabel" aria-pressed={on} title={`${k.name}: ${states}`} onClick={() => pick(k.thesis_id)}>
                      {changed && (
                        <>
                          <Lamp state={k.state_before!} />
                          <span className="fp-dim">→</span>
                        </>
                      )}
                      <Lamp state={k.state} />
                      <span className="fp-ellipsis">{k.short_name}</span>
                    </button>
                    <div className="fp-cells is-lost">{r.lost.map(square)}</div>
                    <div className="fp-cells">{r.gained.map(square)}</div>
                  </div>
                );
              })}
            </div>
            <p className="fp-rule">
              One square is one company on that card. Cards are ordered by names armed minus names that left Armed, then by breakouts minus
              fall-backs. A filing sits on the side it speaks for. A card with no square changed only in its state, keys or dates: pick it to read them.
            </p>
          </div>
          <div ref={paneRef}>{sel && <Pane key={sel.card.thesis_id} data={data} row={sel} onOpen={onOpen} onOpenCard={onOpenCard} />}</div>
        </div>
      )}
      {tip && (
        <div className="fp-tip" style={{ left: tip.x, top: tip.y, width: TIP_W }} role="presentation">
          <div className="fp-tiptop">
            <span className="fp-tk">{tickerOf(tip.company)}</span>
            <Move move={tip.company.move} />
          </div>
          <div>{nameOf(tip.company)}</div>
          <Spark company={tip.company} as={tip.as} w={210} h={50} />
          <div className="fp-mid">{headline(tip.company, tip.as)}</div>
        </div>
      )}
    </>
  );
}
