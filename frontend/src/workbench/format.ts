// Display helpers shared across screens: turn the wire figures into the chips and labels the user reads.
// All values are DATA-DERIVED (the scoring engine, Slice 3); nothing here invents a number.

import { apiErrorText } from "../api/errorText";
import type { ContextRole, ScoredFigureOut } from "../api/hooks";
import { cashSymbol, storedCurrency } from "../components/currency";

// the business-type label lives in the shared util/format; re-exported here beside the other display helpers.
export { businessTypeLabel } from "../util/format";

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

/** Compose the origin string with the foreign-filer tell for the identity cell: a §16-exempt foreign filer
 *  (`form` set) reads "{origin} · {form} · no Form 4" — or "{form} · no Form 4" when the origin is unknown; a
 *  domestic / unknown filer (`form` null) reads its origin UNCHANGED (possibly null → the cell abstains). The
 *  one-line who-and-why; display-only, never a call input. Passing a null origin yields the bare
 *  "{form} · no Form 4". */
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
 *  sit (the CompanyDrawer Indicators + the CallCard sub-note). Display-only. */
export const insiderNaLabel = (form: string | null | undefined): string => {
  const f = (form ?? "").trim() || "foreign form";
  return `N/A — foreign filer (${f}), no Form 4 (§16-exempt)`;
};

/** A human message from a thrown API error (FastAPI `{detail}`: its sentence, or the first message of a validation
 *  list naming its field); a safe fallback otherwise. */
export function errText(e: unknown): string {
  return apiErrorText(e) ?? "the request was rejected";
}

const dnum = (d: Record<string, unknown> | undefined, k: string): number | undefined =>
  typeof d?.[k] === "number" ? (d[k] as number) : undefined;
const dstr = (d: Record<string, unknown> | undefined, k: string): string | undefined =>
  typeof d?.[k] === "string" ? (d[k] as string) : undefined;

/** Market cap (a figure, not a meter) → "$8.0B" / "$600M"; "—" when either price or shares is missing
 *  (null value), never a fake "$0". */
/** Why a market cap is blank or held back, as the owner (`platform_values.market_cap`) says it: its gap key, the
 *  reason in plain words, and whether the platform holds a number back (`withheld`) or lacks an input. */
export interface CapGap {
  gap: string;
  note: string | null;
  withheld: boolean;
}

// the gaps where an input is missing: the cap is unknown. Every other gap holds a number back: withheld
const CAP_UNKNOWN_GAPS = new Set(["no_price", "no_shares"]);

/** A `CapGap` from a wire gap key and note, or null when there is none (the cap is stated). */
export function capGap(gap: string | null | undefined, note: string | null | undefined): CapGap | null {
  if (!gap) return null;
  return { gap, note: note ?? null, withheld: !CAP_UNKNOWN_GAPS.has(gap) };
}

/** The `CapGap` of a scored market-cap figure: its why-no-figure entry carries the gap under `detail.gap`. A
 *  withheld cap's `value` is null, so the sort puts it with the blank caps; a screen reads this before the value. */
export function scoredCapGap(figure: ScoredFigureOut | null | undefined): CapGap | null {
  for (const p of figure?.provenance ?? []) {
    const gap = p.detail?.gap;
    if (typeof gap === "string") {
      const note = p.detail?.note;
      return capGap(gap, typeof note === "string" ? note : null);
    }
  }
  return null;
}

/** The market cap as text, or "withheld" when the owner holds it back (the reason rides the caller's hover). */
export function capText(value: number | null | undefined, gap: CapGap | null): string {
  if (gap?.withheld) return "withheld";
  return formatMarketCap(gap ? null : value);
}

export function formatMarketCap(value: number | null | undefined): string {
  if (value == null) return "—";
  if (value >= 1e12) return `$${(value / 1e12).toFixed(1)}T`;
  if (value >= 1e9) return `$${(value / 1e9).toFixed(1)}B`;
  if (value >= 1e6) return `$${Math.round(value / 1e6)}M`;
  return `$${Math.round(value).toLocaleString()}`;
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
      const held = scoredCapGap(figure);
      if (held?.withheld && v != null) return "cap withheld";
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
        if (held?.withheld) return "cap withheld";
      }
      return formatMarketCap(v);
    }
    default:
      return v == null ? "—" : `${v}`;
  }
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
