import type { AdminSkipQuery, AdminSkipSort } from "../api/hooks";
import type { ParamEntries } from "./queueView";
import { DEFAULT_PAGE_SIZE, PAGE_SIZES } from "./queueView";

// Where the Skipped filings card keeps its view: in the URL under the `sk.` prefix (nav.ts names the scheme), so
// Back, a reload and a shared link restore it. `sk.kind` is the open kind; `sk.q`, `sk.form`, `sk.since`,
// `sk.until`, `sk.new=1` filter; `sk.sort` and `sk.dir` order; `sk.page` (1-based) and `sk.size` page. A default is
// written by deleting its param, and a malformed value reads as the default. Pure parsing; the card writes through
// queueView's useAdminParams, which replaces the history entry.

export const SKIP_SORTS: readonly AdminSkipSort[] = [
  "company",
  "name",
  "cik",
  "form",
  "filed",
  "accession",
  "other_cik",
  "reason",
  "found_by",
  "last_found",
  "source",
  "new",
];
const DEFAULT_SORT: AdminSkipSort = "filed";
const KIND = /^[a-z0-9_]{1,64}$/;
const DAY = /^\d{4}-\d{2}-\d{2}$/;
const MAX_PAGE = 10_000;
const TEXT_MAX = 100;
const FORM_MAX = 40;

/** The natural first order of a column: dates and the new flag newest or new first, words A to Z. */
export const SKIP_DEFAULT_DIR: Record<AdminSkipSort, "asc" | "desc"> = {
  company: "asc",
  name: "asc",
  cik: "asc",
  form: "asc",
  filed: "desc",
  accession: "asc",
  other_cik: "asc",
  reason: "asc",
  found_by: "asc",
  last_found: "desc",
  source: "asc",
  new: "desc",
};

export interface SkipView {
  kind: string | null;
  q: string;
  form: string;
  since: string;
  until: string;
  newOnly: boolean;
  sort: AdminSkipSort;
  dir: "asc" | "desc";
  page: number;
  size: number;
}

const p = (name: string) => `sk.${name}`;

function text(raw: string | null, max: number): string {
  return raw && raw.length <= max ? raw : "";
}

export function readSkipView(sp: URLSearchParams): SkipView {
  const kind = sp.get(p("kind"));
  const rawSort = sp.get(p("sort"));
  const sort = SKIP_SORTS.includes(rawSort as AdminSkipSort) ? (rawSort as AdminSkipSort) : DEFAULT_SORT;
  const rawDir = sp.get(p("dir"));
  const rawPage = sp.get(p("page"));
  const page = rawPage && /^\d{1,5}$/.test(rawPage) ? Number(rawPage) : 1;
  const size = Number(sp.get(p("size")));
  const since = sp.get(p("since"));
  const until = sp.get(p("until"));
  return {
    kind: kind && KIND.test(kind) ? kind : null,
    q: text(sp.get(p("q")), TEXT_MAX),
    form: text(sp.get(p("form")), FORM_MAX),
    since: since && DAY.test(since) ? since : "",
    until: until && DAY.test(until) ? until : "",
    newOnly: sp.get(p("new")) === "1",
    sort,
    dir: rawDir === "asc" || rawDir === "desc" ? rawDir : SKIP_DEFAULT_DIR[sort],
    page: page >= 1 && page <= MAX_PAGE ? page : 1,
    size: (PAGE_SIZES as readonly number[]).includes(size) ? size : DEFAULT_PAGE_SIZE,
  };
}

export function skipViewEntries(v: SkipView): ParamEntries {
  return [
    [p("kind"), v.kind],
    [p("q"), v.q || null],
    [p("form"), v.form || null],
    [p("since"), v.since || null],
    [p("until"), v.until || null],
    [p("new"), v.newOnly ? "1" : null],
    [p("sort"), v.sort !== DEFAULT_SORT ? v.sort : null],
    [p("dir"), v.dir !== SKIP_DEFAULT_DIR[v.sort] ? v.dir : null],
    [p("page"), v.page > 1 ? String(v.page) : null],
    [p("size"), v.size !== DEFAULT_PAGE_SIZE ? String(v.size) : null],
  ];
}

/** A column header click: the same column flips, another takes its natural order; page 1 either way. */
export function sortedSkipView(v: SkipView, col: AdminSkipSort): SkipView {
  const dir = v.sort === col ? (v.dir === "asc" ? "desc" : "asc") : SKIP_DEFAULT_DIR[col];
  return { ...v, sort: col, dir, page: 1 };
}

/** Opening a kind (or closing it, with null) starts its list from a clean view. */
export function openedSkipView(v: SkipView, kind: string | null): SkipView {
  return {
    ...v,
    kind,
    q: "",
    form: "",
    since: "",
    until: "",
    newOnly: false,
    sort: DEFAULT_SORT,
    dir: SKIP_DEFAULT_DIR[DEFAULT_SORT],
    page: 1,
  };
}

/** The server query for a view. */
export function skipQuery(v: SkipView): AdminSkipQuery {
  return {
    ...(v.q ? { q: v.q } : {}),
    ...(v.form ? { form: v.form } : {}),
    ...(v.since ? { since: v.since } : {}),
    ...(v.until ? { until: v.until } : {}),
    ...(v.newOnly ? { new_only: true } : {}),
    sort: v.sort,
    dir: v.dir,
    page: v.page,
    page_size: v.size,
  };
}
