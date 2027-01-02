import type { ReactNode } from "react";

import { fmtDate } from "../../util/format";
import { ExternalLink } from "../../components/ExternalLink";
import {
  armedBefore,
  beforeChips,
  besideWhy,
  chipOf,
  gapWords,
  isArmed,
  isFiling,
  leavings,
  leftCards,
  leftSubline,
  moveWords,
  nameOf,
  plural,
  price,
  shortName,
  shortWhy,
  sourceWords,
  tickerOf,
  toldAs,
  type Chip,
  type GlyphName,
} from "./words";
import type { CompanyOut, EventOut, FrontPageOut, MoveOut, OnCardOut, Tier } from "./useFrontPage";

// The marks both views share: glyphs, pills, the day's move, the chart and the fourteen-night bars.

// every glyph is drawn against the same level line, so a name going up through it or down through it reads alone
const GLYPH: Record<GlyphName, ReactNode> = {
  up: (
    <>
      <path d="M2 10h3M8 10h1M12 10h2" opacity=".55" />
      <path d="M4 14 11 4M6.5 4H11v4.5" />
    </>
  ),
  down: (
    <>
      <path d="M2 7h2M7 7h1M12 7h2" opacity=".55" />
      <path d="M4 2l7 10M11 7.5V12H6.5" />
    </>
  ),
  buy: (
    <>
      <circle cx="6" cy="5" r="2.5" />
      <path d="M1.5 14c.4-3 2-4.5 4.5-4.5s4.1 1.5 4.5 4.5M13 4v5M10.5 6.5h5" />
    </>
  ),
  sell: (
    <>
      <circle cx="6" cy="5" r="2.5" />
      <path d="M1.5 14c.4-3 2-4.5 4.5-4.5s4.1 1.5 4.5 4.5M10.5 6.5h5" />
    </>
  ),
  doc: <path d="M3.5 1.5h6l3 3v10h-9zM9.5 1.5v3h3M5.5 8h5M5.5 11h5" />,
  flag: <path d="M3.5 15V2M3.5 2.5h9l-2.5 3 2.5 3h-9" />,
  bolt: <path d="M9 1.5 3.5 9H8l-1 5.5L12.5 7H8z" />,
  split: (
    <>
      <circle cx="8" cy="8" r="6" />
      <path d="M8 2v12M2 8h12" />
    </>
  ),
  lag: <path d="M2 4h11M2 8h7M2 12h3" />,
  eye: (
    <>
      <path d="M1.5 8S4 3.5 8 3.5 14.5 8 14.5 8 12 12.5 8 12.5 1.5 8 1.5 8z" />
      <circle cx="8" cy="8" r="1.8" />
    </>
  ),
  stop: (
    <>
      <path d="M2 8h12" strokeDasharray="2 2" />
      <circle cx="8" cy="8" r="2" />
    </>
  ),
  clock: (
    <>
      <circle cx="8" cy="8" r="6" />
      <path d="M8 4.5V8l2.5 1.5" />
    </>
  ),
};

export function Glyph({ name }: { name: GlyphName }) {
  return (
    <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {GLYPH[name]}
    </svg>
  );
}

export function Pill({ chip, hot = false }: { chip: Chip; hot?: boolean }) {
  return (
    <span className={`fp-chip${hot ? " is-hot" : ""}`}>
      <Glyph name={chip.glyph} />
      {chip.word}
      {chip.figure && <b>{chip.figure}</b>}
    </span>
  );
}

/** A company's signals as pills, the ones behind the told tier first. For a name that left Armed: what it left on,
 *  over every card it left. For one that armed with no signal of the night: what it armed on, worded as earlier. */
