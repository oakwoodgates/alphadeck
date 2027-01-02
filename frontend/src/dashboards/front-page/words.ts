import { fmtDate } from "../../util/format";
import type {
  CardOut,
  CompanyOut,
  EventOut,
  FrontPageOut,
  GapOut,
  LeadOut,
  LeftCode,
  LeftOut,
  MoveOut,
  OnCardOut,
  SignalOut,
  TellingOut,
  Tier,
} from "./useFrontPage";

// Every sentence on the Front Page (docs/dashboards/front-page.md), built from the payload alone. Pure: which story a
// company is, its order and its reasons are the server's; this file only words them. Leaving Armed is never worded as
// a sell, and what the record does not say is said to be unknown.

export type GlyphName = "up" | "down" | "buy" | "sell" | "doc" | "flag" | "bolt" | "split" | "lag" | "eye" | "stop" | "clock";

const WORDS = ["no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"];
export const numberWord = (n: number): string => WORDS[n] ?? n.toLocaleString("en-US");
export const capital = (s: string): string => s.charAt(0).toUpperCase() + s.slice(1);
export const plural = (n: number, one: string, many = `${one}s`): string => `${n.toLocaleString("en-US")} ${n === 1 ? one : many}`;
const MINUS = "−";

export function usd(n: number): string {
  if (n >= 1e9) return `$${(n / 1e9).toFixed(1).replace(/\.0$/, "")}B`;
  if (n >= 999_500) return `$${(n / 1e6).toFixed(1).replace(/\.0$/, "")}M`;
  return n >= 1e3 ? `$${Math.round(n / 1e3)}K` : `$${Math.round(n)}`;
}

/** A price: whole dollars from 1,000, cents below it, four figures under a dollar. */
export function price(n: number): string {
  if (n >= 1000) return n.toLocaleString("en-US", { maximumFractionDigits: 0 });
  return n >= 1 ? n.toFixed(2) : n.toPrecision(3);
}

/** A fraction of one as a signed percent. */
export function signedPct(fraction: number): string {
  const pct = fraction * 100;
  const digits = Math.abs(pct) >= 99.95 ? 0 : 1;
  const text = Math.abs(pct).toFixed(digits);
  if (Number(text) === 0) return `${text}%`;
  return `${pct > 0 ? "+" : MINUS}${text}%`;
}

export const times = (n: number): string => `${n >= 100 ? Math.round(n).toLocaleString("en-US") : n.toFixed(1)}×`;
const pct1 = (n: number): string => `${Number(n.toFixed(1))}%`;

export function weekday(iso: string): string {
  return new Date(`${iso}T00:00:00Z`).toLocaleDateString("en-US", { weekday: "long", timeZone: "UTC" });
}
export function longDay(iso: string): string {
  return new Date(`${iso}T00:00:00Z`).toLocaleDateString("en-US", { month: "long", day: "numeric", timeZone: "UTC" });
}

/** A name in the possessive. */
const own = (name: string) => (name.endsWith("s") ? `${name}'` : `${name}'s`);

/** The name a story uses: the company's, else its ticker. */
export const nameOf = (c: Pick<CompanyOut, "name" | "ticker">): string => c.name ?? c.ticker ?? "A company with no name on file";
export const tickerOf = (c: Pick<CompanyOut, "ticker">): string => c.ticker ?? "no ticker";

// ---------------------------------------------------------------------------------------------------------
// what stands in for a reading that is not shown
// ---------------------------------------------------------------------------------------------------------

export function gapWords(g: GapOut): string {
  switch (g.code) {
    case "no_price":
      return "no price on file";
    case "no_price_since":
      return `no price since ${fmtDate(g.on)}`;
    case "no_prior_close":
      return "no close the session before";
    case "split_unconfirmed":
      return "split not adjusted yet";
    case "split_unsettled":
      return "split under review";
    case "mixed_scale":
      return "prices on two scales";
    case "price_in_doubt":
      return "price in doubt";
    case "few_closes":
      return g.closes === 1 ? "only 1 close so far" : `only ${g.closes ?? 0} closes so far`;
    case "read_failed":
      return "prices could not be read";
    case "before_record":
      return "armed before the record starts";
    case "level_scale":
      return "level recorded on another price scale";
  }
}

export const moveWords = (m: MoveOut): string => (m.ret !== null ? signedPct(m.ret) : m.gap ? gapWords(m.gap) : "");

// ---------------------------------------------------------------------------------------------------------
// one signal
// ---------------------------------------------------------------------------------------------------------

type Signal = Pick<EventOut, "kind" | "figures" | "label">;

const KIND: Record<EventOut["kind"], { glyph: GlyphName; word: string }> = {
  technical_breakout: { glyph: "up", word: "Breakout" },
  breakdown: { glyph: "down", word: "Fell back" },
  insider: { glyph: "buy", word: "Insider buy" },
  insider_sell: { glyph: "sell", word: "Insider sale" },
  activist_stake: { glyph: "flag", word: "13D" },
  catalyst: { glyph: "bolt", word: "Catalyst" },
  corporate_risk: { glyph: "doc", word: "8-K" },
  dilution_risk: { glyph: "split", word: "Dilution" },
  laggard: { glyph: "lag", word: "Laggard" },
  theme_conviction: { glyph: "flag", word: "Theme" },
  squeeze: { glyph: "up", word: "Squeeze" },
  etf_launch: { glyph: "flag", word: "ETF launch" },
  etf_flow: { glyph: "up", word: "ETF flow" },
};

