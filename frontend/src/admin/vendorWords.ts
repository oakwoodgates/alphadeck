// Massive.com's reference for a share count, in words (docs/VENDOR_SHARE_CHECK.md, "Where it shows"). Steward
// evidence only: these lines never say which side is right, and nothing is decided by them. Pure. Quiet by
// construction: the one loud thing is `gapBadge`, and only a count shown that DIFFERS has one (WB#3).
//
// NO NUMBER IS LABELED AS SOMETHING IT IS NOT. The page shows a share count as filed (ordinary shares, on the
// filing's own share basis). The comparison divides it by the ordinary shares per ADS and by the listed splits
// since, so the number compared can differ from the number on the page. Whenever either factor applied, one line
// shows the count as stored, each factor and the result, and every later statement says "Converted". A count in
// parentheses after "the value shown today" is always the count as the page shows it. A share count is never
// rounded. Massive.com's type code is shown as it is, never paraphrased (the price-feed screen's rule).

import type { VendorComparisonOut, VendorFilingSearchOut, VendorShareCheckOut } from "../api/hooks";

/** The fold's title on every share-count row that has a reading. */
export const VENDOR_EVIDENCE_PART = "Massive.com's reference";

const NO_DATE = "Massive.com gives no date for its count, so it may be older or newer than ours.";

/** A count as it is, with separators: whole counts exactly; a count scaled by a split or an ADS ratio keeps its
 *  fraction (to four places), never rounded to a whole share. */
export const fmtCount = (n: number): string => n.toLocaleString("en-US", { maximumFractionDigits: 4 });

/** The size of a gap, no sign: one decimal ("21.7%"), and more only when one would make the statement false. A
 *  gap that exists never prints as "0.0%", and with `over` (the threshold a differing gap is past) it never prints
 *  as the threshold or less: 1.04 past a threshold of 1 is "1.04%", not "1.0%". */
export function fmtGap(pct: number, over = 0): string {
  const size = Math.abs(pct);
  if (size === 0) return "0.0%";
  for (let places = 1; places <= 8; places++) {
    const text = size.toFixed(places);
    if (Number(text) > over || (size <= over && Number(text) > 0)) return `${text}%`;
  }
  return `${size}%`;
}

const sentence = (reason: string | null | undefined): string => (reason ?? "no reason given").replace(/\.+$/, "");

const typeWords = (v: VendorShareCheckOut): string =>
  [v.type, v.active == null ? null : v.active ? "active" : "inactive"].filter(Boolean).join(", ");

/** Massive.com's type codes for a depositary receipt (ADRC, ADRP, ADRR, ADRW): its count is in ADS units. */
const isAdrType = (type: string | null | undefined): boolean => /^ADR/i.test(type ?? "");

const compared = (c: VendorComparisonOut): boolean =>
  (c.outcome === "agrees" || c.outcome === "differs") && c.gap_pct != null && c.stored_in_vendor_units != null;

const splitOf = (c: VendorComparisonOut): number | null =>
  c.split_factor != null && c.split_factor !== 1 ? c.split_factor : null;

/** Whether the count compared is not the count as stored: an ADS ratio or a listed split was applied. */
export const converted = (c: VendorComparisonOut): boolean =>
  compared(c) && (c.shares_per_ads != null || splitOf(c) != null);

/** The ordinary shares per ADS when a comparison applied one (so the vendor's count is in ADS units), else null. */
const perAds = (v: VendorShareCheckOut): number | null => v.shown.shares_per_ads ?? v.candidate?.shares_per_ads ?? null;

/** What Massive.com says, one line: its count with the symbol and day read, or that it lists no count or no ticker.
 *  The count is called "shares" only when that is known: an ADR whose ratio was not applied says it may be in ADS
 *  units. */
