// Workbench display helpers — turn the wire figures into the chips/labels the operator reads.
// All values are DATA-DERIVED (the scoring engine, Slice 3); nothing here invents a number.

import { apiErrorText } from "../api/errorText";
import type { ContextRole, ProvenanceOut, ScoredFigureOut } from "../api/hooks";
import { cashSymbol, storedCurrency } from "../components/currency";
import { safeHttpUrl } from "../components/ExternalLink";

// the business-type labels live in the shared util/format (the Cockpit board uses them too); re-exported
// here so the Workbench / DDRail call sites import them alongside the other display helpers.
export { businessTypeLabel, supersectorLabel } from "../util/format";

/** The business-type leaves the re-tag select offers (the finalize rail's set control) — mirrors
 *  domain BusinessType; labels via businessTypeLabel. Display order: the operator-ratified taxonomy. */
export const BUSINESS_TYPES = [
  "miner",
  "bank",
  "utilities",
  "oil_gas",
  "semiconductors",
  "biotech_pharma",
  "medical_devices",
  "healthcare_services",
  "software_it",
  "finance_brokers",
  "real_estate",
  "industrials_machinery",
  "chemicals_materials",
  "comms_media",
  "transportation",
  "consumer_retail",
  "business_services",
  "spac",
  "other",
] as const;

/** The six CONTEXT ROLES (what part a company plays on THIS card) in the order the rail's select offers them —
 *  mirrors domain ContextRole. The `Record<ContextRole, …>` maps below are exhaustive against the generated
 *  enum, so a role added server-side fails the build here instead of rendering a blank. Operator-authored
 *  display metadata: it never feeds the call (#4) and the model never sets it (#3). NAMING GUARD: not
 *  `BasketMember.role` (prose) and not a signal's `role` (entry_trigger / risk_signal). */
export const CONTEXT_ROLES: readonly ContextRole[] = [
  "payer",
  "counter_case",
  "direct_read",
  "participant",
  "benchmark",
  "financier",
];

export const CONTEXT_ROLE_LABEL: Record<ContextRole, string> = {
  payer: "Payer",
  counter_case: "Counter-case",
  direct_read: "Direct read",
  participant: "Participant",
  benchmark: "Benchmark",
  financier: "Financier",
};

/** The hover description of each role (operator-approved copy). */
export const CONTEXT_ROLE_DESCRIPTION: Record<ContextRole, string> = {
  payer: "The demand side: buys the theme's product or pays its price.",
  counter_case: "Loses if the thesis plays out, or wins if it fails.",
  direct_read: "Not in the business, but its numbers forecast what the voting names report.",
  participant: "Does the thesis itself, but it is a slice of the company.",
  benchmark: "A price series that IS the underlying (a spot fund, a physical trust).",
  financier: "Funds the build-out (lenders, convertible buyers).",
};

/** The quiet inline tag for a set role — the lowercase label ("payer", "counter-case", "direct read"). Callers
 *  render it ONLY when a role is set (never a "—" placeholder, WB#3). */
export const contextRoleTag = (role: ContextRole): string => CONTEXT_ROLE_LABEL[role].toLowerCase();

/** A collision-prone SIGNAL acronym term (single all-caps token, letters+digits, ≥2 chars — HBM,
 *  DRAM). Used by the low-quality junk-tell set (`junkTells.ts`). Deliberately the simple v1 rule
 *  (NAND-style real-word acronyms count too) — judged on live data, tweaked after. */
export const isAcronymTerm = (term: string): boolean => /^[A-Z][A-Z0-9]{1,9}$/.test(term.trim());

/** The country bucket for the Country filter, derived from the DISPLAYED origin string (the output of
 *  backend `securities/origin.resolve_origin`): "US" → us; any other place string (Shanghai, Cayman
 *  Islands, London…) → foreign; null/empty (no chip) → unknown. As accurate as the origin chip — it
 *  classifies exactly what the chip shows. View-only display identity; never a call input (#3/#4). */