export type Chip = { glyph: GlyphName; word: string; figure: string | null };

/** A signal as a pill: what it is and the one figure that sizes it, when the record keeps one. */
export function chipOf(e: Signal & Partial<Pick<EventOut, "change" | "continuing">>): Chip {
  const f = e.figures;
  const base = KIND[e.kind];
  let word = base.word;
  let figure: string | null = null;
  switch (e.kind) {
    case "technical_breakout":
      if (f.level_kind === "high_52w") word = "52-week high";
      figure = f.volume !== null ? `${times(f.volume)} vol` : null;
      break;
    case "breakdown":
      word = f.level_kind === "average" ? `Below ${f.average_days ?? "its"}-day average` : e.continuing ? "Still below" : "Fell back";
      figure = f.close !== null && f.level ? `${pct1(Math.abs(f.close / f.level - 1) * 100)} under` : null;
      break;
    case "insider":
    case "insider_sell":
      figure = f.usd !== null ? [usd(f.usd), f.people ? plural(f.people, "person", "people") : null].filter(Boolean).join(", ") : null;
      break;
    case "activist_stake":
      figure = f.pct_of_class !== null ? pct1(f.pct_of_class) : null;
      break;
    case "catalyst":
      if (f.growth !== null) {
        word = "Revenue";
        figure = signedPct(f.growth);
      } else if (f.item) figure = `8-K ${f.item}`;
      break;
    case "corporate_risk":
      figure = f.item;
      break;
    case "dilution_risk":
      if (f.share_growth_pct !== null) figure = `+${pct1(f.share_growth_pct)}`;
      else if (f.principal_usd !== null) figure = `${usd(f.principal_usd)} convertible`;
      break;
    case "laggard":
      figure = f.ret !== null ? signedPct(f.ret) : null;
      break;
  }
  if (e.change === "trigger_gone") return { glyph: "stop", word: `${word} stopped`, figure: null };
  return { glyph: base.glyph, word, figure };
}

/** A filing or company-news event as a headline about the company. */
export function newsHeadline(n: string, e: Signal): string {
  const f = e.figures;
  const people = (verb: string, verbs: string, who = "insider") =>
    f.people === null || f.people === 1
      ? `${capital(who === "insider" ? "an insider" : who)} ${verb} ${usd(f.usd ?? 0)} of ${n}`
      : `${capital(numberWord(f.people))} insiders ${verbs} ${usd(f.usd ?? 0)} of ${n}`;
  switch (e.kind) {
    case "insider":
      return f.usd !== null ? people("buys", "buy") : `Insider buying reported in ${n}`;
    case "insider_sell":
      return f.usd !== null ? people("sells", "sell") : `Insider selling reported in ${n}`;
    case "activist_stake":
      if (f.filer && f.pct_of_class !== null) return `${f.filer} discloses ${pct1(f.pct_of_class)} of ${n}`;
      return f.filer ? `${f.filer} discloses a stake in ${n}` : `Activist stake disclosed in ${n}`;
    case "corporate_risk":
      return `${n}: ${f.item_words ?? "a risk event reported"}`;
    case "dilution_risk":
      if (f.share_growth_pct !== null) return `${own(n)} share count is up ${pct1(f.share_growth_pct)}`;
      return f.principal_usd !== null ? `${n} has ${usd(f.principal_usd)} of convertible debt` : `${n}: dilution flagged`;
    case "catalyst":
      if (f.growth !== null) return `${own(n)} revenue growth picks up to ${pct1(f.growth * 100)}`;
      return f.item_words ? `${n}: ${f.item_words}` : `${n}: new catalyst`;
    default:
      return `${n}: ${e.label}`;
  }
}

/** The line under a news headline: where it was filed, or the record's own sentence when no figure was kept. */
export function newsSource(e: Signal): string {
  const f = e.figures;
  switch (e.kind) {
    case "insider":
    case "insider_sell":
      return f.usd !== null ? `Form 4${f.senior ? ", senior officer among them" : ""}` : e.label;
    case "activist_stake":
      return "Schedule 13D";
    case "corporate_risk":
      return f.item ? `8-K item ${f.item}` : e.label;
    case "dilution_risk":
      if (f.share_growth_pct !== null) return f.quarters ? `Share count over ${numberWord(f.quarters)} quarters` : "Share count";
      return e.label;
    case "catalyst":
      if (f.growth !== null) return f.prior_growth !== null ? `Year over year, was ${pct1(f.prior_growth * 100)}` : "Year over year";
      return f.item ? `8-K item ${f.item}` : e.label;
    default:
      return e.label;
  }
}

// ---------------------------------------------------------------------------------------------------------
// one company
// ---------------------------------------------------------------------------------------------------------

/** The cards a company left, and the ones it armed on. */
export const leftCards = (c: CompanyOut): OnCardOut[] => c.cards.filter((k) => k.left !== null);
export const armedCards = (c: CompanyOut): OnCardOut[] => c.cards.filter((k) => k.changes.includes("armed"));
export const isArmed = (c: CompanyOut): boolean => c.also_armed_on.length > 0 || c.cards.some((k) => k.armed);

