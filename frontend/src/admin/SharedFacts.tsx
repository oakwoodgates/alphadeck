import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router";

import {
  usePlatformQueue,
  type PlatformAgedValueOut,
  type PlatformQueueFlagCountOut,
  type PlatformQueueItemOut,
  type PlatformQueueOrder,
  type PlatformQueuePen,
  type PlatformQueueSection,
  type PlatformQueueSort,
  type PlatformQueueValueOut,
} from "../api/hooks";
import { labelCurrency } from "../components/currency";
import { ASOF, companyFactsPath, validAsof } from "../nav";
import { errText } from "../workbench/format";
import { FactSearch } from "./FactSearch";
import { FACT_TITLE, PINNED_FLAG, day, flagCountWords, valueWords } from "./factWords";

// The Shared facts section on Admin /admin/facts-flags (V2 W4c): which companies' share count, user flags or cash/burn
// await the steward, rendered as separate `.adm-card` queue cards in order (Share count, User flags, Cash and burn)
// with sortable 5-column tables, independent paging, and server-side flag filter pills, plus a company search bar above
// the cards. A READ only: it writes nothing (the writes live on the company page, and they refresh every queue slice).
// Honest loudness (#7 / WB#3): nothing waiting is one calm card and no list; each non-empty section card carries a
// single loud count in its `.adm-h` header (`N owed`, matching every other Admin queue card); empty sections do not
// render; companies held only in a Discovered pen sit in a quiet folded card below, reversible in one click (WB#1),
// and are not asked for until opened. Rows keep the server's order (no client re-sort).

const PAGE = 50; // the page size usePlatformQueue asks for
const DAY_MS = 86_400_000;

/** Synthetic flag slug the server accepts for a newer filing waiting beside a shown value. */
export const NEWER_FILING_FLAG = "newer-filing";
/** Synthetic flag slug for a share count shown past the age limit (18 months): it stays shown and waits for review. */
export const PAST_AGE_LIMIT_FLAG = "past-age-limit";

/** Natural initial sort order when clicking an inactive column header. */
const DEFAULT_ORDER: Record<PlatformQueueSort, PlatformQueueOrder> = {
  ticker: "asc",
  name: "asc",
  cards: "desc",
  waiting: "desc",
};

const plural = (n: number, one: string, many: string) => (n === 1 ? one : many);

/** How long a company has waited, from its section's waiting_since instant: "waiting 3 days". */
export function waitedWords(sinceIso: string, now: number = Date.now()): string {
  const since = Date.parse(sinceIso);
  if (Number.isNaN(since)) return "waiting";
  const days = Math.floor(Math.max(0, now - since) / DAY_MS);
  if (days < 1) return "waiting less than a day";
  return `waiting ${days} ${plural(days, "day", "days")}`;
}

const flagWords = (f: string) => (f === PINNED_FLAG ? "held by your pin" : f);

/** Pill label for a flag filter slug ("newer-filing" -> "newer filing", "pinned" -> "held by your pin", raw slug otherwise). */
export const flagPillLabel = (f: string): string =>
  f === NEWER_FILING_FLAG ? "newer filing" : f === PAST_AGE_LIMIT_FLAG ? "past the age limit" : flagWords(f);

/** A share count shown past the age limit, in words: the value and its date, its age and the limit. Quiet: it stays
 *  shown (never dropped) until a newer count arrives or you enter one. */
export function agedWords(aged: PlatformAgedValueOut, withPrefix = true): string {
  const prefix = withPrefix ? `${FACT_TITLE.shares_outstanding.toLowerCase()}: ` : "";
  return (
    `${prefix}${valueWords("shares_outstanding", aged.value)}, dated ${day(aged.value.valid_from)}, is ` +
    `${aged.age_days} days old, past the ${aged.limit_days}-day limit; it stays shown until a newer count`
  );
}

/** User-flag count inside the User flags card: count only, never whose or what note. */
export function openFlagCountWords(n: number): string {
  return n === 1 ? "1 open flag" : `${n} open flags`;
}

/** One waiting value in words. A flagged candidate with nothing shown: its raw value, date and flags. A newer filing
 *  beside a value that is shown: said so, with the filing's date and any flags present. `withPrefix` is false inside
 *  the dedicated Share count / Cash and burn cards (the card header already names the kind) and true in the mixed
 *  Discovered-pen-only list. */