export function readingWords(v: VendorShareCheckOut): string {
  if (!v.listed) return `${v.vendor} lists no ticker ${v.symbol} · read ${v.read_on}`;
  const type = typeWords(v);
  if (v.weighted_shares == null) {
    return `${v.vendor} lists ${v.symbol}${type ? ` (${type})` : ""} with no share count · read ${v.read_on}`;
  }
  const units =
    perAds(v) != null
      ? "in ADS units"
      : isAdrType(v.type)
        ? "(an ADR: this may be in ADS units, not shares)"
        : "shares";
  return [`${v.vendor}: ${fmtCount(v.weighted_shares)} ${units}`, `read ${v.read_on} as ${v.symbol}`, type]
    .filter(Boolean)
    .join(" · ");
}

type Who = "shown" | "candidate";
const NAME: Record<Who, string> = { shown: "the value shown today", candidate: "the candidate" };
const LABEL: Record<Who, string> = { shown: "Value shown today", candidate: "Candidate" };

/** The conversion, one line: the count as stored, each factor, the result. Only for a converted comparison.
 *  "Value shown today: 100,000,000 shares as filed. Multiplied by 10 for the splits listed since, that is
 *  1,000,000,000 on today's share basis." */
export function conversionWords(who: Who, c: VendorComparisonOut): string | null {
  if (!converted(c) || c.stored_shares == null || c.stored_in_vendor_units == null) return null;
  const ratio = c.shares_per_ads ?? null;
  const split = splitOf(c);
  const steps: string[] = [];
  if (split != null) {
    steps.push(
      split < 1
        ? `multiplied by ${fmtCount(1 / split)} for the splits listed since`
        : `divided by ${fmtCount(split)} for the splits listed since`,
    );
  }
  if (ratio != null) steps.push(`divided by ${fmtCount(ratio)} shares per ADS`);
  const how = steps.join(" and ");
  const units = [ratio != null ? "in ADS units" : null, split != null ? "on today's share basis" : null]
    .filter(Boolean)
    .join(" ");
  return (
    `${LABEL[who]}: ${fmtCount(c.stored_shares)} ${ratio != null ? "ordinary shares" : "shares"}` +
    `${split != null ? " as filed" : ""}. ${how.charAt(0).toUpperCase()}${how.slice(1)}, that is ` +
    `${fmtCount(c.stored_in_vendor_units)} ${units}.`
  );
}

/** One comparison's lines. `alone` = no candidate waits, so the value shown gets the short "Stored value is N
 *  higher" form. Returns the lines and whether it differs. */
function comparisonWords(
  who: Who,
  c: VendorComparisonOut,
  v: VendorShareCheckOut,
  alone: boolean,
): { lines: string[]; differs: boolean } {
  const count = v.weighted_shares as number;
  if (c.outcome === "not_comparable") {
    return { lines: [`${who === "candidate" ? "Candidate not compared" : "Not compared"}: ${sentence(c.reason)}.`], differs: false };
  }
  if (!compared(c)) return { lines: [], differs: false };
  const stored = c.stored_in_vendor_units as number;
  const gap = c.gap_pct as number;
  const conv = conversionWords(who, c);
  const lines = conv ? [conv] : [];
  if (c.outcome === "agrees") {
    if (conv) {
      lines.push(
        gap === 0
          ? `Converted, ${NAME[who]} equals Massive.com's count.`
          : `Converted, ${NAME[who]} is within ${v.threshold_pct}% of Massive.com's count.`,
      );
    } else lines.push(gap === 0 ? `Equals ${NAME[who]}.` : `Within ${v.threshold_pct}% of ${NAME[who]}.`);
    return { lines, differs: false };
  }
  const size = fmtGap(gap, v.threshold_pct);
  if (conv) {
    const by = fmtCount(Math.abs(stored - count));
    lines.push(
      `Converted, ${NAME[who]} is ${by} ${stored > count ? "higher" : "lower"} than Massive.com's count (${size}).`,
    );
  } else if (who === "shown" && alone) {
    lines.push(`Stored value is ${fmtCount(Math.abs(stored - count))} ${stored > count ? "higher" : "lower"}.`);
  } else if (who === "shown") {
    // no conversion: the count compared IS the count the page shows
    lines.push(`Differs from the value shown today (${fmtCount(c.stored_shares ?? stored)}) by ${size}.`);
  } else lines.push(`Differs from the candidate by ${size}.`);
  return { lines, differs: true };
}