/** The company told from one of its tiers. A company can arm on one card and leave another, so a list asks for its
 *  own side; a tier it is not in reads as its own. */
export const toldAs = (c: CompanyOut, tier: Tier = c.tier): TellingOut => c.told.find((t) => t.tier === tier) ?? c.told[0];

const unique = (words: readonly string[]): string[] => [...new Set(words)];
export const listed = (words: readonly string[]): string =>
  words.length < 2 ? (words[0] ?? "") : `${words.slice(0, -1).join(", ")} and ${words[words.length - 1]}`;

/** A risk on the record as what it is and the figure that sizes it, to follow a comma: "2.2% under its base". Null for
 *  a kind that is no risk. */
export function riskWords(r: Signal): string | null {
  const f = r.figures;
  switch (r.kind) {
    case "breakdown": {
      const level = f.level_kind === "average" ? `its ${f.average_days ?? "long"}-day average` : f.level_kind ? "its base" : "its level";
      if (f.close === null || !f.level || f.close >= f.level) return `below ${level}`;
      const under = pct1((1 - f.close / f.level) * 100);
      return under === "0%" ? `just under ${level}` : `${under} under ${level}`;
    }
    case "insider_sell":
      return `${f.people === 1 ? "an insider" : "insiders"} selling${f.usd !== null ? ` ${usd(f.usd)}` : ""}`;
    case "corporate_risk":
      if (f.item === null) return "a risk event in an 8-K";
      return `8-K item ${f.item}${f.item_words ? ` (${f.item_words.replace(/ \(.*\)$/, "")})` : ""}`;
    case "dilution_risk":
      if (f.share_growth_pct !== null) return `share count up ${pct1(f.share_growth_pct)}`;
      return f.principal_usd !== null ? `${usd(f.principal_usd)} of convertible debt` : "dilution flagged";
    default:
      return null;
  }
}
const risksOf = (signals: readonly Signal[]): string[] => unique(signals.map(riskWords).filter((w) => w !== null));
/** The severe risks the record says withhold a name: a cause, unlike a risk that only stands on it. */
const severeOf = (left: LeftOut): string[] => risksOf(left.reasons.filter((r) => r.effect === "blocked"));
/** One risk whole, then how many more the record holds: a row's room. */
const firstOf = (risks: readonly string[]): string => (risks.length > 1 ? `${risks[0]} and ${plural(risks.length - 1, "more risk")}` : (risks[0] ?? ""));

// what makes two leavings the same story: the reason's code and the record's own lines for it
const reasonKey = (left: LeftOut) => [left.code, ...left.reasons.map((r) => r.label)].join("|");
/** Did it leave every card for the same reason, so one headline can say it? */
export const oneReason = (c: CompanyOut): boolean => new Set(leftCards(c).flatMap((k) => (k.left ? [reasonKey(k.left)] : []))).size < 2;

const EARLIER: Partial<Record<EventOut["kind"], string>> = {
  insider: "insider buying",
  activist_stake: "13D",
  theme_conviction: "theme signal",
  laggard: "laggard signal",
  etf_launch: "ETF launch",
  etf_flow: "ETF flow",
};
const earlierName = (s: SignalOut) => EARLIER[s.kind] ?? KIND[s.kind].word.toLowerCase();

/** What a newly armed name rests on when no entry signal of the night is on the cards it armed on: what had fired
 *  before, a breakout first, and the risks that have lifted. Null when a signal of the night is there. */
export function armedBefore(c: CompanyOut, cards: readonly OnCardOut[] = armedCards(c)): { earlier: SignalOut[]; lifted: SignalOut[] } | null {
  const on = new Set(cards.map((k) => k.thesis_id));
  if (c.events.some((e) => e.entry && e.change !== "trigger_gone" && e.thesis_ids.some((id) => on.has(id)))) return null;
  const once = (all: SignalOut[]) => [...new Map(all.map((s) => [`${s.kind}|${s.on}|${s.label}`, s])).values()];
  const first = (s: SignalOut) => (s.kind === "technical_breakout" ? 0 : 1);
  return {
    earlier: once(cards.flatMap((k) => k.earlier)).sort((a, b) => first(a) - first(b)),
    lifted: once(cards.flatMap((k) => k.lifted)),
  };
}

/** Earlier signals and lifted risks in sentences, both stated and neither blamed; empty when there is none. */
export function beforeWords(earlier: readonly SignalOut[], lifted: readonly SignalOut[], baseline: string | null): string {
  const said: string[] = [];
  if (earlier.length > 0) {
    const names = unique(earlier.map((s) => `${earlierName(s)}${s.on ? ` ${fmtDate(s.on)}` : ""}`));
    said.push(`Armed on ${names.length === 1 ? "an earlier signal" : "earlier signals"}: ${names.join(", ")}.`);
  }
  if (lifted.length > 0) {
    const risks = risksOf(lifted);
    said.push(`A risk on it on ${fmtDate(baseline)} has lifted${risks.length > 0 ? `: ${listed(risks)}` : ""}.`);
  }
  return said.join(" ");
}

/** Why a name armed with no signal of the night behind it, or null when one is. */
export function armedWhy(d: FrontPageOut, c: CompanyOut, cards?: readonly OnCardOut[]): string | null {
  const b = armedBefore(c, cards);
  return b && (beforeWords(b.earlier, b.lifted, d.baseline) || "The record does not say what it armed on.");
}