export function waitingWords(
  factType: "shares_outstanding" | "cash_burn",
  w: PlatformQueueValueOut,
  withPrefix = true,
): string {
  const prefix = withPrefix ? `${FACT_TITLE[factType].toLowerCase()}: ` : "";
  const c = w.candidate;
  const flags = (c.flags ?? []).map(flagWords);
  const flagged = flags.length ? `, flagged ${flags.join(", ")}` : "";
  if (w.value != null) {
    return `${prefix}a newer filing${c.event_date ? ` (${day(c.event_date)})` : ""} waits beside the value shown${flagged}`;
  }
  let out = `${prefix}${valueWords(factType, c, labelCurrency(c.statement_currency, c.flags))}`;
  if (c.event_date) out += `, dated ${day(c.event_date)}`;
  return out + flagged;
}

function rowWaits(item: PlatformQueueItemOut, section: PlatformQueueSection): string[] {
  if (section === "user_flags") {
    return (item.open_flags ?? 0) > 0 ? [openFlagCountWords(item.open_flags ?? 0)] : [];
  }
  if (section === "cash_burn") {
    return item.cash_burn ? [waitingWords("cash_burn", item.cash_burn, false)] : [];
  }
  if (section === "shares_outstanding") {
    const waits = item.shares ? [waitingWords("shares_outstanding", item.shares, false)] : [];
    if (item.aged_shares) waits.push(agedWords(item.aged_shares, false));
    return waits;
  }
  // Mixed list (folded Discovered-pen-only view): keep the type prefixes so each item says what waits.
  const waits: string[] = [];
  if (item.shares) waits.push(waitingWords("shares_outstanding", item.shares, true));
  if (item.aged_shares) waits.push(agedWords(item.aged_shares, true));
  if (item.cash_burn) waits.push(waitingWords("cash_burn", item.cash_burn, true));
  // a count only (never whose or what note); a company with only a flag has no candidate words, just this
  if ((item.open_flags ?? 0) > 0) waits.push(flagCountWords(item.open_flags ?? 0));
  return waits;
}

function Row({
  item,
  section,
  asof,
  now,
}: {
  item: PlatformQueueItemOut;
  section: PlatformQueueSection;
  asof: string | null;
  now: number;
}) {
  const waits = rowWaits(item, section);
  const href = companyFactsPath(item.security_id, asof);
  return (
    <tr
      className={`sf-row${item.pen_only ? " sf-pen" : ""}`}
      data-testid="sf-row"
      data-pen={item.pen_only ? "true" : undefined}
    >
      <td className="sf-col-ticker">
        <Link to={href} className="sf-ticker-link">
          {item.ticker ?? "—"}
        </Link>
      </td>
      <td className="sf-col-company">
        <Link to={href} className="sf-company-link">
          {item.name ?? ""}
        </Link>
      </td>
      <td className="sf-col-cards" title={`on ${item.cards} ${plural(item.cards, "card", "cards")}`}>
        {item.cards}
      </td>
      <td className="sf-col-details">
        <span className="sf-what">{waits.join(" · ")}</span>
      </td>
      <td className="sf-col-wait" title={`since ${day(item.waiting_since)}`}>
        {waitedWords(item.waiting_since, now)}
      </td>
    </tr>
  );
}

function SortHeader({
  col,
  label,
  className,
  sort,
  order,
  onSort,
}: {
  col: PlatformQueueSort;
  label: string;
  className: string;
  sort: PlatformQueueSort;
  order: PlatformQueueOrder;
  onSort: (c: PlatformQueueSort) => void;
}) {
  const active = sort === col;
  const ariaSort = !active ? "none" : order === "asc" ? "ascending" : "descending";
  return (
    <th scope="col" className={className} aria-sort={ariaSort}>
      <button type="button" className={`sf-sort${active ? " on" : ""}`} onClick={() => onSort(col)}>
        {label}
        {active && (
          <span className="sf-sort-arrow" aria-hidden="true">
            {order === "asc" ? "▲" : "▼"}
          </span>
        )}
      </button>
    </th>
  );
}

/** The rows of a page shown at once, and how many more each "show more" adds (docs/ADMIN.md, "Layout"). */
const SHOWN_STEP = 25;