export type CountryClass = "us" | "foreign" | "unknown";
export const countryClass = (origin: string | null | undefined): CountryClass => {
  const o = (origin ?? "").trim();
  if (!o) return "unknown";
  return o.toUpperCase() === "US" ? "us" : "foreign";
};

/** The filer REGIME name behind a foreign form (the wire `foreign_filer_form`, derived server-side): 40-F →
 *  "Canadian MJDS", 20-F → "FPI" (foreign private issuer), anything else / null → null. Display-only identity
 *  — these regimes are §16-EXEMPT, which is WHY the name files no Form 4 and the insider signal is
 *  structurally unavailable. Never a call input (#3/#4). */
export const filerRegime = (form: string | null | undefined): string | null => {
  const f = (form ?? "").trim().toUpperCase();
  if (f === "40-F") return "Canadian MJDS";
  if (f === "20-F") return "FPI";
  return null;
};

/** Compose the origin string with the foreign-filer tell for the identity cell: a §16-exempt foreign filer
 *  (`form` set) reads "{origin} · {form} · no Form 4" — or "{form} · no Form 4" when the origin is unknown; a
 *  domestic / unknown filer (`form` null) reads its origin UNCHANGED (possibly null → the cell abstains). The
 *  one-line who-and-why; display-only, never a call input. Passing a null origin yields the bare
 *  "{form} · no Form 4" (the ChainEditor's second chip, where origin is already its own chip). */
export const originWithFiler = (
  origin: string | null | undefined,
  form: string | null | undefined,
): string | null => {
  const o = (origin ?? "").trim() || null;
  const f = (form ?? "").trim() || null;
  if (!f) return o; // domestic / unknown filer — origin unchanged (honest abstain when also unknown)
  const filer = `${f} · no Form 4`;
  return o ? `${o} · ${filer}` : filer;
};

/** The insider-signal N/A label for a foreign filer: "N/A — foreign filer (40-F), no Form 4 (§16-exempt)".
 *  The honest "structurally unavailable, not quiet" label shown where an insider-flow reading would otherwise
 *  sit (the NamePanel Indicators + the CallCard sub-note). Display-only. */
export const insiderNaLabel = (form: string | null | undefined): string => {
  const f = (form ?? "").trim() || "foreign form";
  return `N/A — foreign filer (${f}), no Form 4 (§16-exempt)`;
};

/** The exchange bucket for the Exchange filter. The security master carries only five values ever
 *  (measured: Nasdaq / NYSE / OTC / CBOE / empty): NYSE|Nasdaq → main; OTC → otc; empty → unknown;
 *  anything else (CBOE, or a future value) → other. Case-insensitive. View-only; never a call input. */
export type ExchangeClass = "main" | "otc" | "other" | "unknown";
export const exchangeClass = (exchange: string | null | undefined): ExchangeClass => {
  const x = (exchange ?? "").trim();
  if (!x) return "unknown";
  const u = x.toUpperCase();
  if (u === "NYSE" || u === "NASDAQ") return "main";
  if (u === "OTC") return "otc";
  return "other";
};

/** The blank-check (SPAC) bucket for the Type filter + the shell chip tint, derived from the stored
 *  sector: EDGAR's `sicDescription` lands verbatim in `sector`, and SIC 6770's official description is
 *  literally "Blank Checks" — so an enriched blank-check row self-identifies with zero new ingest. A
 *  shell is worthless to the operator until it announces a deal, so the editor quiets it (collapsed
 *  drawer, chip tint), never drops it (#9). Case-insensitive exact match; any other sector → other;
 *  no sector loaded (un-enriched / off-universe) → unknown — never a guessed shell. View-only display
 *  identity; never a call input (#3/#4). */
export type SpacClass = "spac" | "other" | "unknown";
export const spacClass = (sector: string | null | undefined): SpacClass => {
  const s = (sector ?? "").trim();
  if (!s) return "unknown";
  return s.toUpperCase() === "BLANK CHECKS" ? "spac" : "other";
};

