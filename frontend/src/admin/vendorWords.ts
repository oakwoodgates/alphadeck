// Massive.com's reference for a share count, in words (docs/VENDOR_SHARE_CHECK.md, "Where it shows"). Steward
// evidence only: these lines never say which side is right, and nothing is decided by them. Pure. Quiet by
// construction: the one loud thing is `gapBadge`, and only a count that DIFFERS has one (WB#3). A share count is
// never rounded; a percentage shows one decimal. Massive.com's type code is shown as it is, never paraphrased (the
// price-feed screen's rule).

import type { VendorComparisonOut, VendorShareCheckOut } from "../api/hooks";

/** The fold's title on every share-count row that has a reading. */
export const VENDOR_EVIDENCE_PART = "Massive.com's reference";

const NO_DATE = "Massive.com gives no date for its count, so it may be older or newer than ours.";

/** A count as it is, with separators: whole counts exactly; a count scaled by a split or an ADS ratio keeps its
 *  fraction (to four places), never rounded to a whole share. */
export const fmtCount = (n: number): string => n.toLocaleString("en-US", { maximumFractionDigits: 4 });

/** "21.7%": the size of a gap, one decimal, no sign. */
export const fmtGap = (pct: number): string => `${Math.abs(pct).toFixed(1)}%`;

const sentence = (reason: string | null | undefined): string => (reason ?? "no reason given").replace(/\.+$/, "");

const typeWords = (v: VendorShareCheckOut): string =>
  [v.type, v.active == null ? null : v.active ? "active" : "inactive"].filter(Boolean).join(", ");

const compared = (c: VendorComparisonOut): boolean =>
  (c.outcome === "agrees" || c.outcome === "differs") && c.gap_pct != null;

/** The ordinary shares per ADS when the vendor's count is in ADS units (either comparison says so), else null. */
const perAds = (v: VendorShareCheckOut): number | null => v.shown.shares_per_ads ?? v.candidate?.shares_per_ads ?? null;

/** What Massive.com says, one line: its count with the symbol and day read, or that it lists no count or no ticker. */
export function readingWords(v: VendorShareCheckOut): string {
  if (!v.listed) return `${v.vendor} lists no ticker ${v.symbol} · read ${v.read_on}`;
  const type = typeWords(v);
  if (v.weighted_shares == null) {
    return `${v.vendor} lists ${v.symbol}${type ? ` (${type})` : ""} with no share count · read ${v.read_on}`;
  }
  const units = perAds(v) != null ? "in ADS units" : "shares";
  return [`${v.vendor}: ${fmtCount(v.weighted_shares)} ${units}`, `read ${v.read_on} as ${v.symbol}`, type]
    .filter(Boolean)
    .join(" · ");
}

/** How one count stands against the vendor's: "Equals", "Within 1% of" (it agrees) or null (it does not). */
function agreesWords(c: VendorComparisonOut, threshold: number, what: string): string {
  return c.gap_pct === 0 ? `Equals ${what}.` : `Within ${threshold}% of ${what}.`;
}

/** The lines under the reading, each a full sentence: the ADS conversion, the candidate, then the value shown.
 *  Agreement is quiet text here and nowhere else; a count that was not compared says why, never "agrees". */
export function comparisonLines(v: VendorShareCheckOut): string[] {
  const lines: string[] = [];
  const count = v.weighted_shares;
  if (!v.listed || count == null) return lines; // the reading line already says there is nothing to compare
  const ratio = perAds(v);
  if (ratio != null) {
    lines.push(`At ${fmtCount(ratio)} shares per ADS that is ${fmtCount(count * ratio)} ordinary shares.`);
  }
  const cand = v.candidate ?? null;
  const shown = v.shown;
  let differs = false;
  if (cand != null) {
    if (cand.outcome === "agrees") lines.push(agreesWords(cand, v.threshold_pct, "the candidate"));
    else if (compared(cand)) {
      differs = true;
      lines.push(`Differs from the candidate by ${fmtGap(cand.gap_pct as number)}.`);
    } else if (cand.outcome === "not_comparable") lines.push(`Candidate not compared: ${sentence(cand.reason)}.`);
  }
  if (shown.outcome === "agrees") lines.push(agreesWords(shown, v.threshold_pct, "the value shown today"));
  else if (compared(shown) && shown.stored_in_vendor_units != null) {
    differs = true;
    const stored = shown.stored_in_vendor_units;
    if (cand != null) {
      lines.push(`Differs from the value shown today (${fmtCount(stored)}) by ${fmtGap(shown.gap_pct as number)}.`);
    } else {
      const by = fmtCount(Math.abs(stored - count));
      const units = shown.shares_per_ads != null ? ", in ADS units," : "";
      lines.push(`Stored value${units} is ${by} ${stored > count ? "higher" : "lower"}.`);
    }
  } else if (shown.outcome === "not_comparable" && !(cand != null && shown.kind === "no_stored_count")) {
    // with a candidate waiting and no value shown, "no share count to compare" is the candidate line's story
    lines.push(`Not compared: ${sentence(shown.reason)}.`);
  }
  if (differs) lines.push(NO_DATE);
  return lines;
}

/** "21.7% above Massive.com" / "3.2% below Massive.com": only for a count shown that DIFFERS, else null. */
export function gapBadge(v: VendorShareCheckOut | null | undefined): string | null {
  if (!v || v.shown.outcome !== "differs" || v.shown.gap_pct == null) return null;
  return `${fmtGap(v.shown.gap_pct)} ${v.shown.gap_pct > 0 ? "above" : "below"} ${v.vendor}`;
}

const plural = (n: number, one: string, many: string) => (n === 1 ? one : many);

/** The card's one sentence: how many values the vendor disagrees with, and by what rule. */
export function disagreesWords(total: number, threshold: number, vendor = "Massive.com"): string {
  return (
    `${fmtCount(total)} ${plural(total, "value", "values")} ${vendor} disagrees with — the stored share count ` +
    `differs by more than ${threshold}%`
  );
}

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
