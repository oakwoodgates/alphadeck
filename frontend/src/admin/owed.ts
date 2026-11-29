import {
  useAdminStatus,
  useInsiderAmendments,
  useInsiderHolds,
  useOnboarding,
  usePlatformQueue,
  useSplitList,
} from "../api/hooks";
import { ADMIN_TABS, type AdminTab } from "./tabs";

// What the steward owes, per queue and per Admin tab (docs/ADMIN.md, "Layout"). Every count is the number the
// queue's own card already shows, read through the SAME TanStack queries the cards use (same keys, so the cache
// answers and no request is added): the Insider amendments' owed list, the Held insider rows' owed count, the
// three loud Price feed repairs lists (from the status read), the Splits card's review list and its unlisted
// jumps, the Shared facts companies that await the steward, and the Onboarding names that failed. Data flags are
// not here: that card is read-only and never an alarm (#7), and each flag is cleared in another queue. Derives
// nothing new; a count is null until its read answers.

export type OwedKey = "amendments" | "holds" | "price-repairs" | "splits" | "shared-facts" | "onboarding";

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
}

const sum = (xs: (number | null)[]): number | null => {
  const known = xs.filter((x): x is number => x != null);
  return known.length ? known.reduce((a, b) => a + b, 0) : null;
};

const join = (parts: (string | null | false)[]) => parts.filter(Boolean).join(" · ");

export function useAdminOwed(): { queues: OwedQueue[]; byTab: Record<AdminTab, number | null> } {
  const status = useAdminStatus().data;
  const amends = useInsiderAmendments().data;
  const holds = useInsiderHolds().data;
  const splits = useSplitList().data;
  // the Shared facts card's head read (offset 0, the Discovered pens excluded): its `total` less `pen_only_total`
  const queue = usePlatformQueue(0, "exclude").data;
  const onboarding = useOnboarding().data;

  const nAmends = amends ? (amends.owed ?? []).length : null;
  const nHolds = holds ? (holds.counts?.owed ?? (holds.owed ?? []).length) : null;

  const repairs = status?.price_repairs;
  const nSuccessor = (repairs?.successor ?? []).length;
  const nRenamed = (repairs?.renamed ?? []).length;
  const nUnpriced = (repairs?.unpriceable ?? []).length;
  // an older backend without the panel owes nothing there (the freshness card keeps those rows)
  const nRepairs = status ? nSuccessor + nRenamed + nUnpriced : null;

  const nReview = splits ? (splits.needs_review ?? []).length : null;
  const nJumps = splits ? (splits.unlisted_jumps ?? []).length : null;
  const nSplits = sum([nReview, nJumps]);

  const nFacts = queue ? Math.max(0, (queue.total ?? 0) - (queue.pen_only_total ?? 0)) : null;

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
    },
    {
      key: "holds",
      label: "Held insider rows",
      tab: "insiders",
      count: nHolds,
      words: nHolds ? `${nHolds} insider row(s) held and owed your decision` : "",
      loud: (nHolds ?? 0) > 0,
    },
    {
      key: "price-repairs",
      label: "Price feed repairs",
      tab: "prices-splits",
      count: nRepairs,
      words: join([
        nSuccessor > 0 && `${nSuccessor} name(s) now file under a new CIK`,
        nRenamed > 0 && `${nRenamed} renamed name(s)`,
        nUnpriced > 0 && `${nUnpriced} name(s) never priced`,
      ]),
      loud: (nRepairs ?? 0) > 0,
    },
    {
      key: "splits",
      label: "Splits",
      tab: "prices-splits",
      count: nSplits,
      words: join([
        (nReview ?? 0) > 0 && `${nReview} split(s) need your review`,
        (nJumps ?? 0) > 0 && `${nJumps} split-shaped jump(s) with no split listed`,
      ]),
      loud: (nSplits ?? 0) > 0,
    },
    {
      key: "shared-facts",
      label: "Shared facts",
      tab: "facts-flags",
      count: nFacts,
      words: nFacts ? `${nFacts} ${nFacts === 1 ? "company awaits" : "companies await"} you` : "",
      loud: (nFacts ?? 0) > 0,
    },
    {
      key: "onboarding",
      label: "Onboarding",
      tab: "onboarding",
      count: nFailed,
      words: join([(nFailed ?? 0) > 0 && `${nFailed} name(s) failed to load their history`, stalled && "the queue stalled"]),
      loud: (nFailed ?? 0) > 0 || stalled,
    },
  ];

  const byTab = Object.fromEntries(
    ADMIN_TABS.map((t) => [t.slug, sum(queues.filter((q) => q.tab === t.slug).map((q) => q.count))]),
  ) as Record<AdminTab, number | null>;
  return { queues, byTab };
}