export function Pills({ company, as = company.tier, max = 3 }: { company: CompanyOut; as?: Tier; max?: number }) {
  if (as === "left_armed") {
    const chips = new Map<string, Chip>();
    for (const k of leftCards(company))
      for (const r of k.left?.reasons ?? [])
        chips.set(`${k.left?.code === "stopped"}|${r.label}`, chipOf(k.left?.code === "stopped" ? { ...r, change: "trigger_gone" } : r));
    const all = [...chips.values()];
    if (all.length === 0) return null;
    return (
      <span className="fp-chips">
        {all.slice(0, max).map((chip, i) => (
          <Pill key={i} chip={chip} />
        ))}
        {all.length > max && <span className="fp-chip">{all.length - max} more</span>}
      </span>
    );
  }
  const hot = (e: EventOut) => as === "newly_armed" && e.entry && e.change !== "trigger_gone";
  const told = toldAs(company, as).event;
  const rank = (e: EventOut, i: number) => (i === told ? 2 : hot(e) ? 1 : 0);
  const events = company.events.map((e, i) => ({ e, r: rank(e, i) })).sort((a, b) => b.r - a.r);
  const before = as === "newly_armed" ? armedBefore(company) : null;
  const pills = [
    ...(before ? beforeChips(before).map((chip) => ({ chip, hot: false })) : []),
    ...events.map(({ e }) => ({ chip: chipOf(e), hot: hot(e) })),
  ];
  if (pills.length === 0) return null;
  return (
    <span className="fp-chips">
      {pills.slice(0, max).map((p, i) => (
        <Pill key={i} chip={p.chip} hot={p.hot} />
      ))}
      {pills.length > max && <span className="fp-chip">{pills.length - max} more</span>}
    </span>
  );
}

/** A return, or in the same spot the reason there is none. */
export function Move({ move }: { move: MoveOut }) {
  if (move.ret === null) return <span className="fp-gap">{moveWords(move)}</span>;
  const tone = move.ret > 0 ? "is-up" : move.ret < 0 ? "is-down" : "";
  return <span className={`fp-num ${tone}`.trim()}>{moveWords(move)}</span>;
}

/** Why a name left, its armed run and its return since it armed: one line per leaving that reads differently, each
 *  with its cards when there are several. `why` = "beside" under a headline that gives the reason: only what it does not
 *  say; "none" where sentences give it. */
export function LeftLines({ data, cards, why = "full" }: { data: FrontPageOut; cards: readonly OnCardOut[]; why?: "full" | "beside" | "none" }) {
  const groups = leavings(cards);
  return (
    <>
      {groups.map(({ cards: on, left }) => {
        const { run, since } = leftSubline(left);
        const says = why === "full" ? `${shortWhy(left)}.` : why === "beside" ? besideWhy(left) : "";
        return (
          <span className="fp-leftline" key={on[0].thesis_id}>
            {groups.length > 1 && `${on.map((k) => shortName(data, k.thesis_id)).join(", ")}: `}
            {says && `${says} `}
            {left.left_on && left.left_on !== data.latest && `Left ${fmtDate(left.left_on)}. `}
            {run}
            {since && left.armed_on && (
              <>
                , {since.ret === null && `since ${fmtDate(left.armed_on)}: `}
                <Move move={since} />
                {since.ret !== null && ` since ${fmtDate(left.armed_on)}`}
              </>
            )}
          </span>
        );
      })}
    </>
  );
}

const FILINGS_SHOWN = 3;

/** Where the record says a signal came from, in words and linked when it can be. More than a few filings fold behind
 *  their number. */
export function Sources({ sources }: { sources: EventOut["sources"] }) {
  const once = [...new Map(sources.map((s) => [`${s.source}|${s.ref}`, s])).values()];
  const filings = once.filter(isFiling);
  const folded = filings.length > FILINGS_SHOWN;
  const line = (s: EventOut["sources"][number]) => (
    <span key={`${s.source}|${s.ref}`}>{s.url ? <ExternalLink href={s.url}>{sourceWords(s)}</ExternalLink> : sourceWords(s)}</span>
  );
  return (
    <>
      {once.filter((s) => !folded || !isFiling(s)).map(line)}
      {folded && (
        <details className="fp-filings">
          <summary>{filings.length} filings</summary>
          <span>{filings.map(line)}</span>
        </details>
      )}
    </>
  );
}