/** Gate-3 readiness (ONE rule, three surfaces): does the scored member carry ANY confirmed SURFACE fact
 *  (purity / runway / market cap)? Catalysts + dilution come from the feeds/converts, not the extract, so
 *  they don't count. Shared by the editor's fundamentals badge, the scored row's "get data" control, and
 *  the funnel line — so "has data" can never mean three different things. A ratified shares fact COUNTS
 *  even before a price exists (market_cap.value needs both; a confirmed fact is confirmed data — the
 *  funnel must move when the operator ratifies, or the confirm reads as a no-op). Non-operator
 *  provenance (price bars, the awaiting-note) doesn't count. */
export const memberHasFundamentals = (m: {
  purity?: { pips?: number | null } | null;
  runway?: { pips?: number | null; provenance?: { source: string }[] | null } | null;
  market_cap?: { value?: number | null; provenance?: { source: string }[] | null } | null;
}): boolean =>
  m.purity?.pips != null ||
  m.runway?.pips != null ||
  // a runway that does not apply (V2 C1) has no pips, but its cash fact is still on file
  (m.runway?.provenance ?? []).some((p) => p.source !== "computed") ||
  m.market_cap?.value != null ||
  (m.market_cap?.provenance ?? []).some((p) => p.source !== "price" && p.source !== "computed");

/** A human message from a thrown API error (FastAPI `{detail}`: its sentence, or the first message of a validation
 *  list naming its field); a safe fallback otherwise. */
export function errText(e: unknown): string {
  return apiErrorText(e) ?? "the request was rejected";
}

/** The ratified values ON FILE for one fact type, recovered from the scored read (the meters'
 *  provenance `detail` — the DB-backed surface). The extract endpoint is deliberately DB-free, so on
 *  re-entry it re-offers the ORIGINAL candidate — the panel visibly "reverted" a saved purity to the
 *  stale LLM rec even though the meter was correct. Presence of the object = a ratified fact exists;
 *  each field is best-effort (a fact ratified before the detail threading carries none — the tag still
 *  renders, the inputs fall back to the candidate). */
export interface OnFileFact {
  mix_pct?: number;
  segment_label?: string;
  shares?: number;
  cash_usd?: number;
  quarterly_burn_usd?: number;
  note?: string;
}
export type OnFileMap = Partial<Record<string, OnFileFact>>;

const dnum = (d: Record<string, unknown> | undefined, k: string): number | undefined =>
  typeof d?.[k] === "number" ? (d[k] as number) : undefined;
const dstr = (d: Record<string, unknown> | undefined, k: string): string | undefined =>
  typeof d?.[k] === "string" ? (d[k] as string) : undefined;

/** Build the per-fact-type on-file map from a scored member. Purity/runway ride their single fact
 *  provenance; shares is the market-cap entry that is neither the price leg nor the awaiting-note
 *  (the same predicate as memberHasFundamentals — non-operator provenance never counts as on file). */
export function onFileValues(m: {
  purity: ScoredFigureOut;
  runway: ScoredFigureOut;
  market_cap: ScoredFigureOut;
}): OnFileMap {
  const map: OnFileMap = {};
  const pu = m.purity.provenance[0];
  if (pu) {
    map.revenue_mix = {
      mix_pct: m.purity.value ?? dnum(pu.detail, "mix_pct"),
      segment_label: dstr(pu.detail, "segment_label"),
      note: dstr(pu.detail, "note"),
    };
  }
  const sh = m.market_cap.provenance.find((p) => p.source !== "price" && p.source !== "computed");
  if (sh) {
    map.shares_outstanding = {
      shares: dnum(sh.detail, "shares"),
      note: dstr(sh.detail, "note"),
    };
  }
  const cb = m.runway.provenance[0];
  if (cb) {
    map.cash_burn = {
      cash_usd: dnum(cb.detail, "cash_usd"),
      quarterly_burn_usd: dnum(cb.detail, "quarterly_burn_usd"),
      note: dstr(cb.detail, "note"),
    };
  }
  return map;
}

/** The as-of (cover) date of the ratified share count behind the market cap — threaded on the market-cap
 *  shares provenance (`shares_asof`). Undefined when no shares fact is on file. */