/** Under a page's rows: the span shown ("1–25 of 120"); "show 25 more" while the page holds rows not shown, and only
 *  then Next, so stepping on never skips a row that was not seen; "show fewer" once more are shown; Previous whenever
 *  there is more than one page. Absent when everything fits at once. */
function Pager({
  offset,
  total,
  shown,
  onPage,
  onMore,
  onFewer,
}: {
  offset: number;
  total: number;
  /** the rows of this page: how many are shown, and how many it holds */
  shown: { n: number; of: number };
  onPage: (o: number) => void;
  onMore: () => void;
  onFewer: () => void;
}) {
  if (total <= SHOWN_STEP || shown.n === 0) return null;
  const paged = total > PAGE;
  const hidden = shown.of - shown.n;
  const last = Math.min(offset + PAGE, total);
  return (
    <div className="sf-pager">
      {paged && (
        <button
          type="button"
          className="adm-minibtn"
          disabled={offset <= 0}
          onClick={() => onPage(Math.max(0, offset - PAGE))}
        >
          Previous
        </button>
      )}
      <span className="adm-sub" data-testid="sf-range">
        {offset + 1}–{offset + shown.n} of {total}
      </span>
      {hidden > 0 ? (
        <button type="button" className="adm-linkbtn" data-testid="sf-more" onClick={onMore}>
          show {Math.min(SHOWN_STEP, hidden)} more
        </button>
      ) : (
        paged && (
          <button type="button" className="adm-minibtn" disabled={last >= total} onClick={() => onPage(offset + PAGE)}>
            Next
          </button>
        )
      )}
      {shown.n > SHOWN_STEP && (
        <button type="button" className="adm-linkbtn" data-testid="sf-fewer" onClick={onFewer}>
          show fewer
        </button>
      )}
    </div>
  );
}

/** One paged, sortable table slice of the queue under one (pen, section, flag, sort, order) filter. A page the data
 *  moved out from under (the last row was just decided) steps back one page rather than showing nothing. */
function QueuePageTable({
  pen,
  section,
  flag,
  sort,
  order,
  fallbackTotal,
  offset,
  limit,
  onOffset,
  onLimit,
  onSort,
  onClearFlag,
  enabled,
  asof,
}: {
  pen: PlatformQueuePen;
  section: PlatformQueueSection;
  flag: string | null;
  sort: PlatformQueueSort;
  order: PlatformQueueOrder;
  fallbackTotal: number;
  offset: number;
  limit: number;
  onOffset: (o: number) => void;
  onLimit: (fn: (n: number) => number) => void;
  onSort: (col: PlatformQueueSort) => void;
  onClearFlag?: () => void;
  enabled: boolean;
  asof: string | null;
}) {
  const q = usePlatformQueue(offset, pen, enabled, section, flag, sort, order);
  const items = q.data?.items ?? [];
  useEffect(() => {
    if (q.data && !q.isPlaceholderData && items.length === 0 && offset > 0) {
      onOffset(Math.max(0, offset - PAGE));
    }
  }, [q.data, q.isPlaceholderData, items.length, offset, onOffset]);

  if (q.isError) {
    return (
      <div className="adm-err" data-testid="sf-error">
        {errText(q.error)}
      </div>
    );
  }
  if (!q.data) return q.isLoading ? <div className="adm-sub">Reading the queue…</div> : null;

  const listTotal =
    pen === "only"
      ? (q.data.pen_only_total ?? fallbackTotal)
      : Math.max(0, (q.data.total ?? 0) - (q.data.pen_only_total ?? 0));

  if (items.length === 0 && offset === 0 && flag && onClearFlag) {
    return (
      <div className="adm-sub">
        No companies match this flag.{" "}
        <button type="button" className="adm-linkbtn" onClick={onClearFlag}>
          Show all
        </button>
      </div>
    );
  }

  const now = Date.now();
  const shown = items.slice(0, limit);
  const toPage = (o: number) => {
    onOffset(o);
    onLimit(() => SHOWN_STEP);
  };
  return (
    <>
      <div className="adm-tblscroll">
        <table className="sf-table" data-testid={pen === "only" ? "sf-pen-list" : "sf-queue"}>
          <thead>
            <tr>
              <SortHeader col="ticker" label="Ticker" className="sf-col-ticker" sort={sort} order={order} onSort={onSort} />
              <SortHeader col="name" label="Company" className="sf-col-company" sort={sort} order={order} onSort={onSort} />
              <SortHeader col="cards" label="Cards" className="sf-col-cards" sort={sort} order={order} onSort={onSort} />
              <th scope="col" className="sf-col-details">
                Details
              </th>
              <SortHeader col="waiting" label="Waiting" className="sf-col-wait" sort={sort} order={order} onSort={onSort} />
            </tr>
          </thead>
          <tbody>
            {shown.map((it) => (
              <Row key={it.security_id} item={it} section={section} asof={asof} now={now} />
            ))}
          </tbody>
        </table>
      </div>
      <Pager
        offset={offset}
        total={listTotal}
        shown={{ n: shown.length, of: items.length }}
        onPage={toPage}
        onMore={() => onLimit((n) => n + SHOWN_STEP)}
        onFewer={() => onLimit(() => SHOWN_STEP)}
      />
    </>
  );
}