const earlierChip = (s: SignalOut): Chip => ({ glyph: "clock", word: `Earlier ${earlierName(s)}`, figure: s.on ? fmtDate(s.on) : null });

/** The same as pills, each worded as not of this night. */
export function beforeChips(b: { earlier: SignalOut[]; lifted: SignalOut[] }): Chip[] {
  const chips = b.earlier.map(earlierChip);
  if (b.lifted.length > 0) chips.push({ glyph: "stop", word: "Risk lifted", figure: null });
  return chips.length > 0 ? chips : [{ glyph: "stop", word: "Reason not on record", figure: null }];
}

function armsHeadline(c: CompanyOut): string {
  const n = nameOf(c);
  const s = armedBefore(c)?.earlier[0];
  if (!s) return `${n} arms`;
  return s.on ? `${n} arms on its ${fmtDate(s.on)} ${earlierName(s)}` : `${n} arms on an earlier ${earlierName(s)}`;
}

function leftHeadline(c: CompanyOut, told: TellingOut): string {
  const n = nameOf(c);
  const lefts = leftCards(c).flatMap((k) => (k.left ? [k.left] : []));
  if (!oneReason(c)) return `${n} leaves Armed on ${numberWord(lefts.length)} cards`;
  switch (lefts[0]?.code) {
    case "below_level":
      if (told.level_kind === "average") return `${n} falls below its ${told.average_days ?? "long"}-day average`;
      return told.level !== null ? `${n} falls back below ${price(told.level)}` : `${n} closes below its level`;
    case "blocked": {
      const severe = severeOf(lefts[0]);
      return severe.length > 0 ? `${n} is held back: ${severe[0]}` : `${n} is held back by a severe risk`;
    }
    case "off_card":
      return `${n} comes off the card's voting names`;
    case "risk_stands": {
      const risks = risksOf(lefts[0].reasons);
      if (risks.length === 0) return `${n} leaves Armed with a risk signal standing`;
      return `${n} leaves Armed, ${risks[0]}`; // the record's first, whose level the chart draws
    }
    case "stopped":
      return `${own(n)} signal stops firing`;
    default:
      return `${n} leaves Armed`;
  }
}

/** The story's headline, told from `tier`. A price in it is the telling's level, the one its chart draws. */
export function headline(c: CompanyOut, tier: Tier = c.tier): string {
  const n = nameOf(c);
  const told = toldAs(c, tier);
  const e = told.event !== null ? c.events[told.event] : undefined;
  switch (told.tier) {
    case "newly_armed":
      if (!e) return armsHeadline(c);
      if (e.figures.level_kind === "high_52w") return `${n} arms at a 52-week high`;
      if (e.figures.volume_backed && e.figures.volume !== null) return `${n} arms on ${times(e.figures.volume)} volume`;
      return e.figures.volume_backed === false ? `${n} arms on price, volume light` : `${n} arms on a breakout`;
    case "left_armed":
      return leftHeadline(c, told);
    case "news":
      return e ? newsHeadline(n, e) : n;
    case "broke_out":
      return e?.figures.level_kind === "high_52w" ? `${n} clears its 52-week high` : `${n} clears its recent high`;
    case "fell_back":
    case "still_below": {
      const still = told.tier === "still_below";
      if (told.level_kind === "average") return `${n} ${still ? "stays" : "falls"} below its ${told.average_days ?? "long"}-day average`;
      if (told.level === null) return `${n} ${still ? "stays" : "falls"} below its level`;
      return `${n} ${still ? "stays" : "falls back"} below ${price(told.level)}`;
    }
    case "other_new":
      if (!e) return `${n} is new on watch`;
      if (e.kind === "laggard") return `${n} trails its group`;
      if (e.kind === "theme_conviction") return `${n} gains the theme signal`;
      return `${n}: ${KIND[e.kind].word.toLowerCase()}`;
    case "still_firing":
      return `${n} is still firing`;
    case "stopped":
      return `${own(n)} signal stops firing`;
  }
}

// ---------------------------------------------------------------------------------------------------------
// one leaving
// ---------------------------------------------------------------------------------------------------------

/** Why it left, in a few words for a row with no headline over it. */
export function shortWhy(left: LeftOut): string {
  const r = left.reasons;
  const risks = risksOf(r);
  const standing = firstOf(risks) || "a risk signal stands";
  const severe = firstOf(severeOf(left));
  const facts: string[] = [];
  switch (left.code) {
    case "below_level":
      facts.push("closed below its level");
      if (severe) facts.push(`also held back: ${severe}`);
      break;
    case "blocked":
      facts.push(severe ? `held back: ${severe}` : "held back by a severe risk");
      break;
    case "off_card":
      facts.push("off the card's voting names");
      if (r.length > 0) facts.push(standing);
      break;
    case "risk_stands":
      facts.push(standing);
      break;
    case "stopped":
      facts.push(r.length === 1 ? `${KIND[r[0].kind].word} signal stopped` : `${numberWord(r.length)} signals stopped`);
      break;
    case "unknown":
      facts.push("reason not on record");
      break;
  }
  if (left.window_ended) facts.push(`entry window ran to ${fmtDate(left.window_ended)}`);
  if (left.off_since) facts.push("since taken off the card's voting names");
  return capital(facts.join(", "));
}

/** What the record holds beside the reason a headline already gives: two more risks at most, then how many are left.
 *  Empty when the headline says it all. */
