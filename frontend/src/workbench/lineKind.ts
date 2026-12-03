// The one-company pick list's line labels (S32). The drafter labels a candidate only when every exact match of a
// proposed name is a line of ONE company; the label says what the line is, read from the SEC ticker form, and
// "other line" when the form can't tell (a Nasdaq-style class, a tracking stock, an OTC line). It orders and
// labels; the person still picks (invariants 10 and 11).

import type { SecurityCandidate } from "../api/hooks";

export type LineKind = NonNullable<SecurityCandidate["kind"]>;

export const LINE_KIND_LABEL: Record<LineKind, string> = {
  common: "common",
  share_class: "share class",
  other: "other line",
  preferred: "preferred",
  unit: "unit",
  warrant: "warrant",
  right: "right",
};

/** The label for a candidate's line, or null when the candidate carries none (not a one-company pick). */
export function lineKindLabel(kind: SecurityCandidate["kind"]): string | null {
  return kind ? LINE_KIND_LABEL[kind] : null;
}

/** The note under an AMBIGUOUS row: the drafter's one-company note when it gave one, else the generic one. */
export function ambiguousNote(pickNote: string | null | undefined): string {
  return (
    pickNote ||
    "matched several CIKs (e.g. a redomicile) — choose which entity is the real one before it can place"
  );
}
