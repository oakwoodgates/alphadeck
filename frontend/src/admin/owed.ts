import {
  useAdminStatus,
  useInsiderAmendments,
  useInsiderHolds,
  useOnboarding,
  usePlatformQueue,
  useSplitList,
  useStaleCompanies,
} from "../api/hooks";
import { conflictsOwed } from "./CompanyListConflicts";
import { predecessorIsOwed } from "./PredecessorLinks";
import { priceRepairsOwed } from "./repairsOwed";
import { splitsNeedingAttention } from "./splitWords";
import { ADMIN_TABS, type AdminTab } from "./tabs";

// What the steward owes, per queue and per Admin tab (docs/ADMIN.md, "Layout"). Every count is the number the
// queue's own card already shows, read through the SAME TanStack queries the cards use (same keys, so one cache entry
// and one request per read, shared with the card): the Insider amendments' owed list, the Held insider rows' owed count, the
// loud Price feed repairs lists (from the status read; distinct names; a predecessor row while it is owed), the Company list
// conflicts touching a live basket (the same read), the Splits card's review list and its unlisted
// jumps, the Shared facts companies (Facts & flags' each once, Cash & burn's), the Stale companies card's To decide
// list (its folded Decided and No permanent reason lists are not owed), and the Onboarding names that failed. Data flags are
// not here: that card is read-only and never an alarm (#7), and each flag is cleared in another queue. Derives
// nothing new; a count is null until its read answers.

export type OwedKey =
  | "amendments"
  | "holds"
  | "price-repairs"
  | "company-list"
  | "splits"
  | "shared-facts"
  | "cash-burn"
  | "stale-companies"
  | "onboarding";

export interface OwedQueue {
  key: OwedKey;
  /** The card's title, as the tab shows it. */
  label: string;
  tab: AdminTab;
  /** The card's own owed number; null until the read answers (or when it failed: the card shows the error). */
  count: number | null;
  /** The card's own words for what is owed ("22 split(s) need your review"), empty when nothing is. */
  words: string;
  /** Loud on the Overview: something is owed (or, for Onboarding, the queue stalled). */
  loud: boolean;
  /** The read failed: the Overview says so (the card on its tab shows why); never a guessed zero. */
  failed: boolean;
  /** Rows of the list the read could not make out: owed or not is unknown, so the Overview says how many. */
  unread?: number;
}

const sum = (xs: (number | null)[]): number | null => {
  const known = xs.filter((x): x is number => x != null);
  return known.length ? known.reduce((a, b) => a + b, 0) : null;
};

const join = (parts: (string | null | false)[]) => parts.filter(Boolean).join(" · ");