export function besideWhy(left: LeftOut): string {
  if (left.code === "stopped" || left.code === "unknown") return `${shortWhy(left)}.`;
  const risks = risksOf(left.reasons);
  // beside a close below the level, a severe risk is a cause of its own and says so
  const severe = left.code === "below_level" ? severeOf(left) : [];
  const others = (left.code === "off_card" ? risks : risks.slice(1)).map((w) => (severe.includes(w) ? `held back by ${w}` : w));
  const more = others.length > 2 ? ` and ${others.length - 2} more` : "";
  return [
    others.length > 0 && `Also ${others.slice(0, 2).join(", ")}${more}.`,
    left.window_ended && `Entry window ran to ${fmtDate(left.window_ended)}.`,
    left.off_since && "Since taken off the card's voting names.",
  ]
    .filter(Boolean)
    .join(" ");
}

const IT_LEFT: Record<LeftCode, string> = {
  below_level: "It closed below the level its entry depends on.",
  blocked: "It is held back by a severe risk.",
  off_card: "It is no longer among the card's voting names.",
  risk_stands: "It has a risk signal standing.",
  stopped: "A signal it armed on stopped firing.",
  unknown: "The record does not say why.",
};

/** Why one company left one card, in sentences. Facts beside the reason are stated, never blamed. */
export function longWhy(left: LeftOut): string {
  const risks = listed(risksOf(left.reasons));
  const severe = listed(severeOf(left));
  const named: Partial<Record<LeftCode, string | false>> = {
    blocked: severe && `It is held back by a severe risk: ${severe}.`,
    risk_stands: risks && `A risk signal stands on it: ${risks}. The record does not call that the cause.`,
  };
  return [
    named[left.code] || IT_LEFT[left.code],
    left.code === "below_level" && severe && `A severe risk holds it back too: ${severe}.`,
    left.code === "off_card" && left.reasons.length > 0 && `A risk signal stands on it too${risks ? `: ${risks}` : ""}.`,
    left.window_ended && `Its entry window ran to ${fmtDate(left.window_ended)}.`,
    left.off_since && "It has since come off the card's voting names.",
  ]
    .filter(Boolean)
    .join(" ");
}

/** "Armed 5 sessions": the recorded run, "over" when it reaches the start of the record. */
export function runWords(left: LeftOut): string {
  if (left.sessions === null) return "How long it was armed is not on record";
  return `Armed ${left.over ? "over " : ""}${plural(left.sessions, "session")}`;
}

/** The run and the return since it armed; a return that cannot be shown says why, except one the run already does. */
export function leftSubline(left: LeftOut): { run: string; since: MoveOut | null } {
  return { run: runWords(left), since: left.since.gap?.code === "before_record" ? null : left.since };
}

export type Leaving = { cards: OnCardOut[]; left: LeftOut };

/** A company's leavings, the cards that read the same together: two reasons, or two runs, are never told as one. */
export function leavings(cards: readonly OnCardOut[]): Leaving[] {
  const out = new Map<string, Leaving>();
  for (const k of cards) {
    if (!k.left) continue;
    const l = k.left;
    const key = [reasonKey(l), shortWhy(l), runWords(l), l.armed_on, l.left_on].join("|");
    const seen = out.get(key);
    if (seen) seen.cards.push(k);
    else out.set(key, { cards: [k], left: l });
  }
  return [...out.values()];
}

// ---------------------------------------------------------------------------------------------------------
// the night
// ---------------------------------------------------------------------------------------------------------

/** The night in one sentence, in its parts: the armed companies are bold on the page. */
export function nightSentence(d: FrontPageOut, lastNight: boolean): { armed: string; rest: string } {
  const c = d.counts;
  const armed = `${plural(c.armed, "company is", "companies are")} armed`;
  if (d.baseline === null) return { armed, rest: ". There is no earlier recorded night to compare with." };
  if (c.armed_before === null) return { armed, rest: `. No card could be compared with ${fmtDate(d.baseline)}.` };
  const than = lastNight ? "the night before" : fmtDate(d.baseline);
  const change =
    c.armed === c.armed_before
      ? `, the same as ${lastNight ? "" : "on "}${than}`
      : `, ${c.armed > c.armed_before ? "up" : "down"} from ${c.armed_before.toLocaleString("en-US")}${lastNight ? "" : ` on ${than}`}`;
  return { armed, rest: `${change}. ${cardsMoved(d) ?? "No card moved in or out of Armed."}` };
}

function cardsMoved(d: FrontPageOut): string | null {
  const [into, out] = [d.counts.cards_into_armed, d.counts.cards_out_of_armed];
  if (!into && !out) return null;
  return `${capital(numberWord(into))} ${into === 1 ? "card" : "cards"} moved into Armed and ${out ? numberWord(out) : "none"} moved out.`;
}

/** How the company counts add up, with the two kinds of "newly armed" told apart. */
export function sumWords(d: FrontPageOut): string | null {
  const c = d.counts;
  if (c.armed_before === null) return null;
  const parts = [`${c.armed_before} armed before, ${c.entered} came in, ${c.left} went out, ${c.armed} now.`];
  if (c.newly_armed || c.entered_on_new_cards) {
    const already = c.newly_armed_already ? `, ${c.newly_armed_already} of them armed on another card already` : "";
    const fresh = c.entered_on_new_cards ? `; ${c.entered_on_new_cards} came in on a new card` : "";
    parts.push(`Newly armed on a card: ${c.newly_armed}${already}${fresh}.`);
  }
  if (c.left_armed) {
    const still = c.left_still_armed ? `, ${c.left_still_armed} of them still armed on another card` : "";
    parts.push(`Left Armed on a card: ${c.left_armed}${still}.`);
  }
  return parts.join(" ");
}