export function sharesAsof(m: { market_cap: ScoredFigureOut }): string | undefined {
  const sh = m.market_cap.provenance.find((p) => p.source !== "price" && p.source !== "computed");
  return sh ? dstr(sh.detail, "shares_asof") : undefined;
}

/** The source of the share count behind the market cap (`annual-cover` for an annual foreign filer's cover count,
 *  else a 10-Q/10-K cover), off the same shares provenance entry as `sharesAsof`. Undefined with no shares on file. */
export function sharesSource(m: { market_cap: ScoredFigureOut }): string | undefined {
  const sh = m.market_cap.provenance.find((p) => p.source !== "price" && p.source !== "computed");
  return sh?.source;
}

/** The source an annual foreign filer's cover count carries (the shared read's `annual-cover`). */
const ANNUAL_COVER = "annual-cover";
/** How old an annual figure may be before it is "old" like any count: the SAME cap as the machine writer's
 *  `ExtractorConfig.annual_shares_auto_max_age_days` (backend), so the badge and the auto-apply agree. */
const ANNUAL_MAX_AGE_DAYS = 400;
const DAY_MS = 1000 * 60 * 60 * 24;

/** A STALE-SHARES warning: the rounded age (in months) of the share count's cover date IFF it is more than
 *  ~6 months before the as-of, else null. Why it exists (the ENDV finding): a count faithfully reproduces whatever
 *  the latest filing's cover says — even a 2.5-year-old one for a delinquent filer — with no age signal, yielding a
 *  plausible-but-WRONG market cap on a name the operator doesn't know. Honest loudness (#7): returns null for a
 *  current count (the common case) — the flag lights ONLY for the rare stale one. Threshold ~6 months = ≥2 missed
 *  quarterly filings; a company filing 10-Qs on schedule never trips it.
 *
 *  An ANNUAL figure (a 20-F/40-F cover, source `annual-cover`) is dated at the fiscal year end, so it is always
 *  months old and is not stale: it is quiet until it passes its 400-day cap (V2 W5e); its date rides the hover
 *  (`annualSharesTitle`). Display-only; touches no signal. */
export function staleSharesMonths(
  sharesAsofDate: string | undefined,
  asof: string,
  source?: string,
): number | null {
  if (!sharesAsofDate) return null;
  const cover = Date.parse(sharesAsofDate);
  const at = Date.parse(asof);
  if (Number.isNaN(cover) || Number.isNaN(at)) return null;
  if (source === ANNUAL_COVER && (at - cover) / DAY_MS <= ANNUAL_MAX_AGE_DAYS) return null;
  const months = (at - cover) / (DAY_MS * 30.44);
  return months > 6 ? Math.round(months) : null;
}

/** The hover for an annual-figure count inside its cap ("annual figure, as of Mar 31, 2026"): where its date lives
 *  now that it carries no badge. Null for any other count, or an annual one past the cap (the badge speaks then). */
export function annualSharesTitle(m: { market_cap: ScoredFigureOut }, asof: string): string | null {
  const when = sharesAsof(m);
  if (sharesSource(m) !== ANNUAL_COVER || !when || staleSharesMonths(when, asof, ANNUAL_COVER) != null) return null;
  const t = Date.parse(when);
  if (Number.isNaN(t)) return null;
  const day = new Date(t).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" });
  return `annual figure, as of ${day}`;
}

/** Market cap (a figure, not a meter) → "$8.0B" / "$600M"; "—" when either price or shares is missing
 *  (null value), never a fake "$0". */
export function formatMarketCap(value: number | null | undefined): string {
  if (value == null) return "—";
  if (value >= 1e12) return `$${(value / 1e12).toFixed(1)}T`;
  if (value >= 1e9) return `$${(value / 1e9).toFixed(1)}B`;
  if (value >= 1e6) return `$${Math.round(value / 1e6)}M`;
  return `$${Math.round(value).toLocaleString()}`;
}