export function useAdminOwed(): { queues: OwedQueue[]; byTab: Record<AdminTab, number | null> } {
  const statusQ = useAdminStatus();
  const amendsQ = useInsiderAmendments();
  const holdsQ = useInsiderHolds();
  const splitsQ = useSplitList();
  // the Facts & flags head read (offset 0, the Discovered pens excluded, section "facts"): its `section_counts`
  const queueQ = usePlatformQueue(0, "exclude", true, "facts");
  const staleQ = useStaleCompanies();
  const onboardingQ = useOnboarding();
  const status = statusQ.data;
  const amends = amendsQ.data;
  const holds = holdsQ.data;
  const splits = splitsQ.data;
  const queue = queueQ.data;
  const onboarding = onboardingQ.data;
  // a failed read with nothing cached says so; a refetch that failed over a good read keeps the good count
  const failedRead = (q: { data?: unknown; isError?: boolean }) => q.data == null && Boolean(q.isError);

  const nAmends = amends ? (amends.owed ?? []).length : null;
  const nHolds = holds ? (holds.counts?.owed ?? (holds.owed ?? []).length) : null;

  const repairs = status?.price_repairs;
  const nSuccessor = (repairs?.successor ?? []).length;
  // S31 — a successor issuer owes its predecessor link only while it is owed (the panel's predecessorOwed)
  const nPredecessor = (repairs?.predecessor ?? []).filter(predecessorIsOwed).length;
  const nRenamed = (repairs?.renamed ?? []).length;
  const nUnpriced = (repairs?.unpriceable ?? []).length;
  // an older backend without the panel owes nothing there (the freshness card keeps those rows); DISTINCT names,
  // never the lists' sum (a name both renamed and owed a predecessor link is one name owed)
  // null (and failed) when the panel's own read failed inside a status read that answered
  const repairsFailed = Boolean(status?.unread?.includes("price_repairs"));
  const nRepairs = status && !repairsFailed ? priceRepairsOwed(repairs) : null;

  // S28 — the company-list conflicts touching a live basket (the rest are quiet on the card, never owed)
  const conflictsFailed = Boolean(status?.unread?.includes("master_refresh"));
  const nConflicts = status && !conflictsFailed ? conflictsOwed(status.master_refresh) : null;

  const nReview = splits ? (splits.needs_review ?? []).length : null;
  const nJumps = splits ? (splits.unlisted_jumps ?? []).length : null;
  // a split the steward decided that newer evidence goes against (SplitList counts the same, splitsNeedingAttention)
  const nAttention = splits ? splitsNeedingAttention(splits).length : null;
  const nSplits = sum([nReview, nJumps, nAttention]);

  // Shared facts is split over two tabs (docs/ADMIN.md, "Layout"): Facts & flags owes its companies, each ONCE
  // (`facts`: a company waiting on two of its cards is one company owed), and Cash & burn owes its section's
  // companies (cash and burn waiting, or a flag or finding about it). Both are the head read's section_counts (pens
  // left out).
  const sc = queue?.section_counts;
  const nShares = sc ? (sc.shares_outstanding ?? 0) : null;
  const nUserFlags = sc ? (sc.user_flags ?? 0) : null;
  const nFindings = sc ? (sc.audit_findings ?? 0) : null;
  // the share-count audit's must-see values with no open finding: `facts` already counts each of their companies once
  const nMustSee = sc ? (sc.audit_must_see ?? 0) : null;
  const nFacts = sc ? (sc.facts ?? 0) : null;
  const nCash = sc ? (sc.cash_burn ?? 0) : null;
  const companies = (n: number) => `${n} ${n === 1 ? "company" : "companies"}`;

  // the Stale companies card's "To decide (N)": only that list is owed; Decided and No permanent reason never count
  const nStale = staleQ.data ? (staleQ.data.to_decide ?? []).length : null;

  const nFailed = onboarding ? (onboarding.pending ?? []).filter((n) => n.status === "failed").length : null;
  const stalled = Boolean(onboarding?.stalled);

  const queues: OwedQueue[] = [
    {
      key: "amendments",
      label: "Insider amendments",
      tab: "insiders",
      count: nAmends,
      words: nAmends ? `${nAmends} Form 4/A amendment(s) owed your decision` : "",
      loud: (nAmends ?? 0) > 0,
      failed: failedRead(amendsQ),
    },
    {
      key: "holds",
      label: "Held insider rows",
      tab: "insiders",
      count: nHolds,
      words: nHolds ? `${nHolds} insider row(s) held and owed your decision` : "",
      loud: (nHolds ?? 0) > 0,
      failed: failedRead(holdsQ),
    },
    {
      key: "price-repairs",
      label: "Price feed repairs",
      tab: "prices-splits",
      count: nRepairs,
      words: join([
        nSuccessor > 0 && `${nSuccessor} name(s) now file under a new CIK`,
        nPredecessor > 0 && `${nPredecessor} successor issuer(s) owed a predecessor link`,
        nRenamed > 0 && `${nRenamed} renamed name(s)`,
        nUnpriced > 0 && `${nUnpriced} name(s) never priced`,
      ]),
      loud: (nRepairs ?? 0) > 0,
      failed: failedRead(statusQ) || repairsFailed,
      unread: (repairs?.successor_unreadable ?? 0) + (repairs?.predecessor_unreadable ?? 0),
    },
    {
      key: "company-list",
      label: "Company list conflicts",
      tab: "prices-splits",
      count: nConflicts,
      words: nConflicts ? `${nConflicts} conflict(s) owed: touch a live basket, not acknowledged` : "",
      loud: (nConflicts ?? 0) > 0,
      failed: failedRead(statusQ) || conflictsFailed,
      unread: status?.master_refresh?.conflicts_unreadable ?? 0,
    },
    {
      key: "splits",
      label: "Splits",
      tab: "prices-splits",
      count: nSplits,
      words: join([
        (nReview ?? 0) > 0 && `${nReview} split(s) need your review`,
        (nJumps ?? 0) > 0 && `${nJumps} split-shaped jump(s) with no split listed`,
        (nAttention ?? 0) > 0 && `${nAttention} split(s) you decided need your attention`,
      ]),
      loud: (nSplits ?? 0) > 0,
      failed: failedRead(splitsQ),
    },
    {
      key: "shared-facts",
      label: "Shared facts",
      tab: "facts-flags",
      count: nFacts,
      words: join([
        (nShares ?? 0) > 0 && `${companies(nShares ?? 0)} on Share count`,
        (nUserFlags ?? 0) > 0 && `${companies(nUserFlags ?? 0)} on User flags`,
        (nFindings ?? 0) > 0 && `${companies(nFindings ?? 0)} on Audit findings`,
        (nMustSee ?? 0) > 0 && `${companies(nMustSee ?? 0)} may show a wrong number`,
      ]),
      loud: (nFacts ?? 0) > 0,
      failed: failedRead(queueQ),
    },
    {
      key: "cash-burn",
      label: "Cash and burn",
      tab: "cash-burn",
      count: nCash,
      words: nCash ? `${companies(nCash)} ${nCash === 1 ? "awaits" : "await"} you` : "",
      loud: (nCash ?? 0) > 0,
      failed: failedRead(queueQ),
    },
    {
      key: "stale-companies",
      label: "Stale companies",
      tab: "stale-companies",
      count: nStale,
      words: nStale ? `${companies(nStale)} to decide` : "",
      loud: (nStale ?? 0) > 0,
      failed: failedRead(staleQ),
    },
    {
      key: "onboarding",
      label: "Onboarding",
      tab: "onboarding",
      count: nFailed,
      words: join([(nFailed ?? 0) > 0 && `${nFailed} name(s) failed to load their history`, stalled && "the queue stalled"]),
      loud: (nFailed ?? 0) > 0 || stalled,
      failed: failedRead(onboardingQ),
    },
  ];

  const byTab = Object.fromEntries(
    ADMIN_TABS.map((t) => [t.slug, sum(queues.filter((q) => q.tab === t.slug).map((q) => q.count))]),
  ) as Record<AdminTab, number | null>;
  return { queues, byTab };
}