/** What happened to `n` of a card lead's leavers, one sentence per reason. */
const WHY: Record<LeftCode, (n: number, w: string) => string> = {
  below_level: (n, w) => `${w} closed below the level ${n === 1 ? "its entry depends" : "their entries depend"} on.`,
  blocked: (n, w) => `${w} ${n === 1 ? "is" : "are"} held back by a severe risk.`,
  stopped: (_n, w) => `${w} had a signal stop firing.`,
  off_card: (n, w) => `${w} ${n === 1 ? "is" : "are"} no longer among the card's voting names.`,
  risk_stands: (n, w) => `${w} ${n === 1 ? "has" : "have"} a risk signal standing.`,
  unknown: (_n, w) => `For ${w.toLowerCase()} the record does not say why.`,
};
const WHY_ORDER: LeftCode[] = ["below_level", "blocked", "stopped", "off_card", "risk_stands", "unknown"];

// a standing risk as the group it falls in, worded for one name and for several
function riskGroup(r: Signal): [one: string, many: string] {
  const f = r.figures;
  switch (r.kind) {
    case "breakdown": {
      if (f.level_kind === "average") return [`below its ${f.average_days ?? "long"}-day average`, `below their ${f.average_days ?? "long"}-day average`];
      return f.level_kind ? ["under its base", "under their base"] : ["below its level", "below their level"];
    }
    case "insider_sell":
      return ["with insiders selling", "with insiders selling"];
    case "corporate_risk":
      return ["with a risk event in an 8-K", "with a risk event in an 8-K"];
    case "dilution_risk":
      return ["with dilution flagged", "with dilution flagged"];
    default:
      return ["with another risk", "with another risk"];
  }
}

const LEAD_GROUPS = 3;
/** Leavers grouped by `of` each of their reasons, in words: the largest group, then two more at most. A name counts
 *  in every group it is in, which "of them" leaves open. */
function groupWords(lefts: readonly LeftOut[], of: (r: LeftOut["reasons"][number]) => [one: string, many: string]): string {
  const groups = new Map<string, { words: [string, string]; names: number }>();
  for (const l of lefts) {
    for (const words of new Map(l.reasons.map((r) => [of(r)[0], of(r)])).values()) {
      const seen = groups.get(words[0]);
      groups.set(words[0], { words, names: (seen?.names ?? 0) + 1 });
    }
  }
  const top = [...groups.values()].sort((a, b) => b.names - a.names).slice(0, LEAD_GROUPS);
  if (lefts.length === 1) return listed(top.map((g) => g.words[0]));
  return listed(
    top.map((g, i) => `${g.names === lefts.length ? "all" : i === 0 ? `${g.names} of them` : g.names} ${g.words[g.names === 1 ? 0 : 1]}`),
  );
}

/** The leavers a risk stood on, by what the risks are. */
const standingWords = (lefts: readonly LeftOut[]): string =>
  `${capital(numberWord(lefts.length))} left with a risk signal standing, ${groupWords(lefts, riskGroup)}.`;

// a severe risk as its group: an 8-K by its item, the rest by kind, since their figures differ by name
const SEVERE: Partial<Record<EventOut["kind"], string>> = {
  insider_sell: "insiders selling",
  dilution_risk: "dilution flagged",
  breakdown: "a close below its level",
};
function severeGroup(r: Signal): [string, string] {
  const words = `by ${(r.kind === "corporate_risk" && riskWords(r)) || SEVERE[r.kind] || "another risk"}`;
  return [words, words];
}

/** The leavers a severe risk withholds, by which risk: here the record does give the cause. */
const severeWords = (lefts: readonly LeftOut[]): string =>
  lefts.length === 1
    ? `One is held back ${groupWords(lefts, severeGroup)}, a severe risk.`
    : `${capital(numberWord(lefts.length))} are held back by a severe risk, ${groupWords(lefts, severeGroup)}.`;

/** `lefts` = the leavings `why` counts. */
export function whyWords(why: LeadOut["why"], lefts: readonly LeftOut[] = []): string {
  const said = (k: LeftCode): string => {
    const named = lefts.filter((l) => l.code === k && l.reasons.length > 0);
    if (k === "risk_stands" && named.length > 0) return standingWords(named);
    if (k === "blocked" && named.some((l) => severeOf(l).length > 0)) return severeWords(named);
    return WHY[k](why[k] ?? 0, capital(numberWord(why[k] ?? 0)));
  };
  return WHY_ORDER.filter((k) => why[k]).map(said).join(" ");
}