/** The lines under the reading, each a full sentence: the vendor's count in ordinary shares for an ADS, the
 *  candidate, then the value shown. Agreement is quiet text here and nowhere else; a count that was not compared
 *  says why, never "agrees". */
export function comparisonLines(v: VendorShareCheckOut): string[] {
  const lines: string[] = [];
  const count = v.weighted_shares;
  if (!v.listed || count == null) return lines; // the reading line already says there is nothing to compare
  const ratio = perAds(v);
  if (ratio != null) {
    // the vendor's own count, converted the other way; with a split in play it is on today's basis, not the filing's
    const split = [v.shown, v.candidate].some((c) => c != null && c.shares_per_ads != null && splitOf(c) != null);
    lines.push(
      `At ${fmtCount(ratio)} shares per ADS that is ${fmtCount(count * ratio)} ordinary shares` +
        `${split ? " on today's share basis" : ""}.`,
    );
  }
  const cand = v.candidate ?? null;
  let differs = false;
  if (cand != null) {
    const got = comparisonWords("candidate", cand, v, false);
    lines.push(...got.lines);
    differs = got.differs;
  }
  // with a candidate waiting and no value shown, "no share count to compare" is the candidate line's story
  if (!(cand != null && v.shown.outcome === "not_comparable" && v.shown.kind === "no_stored_count")) {
    const got = comparisonWords("shown", v.shown, v, cand == null);
    lines.push(...got.lines);
    differs = differs || got.differs;
  }
  if (differs) lines.push(NO_DATE);
  return lines;
}

/** One filing the vendor's number appears in: "6-K filed 2026-09-16" and the document's link. */
export type FilingLink = { label: string; href: string | null; key: string };

/** The filing search, in words: one quiet line, and for a number that was found the filings it appears in.
 *  `more` is "and 3 more" when the search counted more documents than are listed. */
export type FilingSearchWords = { line: string; links: FilingLink[]; more: string | null };

/** Where the vendor's exact number appears in the company's own SEC filings (the stored EDGAR full-text search of
 *  the reading's count), or null when that count was never searched. It only ever says the number APPEARS in a
 *  filing: a hit proves the digits are there, not that they are a share count, so no line calls it one. */
export function filingSearchWords(v: VendorShareCheckOut): FilingSearchWords | null {
  const s: VendorFilingSearchOut | null | undefined = v.filing_search;
  if (!s) return null;
  if (s.status === "not_found") {
    return { line: `${v.vendor}'s number was not found in the company's SEC filings.`, links: [], more: null };
  }
  if (s.status === "not_searched") {
    return {
      line: `${v.vendor}'s number was not searched for in the company's SEC filings: ${sentence(s.reason)}.`,
      links: [],
      more: null,
    };
  }
  const hits = s.hits ?? [];
  const links = hits.map((h) => ({
    label: `${h.form ?? "A filing"}${h.filed ? ` filed ${h.filed}` : ""}`,
    href: h.url ?? null,
    key: `${h.accession}:${h.url ?? ""}`,
  }));
  const rest = (s.total_hits ?? 0) - links.length;
  return {
    line: `${v.vendor}'s number ${s.searched_text} appears in:`,
    links,
    more: rest > 0 ? `and ${fmtCount(rest)} more` : null,
  };
}

/** "21.7% above Massive.com" / "3.2% below Massive.com": only for a count shown that DIFFERS, else null. It is
 *  always about the VALUE SHOWN, never about a waiting candidate (`gapBadgeTitle` says so in full). */
export function gapBadge(v: VendorShareCheckOut | null | undefined): string | null {
  if (!v || v.shown.outcome !== "differs" || v.shown.gap_pct == null) return null;
  return `${fmtGap(v.shown.gap_pct, v.threshold_pct)} ${v.shown.gap_pct > 0 ? "above" : "below"} ${v.vendor}`;
}