/** The `fund` sleeve's latest close (ETF Sleeve, Slice 1) — read off the market-cap figure's PRICE
 *  provenance. A fund carries a price but NO shares fact, so `_market_cap` (scoring.py) returns value=null
 *  with a price-source provenance whose `detail.close` is the last as-of bar. "—" until a price bar is
 *  ingested. Display-only: price is CONTEXT, never a signal (#4/#6). */
export function sleevePriceLabel(m: { market_cap: ScoredFigureOut }): string {
  const priceProv = m.market_cap.provenance.find((p) => p.source === "price");
  const close = priceProv ? dnum(priceProv.detail, "close") : undefined;
  return close == null ? "—" : `$${close.toFixed(2)}`;
}

/** The "behind the scores" value headline for a meter — the real computed figure, honestly. A null
 *  value is meter-specific: runway null = cash-generative (top pip, no months figure); dilution null
 *  = why no overhang is measured (`dilutionRead`; "no dilution data" is never "no overhang"). Market cap with ONE input on file says which half is missing — a bare "—"
 *  over a ratified shares fact read as "the confirm did nothing" (the gate-3 finding). */
export function meterValueLabel(meter: string, figure: ScoredFigureOut): string {
  const v = figure.value;
  switch (meter) {
    case "purity":
      return v == null ? "—" : `${v}%`;
    case "runway":
      // a company a runway means nothing for (V2 C1): a plain "n/a", the sentence on hover
      if (runwayNotApplicable(figure) != null) return "n/a";
      // missing cash/burn data (no pips scored): honest "—", never "cash-generative last quarter"
      if (figure.pips == null) return "—";
      // the runway is cash over LAST QUARTER'S burn (V2 extractor correctness PR 3): said on the label
      return v == null ? "cash-generative last quarter" : `${v} mo at last quarter's pace`;
    case "catalysts":
      return `${v ?? 0} live`;
    case "dilution": {
      if (v != null) return `${v}% overhang`;
      const read = dilutionRead(figure);
      return DILUTION_READ_LABEL[read?.status ?? "no_data"];
    }
    case "market cap": {
      if (v == null && figure.provenance.length > 0) {
        // the ADS-ratio withheld state (spec §10): BOTH inputs are on file but the ordinary-per-ADS
        // ratio couldn't be read — the cap is withheld, not missing; say which nothing this is.
        if (figure.provenance.some((p) => p.ref === "market-cap:ads-ratio-unread"))
          return "ADS ratio unread · cap withheld";
        // the steward withheld the share count (the Stale companies tab): no count and no cap, said as such
        if (figure.provenance.some((p) => p.ref === "market-cap:share-count-withheld"))
          return "share count withheld";
        const hasPrice = figure.provenance.some((p) => p.source === "price");
        const hasShares = figure.provenance.some(
          (p) => p.source !== "price" && p.source !== "computed",
        );
        if (hasShares && !hasPrice) return "shares on file · needs price";
        if (hasPrice && !hasShares) return "price on file · needs shares";
      }
      return formatMarketCap(v);
    }
    default:
      return v == null ? "—" : `${v}`;
  }
}

const SOURCE_LABEL: Record<string, string> = {
  "10-k-segment": "rev segment (10-K)",
  "10-k-business-description": "rev mix (10-K)",
  "10-q": "cash/burn (10-Q)",
  "10-q-cover": "shares (10-Q cover)",
  "10-k-cover": "shares (10-K cover)",
  "annual-cover": "shares (20-F/40-F cover)",
  "annual-statements": "cash/burn (20-F/40-F statements)",
  "10-k": "10-K",
  "8-k": "8-K",
  form4: "Form 4",
  doe_usaspending: "DOE award",
  xbrl: "XBRL",
  price: "price",
};

function sourceLabel(source: string): string {
  return SOURCE_LABEL[source] ?? source;
}

/** A provenance chip: a short, sourced pointer "behind the scores". Clickable to its source when
 *  resolvable — the wire's `url` (filing sources with a known issuer CIK) OR a `ref` that is itself a
 *  full EDGAR/award URL (the seed stores full filing URLs in `ref`). Price/computed refs stay plain.
 *  The full ref always rides the `title`. */