/** The headline when no name armed or left: what the counts say did happen, never "nothing" beside a count. */
function noLeadWords(d: FrontPageOut): { title: string; deck: string } {
  const c = d.counts;
  const fresh = d.cards.filter((k) => k.new).length;
  const unread = d.baseline_unreadable.length;
  if (c.armed_before === null && d.baseline !== null && d.latest !== d.first_recorded) {
    const why = [
      fresh > 0 && `${plural(fresh, "card")} had no recorded call by then`,
      unread > 0 && `${plural(unread, "earlier call")} could not be read`,
    ].filter(Boolean);
    return { title: "Nothing to compare with", deck: `No card could be compared with ${fmtDate(d.baseline)}${why.length ? `: ${why.join(", ")}` : ""}.` };
  }
  if (c.armed_before === null) return { title: "The first recorded night", deck: "With no earlier night to compare with, every recorded card is new." };
  if (d.lines === 0) return { title: d.since === "last_night" ? "A quiet night" : "Nothing changed", deck: "No card that was compared changed." };
  const brought = c.entered_on_new_cards;
  const deck = [
    fresh > 0 &&
      `${capital(numberWord(fresh))} new ${fresh === 1 ? "card" : "cards"} came in${brought ? `, bringing ${plural(brought, "company", "companies")} into Armed` : ""}.`,
    `No name armed or left Armed on ${fresh + unread > 0 ? "a card that was compared" : "any card"}.`,
    cardsMoved(d),
    d.companies.length > 0 && `${plural(d.companies.length, "company", "companies")} changed in other ways.`,
  ];
  return {
    title: fresh > 0 ? `${capital(numberWord(fresh))} new ${fresh === 1 ? "card" : "cards"}` : "No name arms or leaves",
    deck: deck.filter(Boolean).join(" "),
  };
}

/** What a headline that names one reason leaves to say, in the lead's sentences. */
function soloWhy(left: LeftOut): string {
  if (left.code === "stopped" || left.code === "unknown") return longWhy(left);
  const first = left.code === "below_level" ? IT_LEFT.below_level : "";
  const last = left.code === "risk_stands" ? "The record gives no cause." : "";
  return [first, besideWhy(left), last].filter(Boolean).join(" ");
}

/** One company leading the page, told from the lead's side: a name that left a card and armed on another leads as
 *  whichever the lead is. */
function soloWords(d: FrontPageOut, lead: LeadOut, c: CompanyOut): { title: string; deck: string } {
  const title = headline(c, lead.kind);
  const names = (cards: readonly OnCardOut[]) => cards.map((k) => shortName(d, k.thesis_id)).join(", ");
  if (lead.kind === "newly_armed") return { title, deck: [`Now armed on ${names(armedCards(c))}.`, armedWhy(d, c)].filter(Boolean).join(" ") };
  const left = leftCards(c)[0]?.left;
  const on = `No longer armed on ${names(leftCards(c))}.`;
  if (left && oneReason(c)) return { title, deck: [on, soloWhy(left)].filter(Boolean).join(" ") };
  const why = leavings(leftCards(c)).map((g) => {
    const said = g.left.code === "risk_stands" || g.left.code === "blocked" ? `${shortWhy(g.left)}.` : longWhy(g.left);
    return `${names(g.cards)}: ${said}`;
  });
  return { title, deck: [on, ...why].join(" ") };
}

/** The lead's headline and its standfirst. */
export function leadWords(d: FrontPageOut): { title: string; deck: string } {
  const lead = d.lead;
  const first = d.companies.find((c) => c.security_id === lead?.company_ids[0]);
  if (!lead || !first) return noLeadWords(d);
  const card = d.cards.find((k) => k.thesis_id === lead.thesis_id);
  if (!card) return soloWords(d, lead, first);
  const k = lead.company_ids.length;
  const count = `${card.armed ? plural(card.armed, "armed name") : "no armed names"}`;
  if (lead.kind === "newly_armed") {
    const arms = card.state === "armed" && card.state_before !== "armed";
    const br = lead.broke_out;
    const broke = br === 0 ? "" : `${br === k ? "Every one" : `${capital(numberWord(br))} of them`} closed above a recent high. `;
    return {
      title: arms ? `${card.short_name} arms, with ${numberWord(k)} names at once` : `${capital(numberWord(k))} names arm in ${card.short_name}`,
      deck: `${broke}The card now has ${count}, from ${card.armed_before ?? 0}.`,
    };
  }
  const drops = card.state_before === "armed" && card.state !== "armed";
  const ids = new Set(lead.company_ids);
  const lefts = d.companies.flatMap((c) =>
    ids.has(c.security_id) ? leftCards(c).flatMap((o) => (o.thesis_id === lead.thesis_id && o.left ? [o.left] : [])) : [],
  );
  return {
    title: drops ? `${card.short_name} drops out of Armed` : `${card.short_name} loses ${numberWord(k)} armed names`,
    deck: `${whyWords(lead.why, lefts)} The card has ${count} left, from ${card.armed_before ?? 0}.`,
  };
}

export const shortName = (d: FrontPageOut, thesisId: string): string =>
  d.cards.find((c) => c.thesis_id === thesisId)?.short_name ?? "a card";

export const STATE_WORD: Record<CardOut["state"], string> = {
  incubating: "Incubating",
  warming: "Warming",
  armed: "Armed",
  managing: "Managing",
};

/** "Closes on Friday" or "2 days left, closes Oct 30". */
export const windowWords = (w: NonNullable<CardOut["entry_window"]>): string =>
  w.days ? `${plural(w.days, "day")} left, closes ${fmtDate(w.on)}` : `Closes on ${weekday(w.on)}`;