/** The badge in full, for its tooltip and accessible name: whose gap it is, and that it was converted when it was. */
export function gapBadgeTitle(v: VendorShareCheckOut | null | undefined): string | null {
  if (!v || v.shown.outcome !== "differs" || v.shown.gap_pct == null) return null;
  const how = converted(v.shown) ? `, converted to ${v.vendor}'s units,` : "";
  const waits = v.candidate != null ? " This is not about the candidate that waits." : "";
  return (
    `The value shown today${how} is ${fmtGap(v.shown.gap_pct, v.threshold_pct)} ` +
    `${v.shown.gap_pct > 0 ? "above" : "below"} ${v.vendor}'s count.${waits}`
  );
}

const plural = (n: number, one: string, many: string) => (n === 1 ? one : many);

type Header = {
  shown?: number;
  agrees?: number;
  differs?: number;
  not_comparable?: number;
  no_vendor_count?: number;
  never_read?: number;
  oldest_read_on?: string | null;
  newest_read_on?: string | null;
};

/** No company with a count shown has a stored reading: nothing was checked, so nothing can be said to agree. */
export const neverRead = (h: Header): boolean => (h.shown ?? 0) - (h.never_read ?? 0) <= 0;

/** "1,600 never read, 12 with no Massive.com count, 18 not compared": the counts not checked, the empty ones left out. */
function uncheckedWords(h: Header): string {
  return [
    (h.never_read ?? 0) > 0 ? `${fmtCount(h.never_read ?? 0)} never read` : null,
    (h.no_vendor_count ?? 0) > 0 ? `${fmtCount(h.no_vendor_count ?? 0)} with no Massive.com count` : null,
    (h.not_comparable ?? 0) > 0 ? `${fmtCount(h.not_comparable ?? 0)} not compared` : null,
  ]
    .filter(Boolean)
    .join(", ");
}

/** The card's one sentence. It never says more than what was compared: with something differing, how many values
 *  Massive.com disagrees with; with nothing differing, how many counts were compared and found within the
 *  threshold and how many were not checked. "None differs" only when every count shown was compared. */
export function headlineWords(h: Header, total: number, threshold: number, vendor = "Massive.com"): string {
  if (total > 0) {
    return (
      `${fmtCount(total)} ${plural(total, "value", "values")} ${vendor} disagrees with — the stored share count ` +
      `differs by more than ${threshold}%`
    );
  }
  const shown = h.shown ?? 0;
  const agrees = h.agrees ?? 0;
  const unchecked = shown - agrees - (h.differs ?? 0);
  const counts = `${fmtCount(shown)} share ${plural(shown, "count", "counts")} shown`;
  if (unchecked <= 0) {
    return shown === 1
      ? `The 1 share count shown is within ${threshold}% of ${vendor}'s`
      : `None of the ${counts} differs from ${vendor} by more than ${threshold}%`;
  }
  const rest = `${fmtCount(unchecked)} ${plural(unchecked, "was", "were")} not checked (${uncheckedWords(h)})`;
  if (agrees <= 0) return `None of the ${counts} could be compared with ${vendor}: ${rest}`;
  return (
    `${fmtCount(agrees)} of the ${counts} ${plural(agrees, "was", "were")} compared and ` +
    `${plural(agrees, "is", "are")} within ${threshold}% of ${vendor}'s; ${rest}`
  );
}

/** What the card rests on, quiet: every company with a count shown, by outcome, and the span of the read days. */
export function headerWords(h: Header): string {
  const n = (x: number | undefined) => fmtCount(x ?? 0);
  const days =
    h.oldest_read_on && h.newest_read_on
      ? h.oldest_read_on === h.newest_read_on
        ? `read ${h.newest_read_on}`
        : `read ${h.oldest_read_on} to ${h.newest_read_on}`
      : null;
  return [
    `${n(h.shown)} share ${plural(h.shown ?? 0, "count", "counts")} shown`,
    `${n(h.agrees)} ${plural(h.agrees ?? 0, "agrees", "agree")}`,
    `${n(h.differs)} ${plural(h.differs ?? 0, "differs", "differ")}`,
    `${n(h.not_comparable)} not compared`,
    `${n(h.no_vendor_count)} with no Massive.com count`,
    `${n(h.never_read)} never read`,
    days,
  ]
    .filter(Boolean)
    .join(" · ");
}