export interface ProvChip {
  text: string;
  url: string | null;
  title: string;
}

export function provChip(p: ProvenanceOut): ProvChip {
  if (p.source === "price") {
    const date = p.ref.startsWith("price:") ? p.ref.slice("price:".length) : p.ref;
    return { text: `price · ${date}`, url: p.url ?? null, title: p.ref };
  }
  const url = p.url ?? safeHttpUrl(p.ref);
  return { text: sourceLabel(p.source), url, title: p.ref };
}

/** The "why" note behind a figure (the payoff: e.g. the recurring-vs-one-time burn composition, the
 *  cash-runway basis) — surfaced as a readable line, never crammed into a chip. */
export function provNotes(provenance: ProvenanceOut[]): string[] {
  const notes: string[] = [];
  for (const p of provenance) {
    const note = p.detail?.note;
    if (typeof note === "string" && note && !notes.includes(note)) notes.push(note);
  }
  return notes;
}

/** An amount in short words, sign dropped, in the value's own currency symbol: "$17.1M", "CN¥1.5B", "$710.0K" (the
 *  backend's ``domain.burn_pace.money`` rule: a figure that rounds up to the next unit moves to it). Never converted. */
export function shortMoney(n: number, sym = "$"): string {
  const a = Math.abs(n);
  for (const [size, suffix] of [
    [1e9, "B"],
    [1e6, "M"],
    [1e3, "K"],
  ] as const) {
    if (Math.round((a / size) * 10) / 10 >= 1) return `${sym}${(a / size).toFixed(1)}${suffix}`;
  }
  return `${sym}${Math.round(a)}`;
}

/** The symbol the runway's figures are printed in: the stored currency the scored read threads on the runway
 *  provenance's detail, and its source ("?" only for an annual-statements value with none; `components/currency`). */
function runwaySymbol(figure: ScoredFigureOut): string {
  const p = figure.provenance[0];
  return cashSymbol(storedCurrency({ currency: dstr(p?.detail, "currency"), source: p?.source }));
}

/** The runway's figures in words, in the value's own currency (GAP 3 of the extractor correctness follow-up): the
 *  cash, the short-term investment part inside it when one is stored, and last quarter's burn — "Cash CN¥1.2B, of
 *  which short-term investments CN¥300.0M; burn CN¥50.0M last quarter". Quiet context, never a badge. `null` when the
 *  runway carries no cash figure. */
export function runwayCashWords(figure: ScoredFigureOut): string | null {
  const d = figure.provenance[0]?.detail;
  const cash = dnum(d, "cash_usd");
  if (cash == null) return null;
  const sym = runwaySymbol(figure);
  const part = dnum(d, "investments_usd");
  const burn = dnum(d, "quarterly_burn_usd");
  let out = `Cash ${shortMoney(cash, sym)}`;
  if (part != null) out += `, of which short-term investments ${shortMoney(part, sym)}`;
  if (burn != null)
    out += burn > 0 ? `; burn ${shortMoney(burn, sym)} last quarter` : `; cash-generative last quarter`;
  return out;
}

/** The runway's year-to-date pace in words (V2 extractor correctness PR 3; operator decision D3), read off the runway
 *  provenance's detail (the scored read derives it from the stored pace): the pace line, always quiet, in the value's
 *  own currency, and the caveat sentence ONLY when last quarter is far off that pace (honest loudness: the minority).
 *  `null` when the value carries no year-to-date pace (a first fiscal quarter, an annual or hand-entered value): the
 *  runway then stands alone. */
export function runwayPaceWords(figure: ScoredFigureOut): { ytd: string; caveat: string | null } | null {
  const d = figure.provenance[0]?.detail;
  const pace = dnum(d, "ytd_quarterly_burn_usd");
  if (pace == null) return null;
  const sym = runwaySymbol(figure);
  const months = dnum(d, "ytd_runway_months");
  const ytd =
    pace > 0
      ? `Year-to-date pace: ${shortMoney(pace, sym)} burn a quarter${months != null ? `, ${months} mo of runway` : ""}`
      : `Year-to-date pace: cash-generative, ${shortMoney(pace, sym)} a quarter`;
  return { ytd, caveat: dstr(d, "pace_caveat") ?? null };
}