/** One queue section as its own `.adm-card` (Share count, User flags, or Cash and burn), carrying one loud count in
 *  its `.adm-h` header, optional reversible flag filter pills, sortable columns, and an independent pager. */
function QueueSectionCard({
  section,
  title,
  testId,
  sectionTotal,
  flagCounts,
  asof,
}: {
  section: Exclude<PlatformQueueSection, "all">;
  title: string;
  testId: string;
  sectionTotal: number;
  flagCounts?: PlatformQueueFlagCountOut[];
  asof: string | null;
}) {
  const [activeFlag, setActiveFlag] = useState<string | null>(null);
  const [sort, setSort] = useState<PlatformQueueSort>("cards");
  const [order, setOrder] = useState<PlatformQueueOrder>("desc");
  const [offset, setOffset] = useState(0);
  const [limit, setLimit] = useState(SHOWN_STEP);

  const visibleFlags = (flagCounts ?? []).filter((f) => f.count > 0);
  const selectFlag = (f: string | null) => {
    setActiveFlag(f);
    setOffset(0);
    setLimit(SHOWN_STEP);
  };
  const toggleSort = (col: PlatformQueueSort) => {
    if (sort === col) {
      setOrder((o) => (o === "asc" ? "desc" : "asc"));
    } else {
      setSort(col);
      setOrder(DEFAULT_ORDER[col]);
    }
    setOffset(0);
    setLimit(SHOWN_STEP);
  };

  return (
    <section className="adm-card" data-testid={testId}>
      {/* one loud count per queue card in the title only (docs/ADMIN.md, invariant #7) */}
      <div className="adm-h">
        {title}
        <span
          className="adm-loud"
          data-testid={`${testId}-count`}
          title={`${sectionTotal} ${plural(sectionTotal, "company awaits", "companies await")} you`}
        >
          {sectionTotal} owed
        </span>
      </div>
      {visibleFlags.length > 0 && (
        <div
          className="sf-pills"
          role="group"
          aria-label={`Filter ${title.toLowerCase()} by flag`}
          data-testid={`${testId}-pills`}
        >
          <button
            type="button"
            className={`sf-pill${activeFlag === null ? " on" : ""}`}
            aria-pressed={activeFlag === null}
            data-testid="sf-pill-all"
            onClick={() => selectFlag(null)}
          >
            All <span className="sf-pill-n">{sectionTotal}</span>
          </button>
          {visibleFlags.map((fc) => {
            const on = activeFlag === fc.flag;
            return (
              <button
                key={fc.flag}
                type="button"
                className={`sf-pill${on ? " on" : ""}`}
                aria-pressed={on}
                data-testid={`sf-pill-${fc.flag}`}
                onClick={() => selectFlag(on ? null : fc.flag)}
              >
                {flagPillLabel(fc.flag)} <span className="sf-pill-n">{fc.count}</span>
              </button>
            );
          })}
        </div>
      )}
      <QueuePageTable
        pen="exclude"
        section={section}
        flag={activeFlag}
        sort={sort}
        order={order}
        fallbackTotal={sectionTotal}
        offset={offset}
        limit={limit}
        onOffset={setOffset}
        onLimit={setLimit}
        onSort={toggleSort}
        onClearFlag={() => selectFlag(null)}
        enabled
        asof={asof}
      />
    </section>
  );
}