/** The last closes, with the level the story is about. The reason stands in the chart's place when there is none. */
export function Spark({
  company,
  as = company.tier,
  w = 180,
  h = 56,
  label = false,
}: {
  company: CompanyOut;
  as?: Tier;
  w?: number;
  h?: number;
  label?: boolean;
}) {
  const c = company.chart;
  const armed = as === "newly_armed";
  const left = as === "left_armed";
  if (c.gap || c.closes.length < 2) {
    return (
      <span className="fp-nochart" style={{ aspectRatio: `${w} / ${h}` }}>
        {c.gap ? gapWords(c.gap) : "no chart"}
      </span>
    );
  }
  const level = toldAs(company, as).level;
  const all = level !== null ? [...c.closes, level] : c.closes;
  const lo = Math.min(...all);
  const span = Math.max(...all) - lo || 1;
  const pad = 5;
  const last = c.closes.length - 1;
  const x = (i: number) => pad + (i * (w - 2 * pad)) / last;
  const y = (v: number) => h - pad - ((v - lo) / span) * (h - 2 * pad);
  const pts = c.closes.map((v, i) => `${x(i).toFixed(1)},${y(v).toFixed(1)}`);
  const says = [
    `${tickerOf(company)}, last ${c.closes.length} closes to ${fmtDate(c.last)}`,
    level !== null ? `level ${price(level)}` : null,
  ].filter(Boolean);
  return (
    <span className="fp-spark">
      <svg viewBox={`0 0 ${w} ${h}`} role="img" aria-label={says.join(", ")}>
        {level !== null && <line className="fp-level" x1={pad} x2={w - pad} y1={y(level)} y2={y(level)} />}
        <polyline className="fp-line" points={pts.join(" ")} />
        <polyline className={armed ? "fp-last is-armed" : "fp-last"} points={`${pts[last - 1]} ${pts[last]}`} />
        <circle className={armed ? "fp-end is-armed" : left ? "fp-end is-left" : "fp-end"} cx={x(last)} cy={y(c.closes[last])} r={left ? 3.2 : 3.5} />
        {label && level !== null && (
          <text className="fp-leveltext" x={pad} y={Math.max(10, y(level) - 4)}>
            {price(level)}
          </text>
        )}
      </svg>
      {c.ends_early && <span className="fp-ends">ends {fmtDate(c.last)}</span>}
    </span>
  );
}

/** Armed companies on each of the last recorded nights; tonight's bar carries the Armed color. */
export function Tide({ data, w = 250, h = 54 }: { data: FrontPageOut; w?: number; h?: number }) {
  const nights = data.nights;
  if (nights.length === 0) return null;
  const top = Math.max(...nights.map((n) => n.armed), 1);
  const bw = w / 14;
  const last = nights.length - 1;
  const spoken = nights.map((n) => `${fmtDate(n.night)} ${n.armed}`).join(", ");
  return (
    <svg className="fp-tide" viewBox={`0 0 ${w} ${h + 14}`} width={w} role="img" aria-label={`Armed companies per recorded night: ${spoken}`}>
      {nights.map((n, i) => {
        const bar = Math.max((n.armed / top) * (h - 12), 1.5);
        const shown = i === last || (i === last - 1 && n.armed !== nights[last].armed);
        return (
          <g key={n.night}>
            <title>{`${fmtDate(n.night)}: ${plural(n.armed, "armed company", "armed companies")}, ${plural(n.cards, "card")} in Armed`}</title>
            <rect x={i * bw} y={0} width={bw} height={h} fill="transparent" />
            <rect className={i === last ? "fp-bar is-tonight" : "fp-bar"} x={i * bw + 1} y={h - bar} width={bw - 2} height={bar} rx={Math.min(2.5, bar / 2)} />
            {shown && (
              <text className="fp-barnum" x={i * bw + bw / 2} y={h - bar - 3} textAnchor="middle">
                {n.armed}
              </text>
            )}
          </g>
        );
      })}
      <text className="fp-bardate" x={0} y={h + 12}>
        {fmtDate(nights[0].night)}
      </text>
      {nights.length > 1 && (
        <text className="fp-bardate" x={nights.length * bw} y={h + 12} textAnchor="end">
          {fmtDate(nights[last].night)}
        </text>
      )}
    </svg>
  );
}

/** A card's state mark. Its word is always beside it or in the group's title, so the color is never alone. */
export function Lamp({ state, left = false }: { state: string; left?: boolean }) {
  return <span className={`fp-lamp is-${left ? "left" : state}`} aria-hidden="true" />;
}

/** Ticker then name; a company armed on any card carries the Armed mark. */
export function Who({ company, mark = false }: { company: CompanyOut; mark?: boolean }) {
  return (
    <>
      {mark && isArmed(company) && (
        <span className="fp-lamp is-armed" role="img" aria-label="armed" title="Armed on a card" />
      )}
      <span className={company.ticker ? "fp-tk" : "fp-tk is-none"}>{tickerOf(company)}</span>
      <span className="fp-nm" title={company.registered_name ?? undefined}>
        {nameOf(company)}
      </span>
    </>
  );
}
