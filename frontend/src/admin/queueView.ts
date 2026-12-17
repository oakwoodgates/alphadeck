import { useCallback } from "react";
import { useSearchParams } from "react-router";

import type {
  PlatformCoverageSort,
  PlatformCoverageState,
  PlatformFactType,
  PlatformQueueOrder,
  PlatformQueueSort,
} from "../api/hooks";

// Where each card on Admin /admin/facts-flags and /admin/cash-burn (cb) keeps its view: in the URL (nav.ts names the scheme), so Back, a
// reload and a shared link restore the exact view. One prefix per card so cards never collide:
//   sc  Share count   uf  User flags   af  Audit findings   afs  its fold of findings on a value since replaced
//   cb  Cash and burn   cbr  its mid and large fold   pen  the Discovered pen   fc  Fact coverage
// and per card `<card>.sort`, `.order`, `.flag`, `.page` (1-based), `.size` (25, 50 or 100), plus `pen.open=1`,
// `afs.open=1`, `cbr.open=1`, `fc.open=1`, `fc.value` and `fc.state`. A default is written by DELETING its param, so an ordinary URL stays clean,
// and a malformed value reads as the default (the validAsof rule: absent and malformed are identical). Every change
// REPLACES the history entry (a view dial like the Cockpit's ?name= and ?rail=): each one has its inverse on screen
// (WB#1), and Back still walks pages. Pure parsing here, plus the one hook that writes.

// "anr" / "aun": the share-count audit's two quiet folds on the Audit findings card (Needs a reader, Could not be
// checked; AuditRun.tsx), open or closed only
export type CardKey = "sc" | "uf" | "af" | "afs" | "vd" | "rv" | "cb" | "cbr" | "pen" | "fc" | "anr" | "aun";
export const CARD_KEYS: readonly CardKey[] = ["sc", "uf", "af", "afs", "vd", "rv", "cb", "cbr", "pen", "fc", "anr", "aun"];
export const isCardKey = (raw: string | null): raw is CardKey => CARD_KEYS.includes(raw as CardKey);

export const PAGE_SIZES = [25, 50, 100] as const;
export const DEFAULT_PAGE_SIZE = 25;
const MAX_PAGE = 10_000;

export type ParamEntries = [string, string | null][];

const param = (card: CardKey, name: string) => `${card}.${name}`;

/** A whole number 1..max from a URL value, else null. */
function wholeNumber(raw: string | null, max: number): number | null {
  if (raw == null || !/^\d{1,6}$/.test(raw)) return null;
  const n = Number(raw);
  return n >= 1 && n <= max ? n : null;
}

export interface PageView {
  /** 1-based */
  page: number;
  size: number;
}

export const offsetOf = (v: PageView): number => (v.page - 1) * v.size;

export function readPage(sp: URLSearchParams, card: CardKey): PageView {
  const size = Number(sp.get(param(card, "size")));
  return {
    page: wholeNumber(sp.get(param(card, "page")), MAX_PAGE) ?? 1,
    size: (PAGE_SIZES as readonly number[]).includes(size) ? size : DEFAULT_PAGE_SIZE,
  };
}

/** The page holding `offset` at a page size: a size change keeps the first row shown on screen. */
export function pageAt(offset: number, size: number): number {
  return Math.floor(Math.max(0, offset) / size) + 1;
}

/** The last page that holds a row of `total` (page 1 when there are none). */
export function lastPage(total: number, size: number): number {
  return total > 0 ? Math.ceil(total / size) : 1;
}

export function pageEntries(card: CardKey, v: PageView): ParamEntries {
  return [
    [param(card, "page"), v.page > 1 ? String(v.page) : null],
    [param(card, "size"), v.size !== DEFAULT_PAGE_SIZE ? String(v.size) : null],
  ];
}

// --- the queue cards (Share count, User flags, Cash and burn, the Discovered pen) ---

export const QUEUE_SORTS: readonly PlatformQueueSort[] = ["cards", "ticker", "name", "waiting", "size"];

/** Natural first order when an inactive column header is clicked. */
export const QUEUE_DEFAULT_ORDER: Record<PlatformQueueSort, PlatformQueueOrder> = {
  ticker: "asc",
  name: "asc",
  cards: "desc",
  waiting: "desc",
  size: "asc",
};

/** A flag slug the server accepts (its own pattern and length). */
const FLAG_SLUG = /^[a-z0-9-]{1,64}$/;

export interface QueueView extends PageView {
  sort: PlatformQueueSort;
  order: PlatformQueueOrder;
  flag: string | null;
}

const isOrder = (raw: string | null): raw is PlatformQueueOrder => raw === "asc" || raw === "desc";

/** One queue card's view. `withFlag` is false for the cards with no flag pills (User flags, the pen). `defaultSort`
 *  is the card's sort when the URL names none ("size" on the Cash & burn cards, else "cards"). */