/** A card's changes beside its state and its names, in words: its keys, its entry window and its exit-by. */
export function cardNotes(c: CardOut): string[] {
  return [
    ...c.keys.map((k) => `${k.label} key turned ${k.turned ? "on" : "off"}`),
    ...(c.entry_window ? [`Entry window: ${windowWords(c.entry_window).replace(/^Closes/, "closes")}`] : []),
    ...(c.exit_by ? [`Exit-by reached ${fmtDate(c.exit_by.on)}`] : []),
  ];
}

/** The cards whose clocks were not looked at: new ones, and those with no call that could be read. */
export const clocksUnchecked = (d: FrontPageOut): string[] => [
  ...d.cards.filter((c) => c.new).map((c) => c.name),
  ...d.unreadable.map((c) => c.thesis_name),
  ...d.unrecorded.map((c) => c.thesis_name),
];

export const TIER_TITLE: Record<Tier, string> = {
  newly_armed: "Newly armed",
  left_armed: "Left Armed",
  news: "Filings and news",
  broke_out: "Broke out",
  fell_back: "Fell back",
  other_new: "Other new signals",
  still_below: "Still below its level",
  still_firing: "Still firing",
  stopped: "Stopped firing",
};

/** What one event did, for the record list. `baseline` = the night the page compares with. */
export function changeWords(e: EventOut, baseline: string | null): string {
  if (e.change === "trigger_gone") return "no longer firing";
  if (e.change === "trigger_redated") return e.previous_on ? `still firing, was dated ${fmtDate(e.previous_on)}` : "still firing";
  if (e.continuing) return `on the card on ${fmtDate(baseline)} too`;
  return e.change === "risk_new" ? "new risk signal" : "new signal";
}

export type Evidence = {
  chip: Chip;
  label: string;
  on: string | null;
  sources: EventOut["sources"];
  /** what the signal is to the cards that hold it; more than one when it is not the same to all */
  notes: { says: string; thesisIds: string[] }[];
};

/** Every signal the record holds on the company: the night's own, then what it is armed on from before, what lifted
 *  and what stands behind a leaving. The same signal on several cards is one entry that names them. */
export function evidenceOf(c: CompanyOut, baseline: string | null): Evidence[] {
  const out = new Map<string, Evidence>();
  const add = (s: SignalOut, chip: Chip, says: string, thesisIds: string[]) => {
    const key = JSON.stringify([s.kind, s.on, s.label, s.sources]);
    const seen = out.get(key) ?? { chip, label: s.label, on: s.on, sources: s.sources, notes: [] };
    out.set(key, seen);
    const fresh = thesisIds.filter((id) => !seen.notes.some((n) => n.thesisIds.includes(id)));
    if (fresh.length === 0) return;
    const same = seen.notes.find((n) => n.says === says);
    if (same) same.thesisIds.push(...fresh);
    else seen.notes.push({ says, thesisIds: fresh });
  };
  for (const e of c.events) add(e, chipOf(e), changeWords(e, baseline), e.thesis_ids);
  for (const k of c.cards) {
    for (const s of k.earlier) add(s, earlierChip(s), `already firing on ${fmtDate(baseline)}`, [k.thesis_id]);
    for (const s of k.lifted) add(s, chipOf(s), `there on ${fmtDate(baseline)}, since lifted`, [k.thesis_id]);
    for (const r of k.left?.reasons ?? []) {
      const gone = k.left?.code === "stopped";
      const says = gone ? "no longer firing" : r.effect === "blocked" ? "severe risk, holds it back" : r.effect === "de_armed" ? "closed below its level" : "risk signal standing";
      add(r, chipOf(gone ? { ...r, change: "trigger_gone" } : r), says, [k.thesis_id]);
    }
  }
  return [...out.values()];
}

const SOURCE: Record<string, string> = {
  price: "Daily closes",
  form4: "Form 4",
  "8-k": "8-K",
  schedule13: "Schedule 13D/G",
  xbrl: "Financial report",
  doe_usaspending: "USAspending award",
  ratified: "Catalyst source",
  thesis_catalyst: "Your catalyst entry",
};
const ACCESSION = /^\d{10}-?\d{2}-?\d{6}$/;
const UUID = /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i;

/** A source in words, with its filing number or its own citation; a stored reference that is only an id or an address
 *  is never printed. */
export function sourceWords(s: EventOut["sources"][number]): string {
  const ref = s.ref.trim();
  const kind = s.source.toLowerCase();
  if (kind === "price" || ref.startsWith("price:")) {
    const day = /\d{4}-\d{2}-\d{2}$/.exec(ref);
    return day ? `${SOURCE.price}, ${fmtDate(day[0])}` : SOURCE.price;
  }
  const name = SOURCE[kind] ?? capital(s.source.replace(/_/g, " "));
  if (ACCESSION.test(ref)) return `${name} ${ref}`;
  return ref === "" || UUID.test(ref) || /^https?:/i.test(ref) ? name : `${name}: ${ref}`;
}
export const isFiling = (s: EventOut["sources"][number]): boolean => ACCESSION.test(s.ref.trim());

/** A 422 carries its reason as a string `detail` (a picked date outside the record); anything else is generic. */
export function errorWords(error: unknown): string {
  if (error && typeof error === "object" && "detail" in error && typeof error.detail === "string") return error.detail;
  return "Could not load the Front Page.";
}
