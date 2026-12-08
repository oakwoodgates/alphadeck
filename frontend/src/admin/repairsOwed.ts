import type { AdminPriceRepairsOut } from "../api/hooks";
import { predecessorIsOwed } from "./PredecessorLinks";

// The Price feed repairs owed count, shared by the panel's header (PriceFeedRepairs.tsx) and the Admin tab's total
// (owed.ts), so the two never disagree. Pure: no query of its own.

/** The Price feed repairs panel's owed count: DISTINCT securities across its loud lists (successor CIK, owed
 *  predecessor links, renamed, never priced). A name in two lists is one name owed, so it counts once, here and in
 *  the tab total (the panel's header reads this same number). */
export function priceRepairsOwed(repairs: Partial<AdminPriceRepairsOut> | null | undefined): number {
  if (!repairs) return 0;
  const ids = new Set<string>();
  for (const r of repairs.successor ?? []) ids.add(r.security_id);
  for (const r of repairs.predecessor ?? []) if (predecessorIsOwed(r)) ids.add(r.security_id);
  for (const r of repairs.renamed ?? []) ids.add(r.security_id);
  for (const r of repairs.unpriceable ?? []) ids.add(r.security_id);
  return ids.size;
}
