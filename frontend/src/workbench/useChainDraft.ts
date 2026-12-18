import type { Segment } from "../api/hooks";

// The value-chain link labels every screen shares.

// The reconciler's catch-all segment (backend `_DISCOVERED_LABEL`): names discovered but not arranged into a
// real value-chain link.
export const DISCOVERED = "Discovered";

// THE THREE SILENT LINKS — Context, ETFs and Bench. Every thesis carries all three, ALWAYS the LAST three
// links in that order, fixed: they can't be renamed, deleted or reordered, and a company in any of them is
// on the card and visible but NEVER counts toward the call (the backend removes those rows at the call seam —
// nothing here computes anything about the call). `Discovered` is deliberately NOT pinned. A company is silent
// XOR voting. Only the user puts a name in a silent link — the drafter never does. ETFs is the FUNDS link: it
// holds funds (a member whose master row is instrument_kind 'etf') and only funds.
// Defined ONCE here; `withSilentLinks` MIRRORS the backend's `domain.thesis.with_silent_links`. Naming: never
// "watch" — `CallCard.watch_members` already means the confirmation-only members.
export const CONTEXT = "Context";
export const ETFS = "ETFs";
export const BENCH = "Bench";
export const SILENT_LINKS = [CONTEXT, ETFS, BENCH] as const;
export type SilentLink = (typeof SILENT_LINKS)[number];
/** The fixed descriptors, verbatim (operator-approved copy). */
export const SILENT_DESCRIPTORS: Record<SilentLink, string> = {
  [CONTEXT]:
    "Watched for context: buyers, counter-case names, giants where the theme is a slice. Never counts toward the call.",
  [ETFS]: "Funds that track the theme: watched for price and fund flow. Never counts toward the call.",
  [BENCH]: "Speculative names: pivots, distressed or thinly traded. Never counts toward the call.",
};

/** EXACT match — is this segment label one of the three silent links? (Accepts a member's nullable
 *  `segment` so call sites can pass it straight in.) */
export const isSilentLink = (label: string | null | undefined): label is SilentLink =>
  label === CONTEXT || label === ETFS || label === BENCH;

/** The RESERVED-name check — case-insensitive, trimmed: `" context "` is the silent link Context. Returns the
 *  canonical spelling, else null. */
export function reservedLinkName(label: string): SilentLink | null {
  const t = label.trim().toLowerCase();
  return SILENT_LINKS.find((l) => l.toLowerCase() === t) ?? null;
}

/** Normalize a segment list so it ends with Context, ETFs then Bench: drop any segment whose label matches a
 *  silent link in ANY case, keep the rest in their given order, append the three fixed links with their fixed
 *  descriptors. Idempotent (an already-normal list comes back as the SAME array). */
export function withSilentLinks(segments: Segment[]): Segment[] {
  const real = segments.filter((s) => reservedLinkName(s.label) === null);
  const tail: Segment[] = SILENT_LINKS.map((label) => ({
    label,
    descriptor: SILENT_DESCRIPTORS[label],
  }));
  const normal =
    segments.length === real.length + tail.length &&
    tail.every(
      (t, i) =>
        segments[real.length + i].label === t.label &&
        segments[real.length + i].descriptor === t.descriptor,
    );
  return normal ? segments : [...real, ...tail];
}