export function readQueueView(
  sp: URLSearchParams,
  card: CardKey,
  withFlag: boolean,
  defaultSort: PlatformQueueSort = "cards",
): QueueView {
  const rawSort = sp.get(param(card, "sort"));
  const sort = QUEUE_SORTS.includes(rawSort as PlatformQueueSort) ? (rawSort as PlatformQueueSort) : defaultSort;
  const rawOrder = sp.get(param(card, "order"));
  const rawFlag = sp.get(param(card, "flag"));
  return {
    ...readPage(sp, card),
    sort,
    order: isOrder(rawOrder) ? rawOrder : QUEUE_DEFAULT_ORDER[sort],
    flag: withFlag && rawFlag && FLAG_SLUG.test(rawFlag) ? rawFlag : null,
  };
}

export function queueViewEntries(
  card: CardKey,
  v: QueueView,
  defaultSort: PlatformQueueSort = "cards",
): ParamEntries {
  return [
    [param(card, "sort"), v.sort !== defaultSort ? v.sort : null],
    [param(card, "order"), v.order !== QUEUE_DEFAULT_ORDER[v.sort] ? v.order : null],
    [param(card, "flag"), v.flag],
    ...pageEntries(card, v),
  ];
}

/** A column header click: the same column flips its order, another takes its natural order; page 1 either way. */
export function sortedQueueView(v: QueueView, col: PlatformQueueSort): QueueView {
  const order = v.sort === col ? (v.order === "asc" ? "desc" : "asc") : QUEUE_DEFAULT_ORDER[col];
  return { ...v, sort: col, order, page: 1 };
}

// --- open toggles (the Discovered pen card, Fact coverage) ---

export const readOpen = (sp: URLSearchParams, card: CardKey): boolean => sp.get(param(card, "open")) === "1";
export const openEntries = (card: CardKey, open: boolean): ParamEntries => [[param(card, "open"), open ? "1" : null]];

// --- Fact coverage ---

export const COVERAGE_SORTS: readonly PlatformCoverageSort[] = [
  "cards",
  "ticker",
  "name",
  "shares_age",
  "cash_burn_age",
  "open_flags",
];

export const COVERAGE_DEFAULT_ORDER: Record<PlatformCoverageSort, PlatformQueueOrder> = {
  cards: "desc",
  ticker: "asc",
  name: "asc",
  shares_age: "desc",
  cash_burn_age: "desc",
  open_flags: "desc",
};

export const COVERAGE_STATES: readonly PlatformCoverageState[] = [
  "from_filing",
  "verified",
  "awaiting_steward",
  "no_value",
  "pending",
];
const COVERAGE_VALUES: readonly PlatformFactType[] = ["shares_outstanding", "cash_burn"];

export type CoverageFilter = { value: PlatformFactType; state: PlatformCoverageState } | null;

export interface CoverageView extends PageView {
  sort: PlatformCoverageSort;
  order: PlatformQueueOrder;
  /** both halves valid, or no filter at all */
  filter: CoverageFilter;
}

export function readCoverageView(sp: URLSearchParams): CoverageView {
  const rawSort = sp.get(param("fc", "sort"));
  const sort = COVERAGE_SORTS.includes(rawSort as PlatformCoverageSort)
    ? (rawSort as PlatformCoverageSort)
    : "cards";
  const rawOrder = sp.get(param("fc", "order"));
  const value = sp.get(param("fc", "value"));
  const state = sp.get(param("fc", "state"));
  const filter =
    COVERAGE_VALUES.includes(value as PlatformFactType) && COVERAGE_STATES.includes(state as PlatformCoverageState)
      ? { value: value as PlatformFactType, state: state as PlatformCoverageState }
      : null;
  return {
    ...readPage(sp, "fc"),
    sort,
    order: isOrder(rawOrder) ? rawOrder : COVERAGE_DEFAULT_ORDER[sort],
    filter,
  };
}

export function coverageViewEntries(v: CoverageView): ParamEntries {
  return [
    [param("fc", "sort"), v.sort !== "cards" ? v.sort : null],
    [param("fc", "order"), v.order !== COVERAGE_DEFAULT_ORDER[v.sort] ? v.order : null],
    [param("fc", "value"), v.filter?.value ?? null],
    [param("fc", "state"), v.filter?.state ?? null],
    ...pageEntries("fc", v),
  ];
}

export function sortedCoverageView(v: CoverageView, col: PlatformCoverageSort): CoverageView {
  const order = v.sort === col ? (v.order === "asc" ? "desc" : "asc") : COVERAGE_DEFAULT_ORDER[col];
  return { ...v, sort: col, order, page: 1 };
}

// --- writing ---

/** `prev` with each entry set (a value) or deleted (null); everything else kept as it is. */
export function withEntries(prev: URLSearchParams, entries: ParamEntries): URLSearchParams {
  const next = new URLSearchParams(prev);
  for (const [k, v] of entries) {
    if (v == null) next.delete(k);
    else next.set(k, v);
  }
  return next;
}

/** The page's search params and a writer that REPLACES the history entry (a view change, not a navigation). */
export function useAdminParams(): [URLSearchParams, (entries: ParamEntries) => void] {
  const [sp, setSp] = useSearchParams();
  const write = useCallback(
    (entries: ParamEntries) => setSp((prev) => withEntries(prev, entries), { replace: true }),
    [setSp],
  );
  return [sp, write];
}