/** Why a dilution overhang is not shown (`signals.dilution_clock.OverhangStatus` less `measured`). `no_data` is
 *  unknown, never "no overhang". */
export type DilutionRead = "no_data" | "none_live" | "unmeasured";

/** The scored read's dilution entry when no overhang is measured: `dilution:<status>` (`workbench.scoring`). */
export const DILUTION_READ_REF = "dilution:";

/** In the meter, in place of its "—". */
export const DILUTION_READ_SHORT: Record<DilutionRead, string> = {
  no_data: "no data",
  none_live: "none live",
  unmeasured: "not measured",
};

/** The value label beside a blank dilution meter or overhang cell. */
export const DILUTION_READ_LABEL: Record<DilutionRead, string> = {
  no_data: "no dilution data",
  none_live: "no live convertible notes",
  unmeasured: "overhang not measured",
};

/** The hover, where the read carries no sentence of its own (the backend's `DILUTION_READ_WORDS` say the same). */
export const DILUTION_READ_WORDS: Record<DilutionRead, string> = {
  no_data:
    "No dilution data: no convertible-note terms are on file for this company, so its overhang is unknown, not zero.",
  none_live: "No live convertible notes: every note on file has matured.",
  unmeasured:
    "Overhang not measured: live convertible notes are on file, but no share count or conversion figure to measure them against.",
};

/** Why a dilution figure has no overhang, with its sentence, from the scored read; `null` when one is measured. */
export function dilutionRead(figure: ScoredFigureOut): { status: DilutionRead; words: string } | null {
  const p = figure.provenance.find((x) => x.source === "computed" && x.ref.startsWith(DILUTION_READ_REF));
  if (!p) return null;
  const status = p.ref.slice(DILUTION_READ_REF.length);
  if (!(status in DILUTION_READ_SHORT)) return null;
  const s = status as DilutionRead;
  return { status: s, words: dstr(p.detail, "note") ?? DILUTION_READ_WORDS[s] };
}

/** A Build Studio candidate's overhang: the figure, or why there is none in short words with its sentence on hover;
 *  a bare "—" only when the candidate was not scored. */
export function overhangText(
  pct: number | null | undefined,
  read: DilutionRead | null | undefined,
  long = false,
): { text: string; title?: string } {
  if (pct != null) return { text: `${pct.toFixed(1)}%` };
  if (!read) return { text: "—" };
  return {
    text: (long ? DILUTION_READ_LABEL : DILUTION_READ_SHORT)[read],
    title: DILUTION_READ_WORDS[read],
  };
}

/** The scored read's provenance ref for a company a runway means nothing for (V2 C1: a bank, insurer, broker,
 *  exchange, asset manager, lender or fund trust; the backend's one rule, `securities.business_type.runway_applies`). */
export const RUNWAY_NOT_APPLICABLE_REF = "runway:not-applicable";

/** The sentence when a runway does not apply to this company (from the scored read's provenance), else `null`. Quiet
 *  words, never a warning: it is true of a small minority and asks nothing of the user. */
export function runwayNotApplicable(figure: ScoredFigureOut): string | null {
  const p = figure.provenance.find((x) => x.ref === RUNWAY_NOT_APPLICABLE_REF);
  return p ? (dstr(p.detail, "note") ?? "Runway does not apply to this kind of company.") : null;
}

/** The runway meter's hover on the scored row: the runway at last quarter's pace, then the year-to-date pace when
 *  the value carries one; the sentence when a runway does not apply. Undefined when there is no runway reading (the
 *  "—" meter keeps its own "no data"). */
export function runwayTitle(figure: ScoredFigureOut): string | undefined {
  const na = runwayNotApplicable(figure);
  if (na != null) return na;
  if (figure.pips == null) return undefined;
  const head = `Runway ${meterValueLabel("runway", figure)}`;
  const pace = runwayPaceWords(figure);
  return pace ? `${head}. ${pace.ytd}` : head;
}
