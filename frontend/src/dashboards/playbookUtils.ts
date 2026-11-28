import type { PlaybookListItemOut } from "../api/buildHooks";

// Pure display-only Umbrella Playbook grouping & overlap helpers shared across core dashboards
// (Invariant #4 — Playbooks never feed calls and never rank or judge theses).

export type OverlapScope = "all" | "cross" | "intra";
export type PairOverlapKind = "intra" | "cross";
export type CompanyOverlapKind = "intra" | "cross" | "both";

/** Map each thesis_id to the active Playbooks that contain it (preserving Playbook order). */
export function playbooksByThesis(
  playbooks: readonly PlaybookListItemOut[],
): Map<string, PlaybookListItemOut[]> {
  const map = new Map<string, PlaybookListItemOut[]>();
  for (const pb of playbooks) {
    for (const c of pb.cards ?? []) {
      const list = map.get(c.thesis_id);
      if (list) list.push(pb);
      else map.set(c.thesis_id, [pb]);
    }
  }
  return map;
}

/** Set of thesis_ids belonging to `selectedPlaybookId`, or null when no Playbook filter is active. */
export function playbookCardIds(
  playbooks: readonly PlaybookListItemOut[],
  selectedPlaybookId: string | null,
): ReadonlySet<string> | null {
  if (!selectedPlaybookId) return null;
  const pb = playbooks.find((p) => p.id === selectedPlaybookId);
  if (!pb) return null;
  return new Set((pb.cards ?? []).map((c) => c.thesis_id));
}

/** Classify overlap between two cards: "intra" when they share at least one active Playbook, else "cross". */
export function pairOverlap(
  thesisA: string,
  thesisB: string,
  byThesis: ReadonlyMap<string, readonly PlaybookListItemOut[]>,
): { kind: PairOverlapKind; shared: PlaybookListItemOut[] } {
  const pbsA = byThesis.get(thesisA) ?? [];
  const pbsB = byThesis.get(thesisB) ?? [];
  if (pbsA.length === 0 || pbsB.length === 0) return { kind: "cross", shared: [] };
  const idsB = new Set(pbsB.map((p) => p.id));
  const shared = pbsA.filter((p) => idsB.has(p.id));
  return { kind: shared.length > 0 ? "intra" : "cross", shared };
}

/** Classify overlap for a shared company across 2+ cards:
 *  - "intra": every pair of its cards shares at least one active Playbook (pure sibling overlap)
 *  - "cross": no pair of its cards shares an active Playbook
 *  - "both": some pairs share a Playbook while at least one pair crosses Playbooks (or an unassigned card) */
export function companyOverlap(
  thesisIds: readonly string[],
  byThesis: ReadonlyMap<string, readonly PlaybookListItemOut[]>,
): { kind: CompanyOverlapKind; shared: PlaybookListItemOut[] } {
  const unique = [...new Set(thesisIds)];
  let hasIntra = false;
  let hasCross = false;
  const sharedMap = new Map<string, PlaybookListItemOut>();
  for (let i = 0; i < unique.length; i++) {
    for (let j = i + 1; j < unique.length; j++) {
      const p = pairOverlap(unique[i], unique[j], byThesis);
      if (p.kind === "intra") {
        hasIntra = true;
        for (const pb of p.shared) sharedMap.set(pb.id, pb);
      } else {
        hasCross = true;
      }
    }
  }
  const kind: CompanyOverlapKind = hasIntra && hasCross ? "both" : hasIntra ? "intra" : "cross";
  return { kind, shared: [...sharedMap.values()] };
}

export function matchesPairScope(scope: OverlapScope, kind: PairOverlapKind): boolean {
  if (scope === "all") return true;
  return scope === kind;
}

export function matchesCompanyScope(scope: OverlapScope, kind: CompanyOverlapKind): boolean {
  if (scope === "all") return true;
  if (scope === "cross") return kind === "cross" || kind === "both";
  return kind === "intra" || kind === "both";
}
