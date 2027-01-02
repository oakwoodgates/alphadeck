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

// what makes two leavings the same story: the reason's code and the record's own line for it
const reasonKey = (left: LeftOut) => `${left.code}|${left.reasons[0]?.label ?? ""}`;

function leftHeadline(c: CompanyOut, told: TellingOut): string {
  const n = nameOf(c);
  const lefts = leftCards(c).flatMap((k) => (k.left ? [k.left] : []));
  if (new Set(lefts.map(reasonKey)).size > 1) return `${n} leaves Armed on ${numberWord(lefts.length)} cards`;
  switch (lefts[0]?.code) {
    case "below_level":
      if (told.level_kind === "average") return `${n} falls below its ${told.average_days ?? "long"}-day average`;
      return told.level !== null ? `${n} falls back below ${price(told.level)}` : `${n} closes below its level`;
    case "blocked":
      return `${n} is held back by a risk`;
    case "off_card":
      return `${n} comes off the card's voting names`;
    case "risk_stands":
      return `${n} leaves Armed with a risk signal standing`;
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
      if (!e) return `${n} arms`;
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

/** Why it left, in a few words for a row. */
export function shortWhy(left: LeftOut): string {
  const r = left.reasons;
  const facts: string[] = [];
  switch (left.code) {
    case "below_level":
      facts.push("closed below its level");
      break;
    case "blocked":
      facts.push("held back by a severe risk");
      break;
    case "off_card":
      facts.push("off the card's voting names");
      if (r.length > 0) facts.push("a risk signal stands");
      break;
    case "risk_stands":
      facts.push("a risk signal stands");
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
  return [
    IT_LEFT[left.code],
    left.code === "off_card" && left.reasons.length > 0 && "A risk signal stands on it too.",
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

export function whyWords(why: LeadOut["why"]): string {
  return WHY_ORDER.filter((k) => why[k]).map((k) => WHY[k](why[k] ?? 0, capital(numberWord(why[k] ?? 0)))).join(" ");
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

/** One company leading the page, told from the lead's side: a name that left a card and armed on another leads as
 *  whichever the lead is. */
function soloWords(d: FrontPageOut, lead: LeadOut, c: CompanyOut): { title: string; deck: string } {
  const title = headline(c, lead.kind);
  const names = (cards: readonly OnCardOut[]) => cards.map((k) => shortName(d, k.thesis_id)).join(", ");
  if (lead.kind === "newly_armed") return { title, deck: `Now armed on ${names(armedCards(c))}.` };
  const groups = leavings(leftCards(c));
  const why = groups.length === 1 ? longWhy(groups[0].left) : groups.map((g) => `${names(g.cards)}: ${longWhy(g.left)}`).join(" ");
  return { title, deck: `No longer armed on ${names(leftCards(c))}. ${why}` };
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
  return {
    title: drops ? `${card.short_name} drops out of Armed` : `${card.short_name} loses ${numberWord(k)} armed names`,
    deck: `${whyWords(lead.why)} The card has ${count} left, from ${card.armed_before ?? 0}.`,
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

/** A 422 carries its reason as a string `detail` (a picked date outside the record); anything else is generic. */
export function errorWords(error: unknown): string {
  if (error && typeof error === "object" && "detail" in error && typeof error.detail === "string") return error.detail;
  return "Could not load the Front Page.";
}