/** Folded Discovered-pen-only table: lazy-loaded only when opened, keeping mixed type prefixes (section="all"). */
function PenQueueTable({ total, asof }: { total: number; asof: string | null }) {
  const [sort, setSort] = useState<PlatformQueueSort>("cards");
  const [order, setOrder] = useState<PlatformQueueOrder>("desc");
  const [offset, setOffset] = useState(0);
  const [limit, setLimit] = useState(SHOWN_STEP);
  const toggleSort = (col: PlatformQueueSort) => {
    if (sort === col) {
      setOrder((o) => (o === "asc" ? "desc" : "asc"));
    } else {
      setSort(col);
      setOrder(DEFAULT_ORDER[col]);
    }
    setOffset(0);
    setLimit(SHOWN_STEP);
  };
  return (
    <QueuePageTable
      pen="only"
      section="all"
      flag={null}
      sort={sort}
      order={order}
      fallbackTotal={total}
      offset={offset}
      limit={limit}
      onOffset={setOffset}
      onLimit={setLimit}
      onSort={toggleSort}
      enabled
      asof={asof}
    />
  );
}

export function SharedFacts() {
  const [sp] = useSearchParams();
  const asof = validAsof(sp.get(ASOF));
  const [showPen, setShowPen] = useState(false);
  // The head read excludes Discovered-pen-only companies and shares its TanStack Query cache entry with useAdminOwed.
  // `total` less `pen_only_total` is the unique count of companies awaiting the steward; `section_counts` and
  // `flag_counts` always cover all non-pen-only waiting companies across the queue.
  const head = usePlatformQueue(0, "exclude");
  const total = head.data?.total ?? 0;
  const penTotal = head.data?.pen_only_total ?? 0;
  const waiting = Math.max(0, total - penTotal);
  const sc = head.data?.section_counts;
  const fc = head.data?.flag_counts;
  const sharesCount = sc?.shares_outstanding ?? 0;
  const userFlagsCount = sc?.user_flags ?? 0;
  const cashBurnCount = sc?.cash_burn ?? 0;
  const hasSections = sharesCount > 0 || userFlagsCount > 0 || cashBurnCount > 0;
  const showSectionCards = Boolean(head.data && waiting > 0 && hasSections);

  return (
    <div className="sf-stack" data-testid="adm-shared-facts">
      {showSectionCards ? (
        <>
          <div className="sf-search">
            <FactSearch asof={asof} />
          </div>
          {sharesCount > 0 && (
            <QueueSectionCard
              section="shares_outstanding"
              title="Share count"
              testId="sf-section-shares"
              sectionTotal={sharesCount}
              flagCounts={fc?.shares_outstanding}
              asof={asof}
            />
          )}
          {userFlagsCount > 0 && (
            <QueueSectionCard
              section="user_flags"
              title="User flags"
              testId="sf-section-user-flags"
              sectionTotal={userFlagsCount}
              asof={asof}
            />
          )}
          {cashBurnCount > 0 && (
            <QueueSectionCard
              section="cash_burn"
              title="Cash and burn"
              testId="sf-section-cash-burn"
              sectionTotal={cashBurnCount}
              flagCounts={fc?.cash_burn}
              asof={asof}
            />
          )}
        </>
      ) : (
        <section className="adm-card">
          <div className="adm-h">
            Shared facts
            {head.data && waiting > 0 ? (
              <span
                className="adm-loud"
                data-testid="sf-count"
                title={`${waiting} ${plural(waiting, "company awaits", "companies await")} you`}
              >
                {waiting} owed
              </span>
            ) : null}
          </div>
          {head.isError ? (
            <div className="adm-err" data-testid="sf-error">
              {errText(head.error)}
            </div>
          ) : !head.data ? (
            <div className="adm-sub">Reading the queue…</div>
          ) : waiting > 0 ? null : (
            <div className="adm-line adm-quiet">Nothing awaits you</div>
          )}
          <FactSearch asof={asof} />
        </section>
      )}

      {penTotal > 0 && (
        <section className="adm-card" data-testid="sf-pen-card">
          <div className="sf-pen-block">
            <button
              type="button"
              className="adm-linkbtn"
              data-testid="sf-pen-toggle"
              aria-expanded={showPen}
              onClick={() => setShowPen((v) => !v)}
            >
              {penTotal} more {plural(penTotal, "is", "are")} only in a Discovered pen: {showPen ? "hide" : "show"}
            </button>
            {showPen && <PenQueueTable total={penTotal} asof={asof} />}
          </div>
        </section>
      )}
    </div>
  );
}
