import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router";

import {
  usePlatformQueue,
  type PlatformQueueFlagCountOut,
  type PlatformQueueItemOut,
  type PlatformQueuePen,
  type PlatformQueueSection,
  type PlatformQueueValueOut,
} from "../api/hooks";
import { labelCurrency } from "../components/currency";
import { ASOF, adminTabPath, companyFactsPath, validAsof } from "../nav";
import { errText } from "../workbench/format";
import { FactSearch } from "./FactSearch";
import { FACT_TITLE, PINNED_FLAG, day, flagCountWords, valueWords } from "./factWords";
import type { AdminTab } from "./tabs";

// The Shared facts card on Admin (V2 W4c): which companies' user flags, cash/burn or share count await the steward,
// stacked into per-kind sections with independent paging and server-side flag filter pills, plus a box to open any
// company. A READ only: it writes nothing (the writes live on the company page, and they refresh every queue slice).
// Honest loudness (#7 / WB#3): nothing waiting is one calm line and no list; only the card title's count of companies
// awaiting a decision is loud (never section headers); a section renders only when its count > 0; companies that sit
// only in a Discovered pen are folded behind a gray count, reversible in one click (WB#1), and are not asked for until
// opened. Rows keep the server's order (no client re-sort).

export interface OtherWork {
  /** The noun for one, and for any other number ("split to review" / "splits to review"). */
  one: string;
  many: string;
  /** The Admin tab that holds the work; the count links to it. */
  tab: AdminTab;
  count: number;
}

const PAGE = 50; // the page size usePlatformQueue asks for
const DAY_MS = 86_400_000;

/** Synthetic flag slug the server accepts for a newer filing waiting beside a shown value. */
export const NEWER_FILING_FLAG = "newer-filing";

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
export const flagPillLabel = (f: string): string => (f === NEWER_FILING_FLAG ? "newer filing" : flagWords(f));

/** User-flag count inside the User flags section: count only, never whose or what note. */
export function openFlagCountWords(n: number): string {
  return n === 1 ? "1 open flag" : `${n} open flags`;
}

/** One waiting value in words. A flagged candidate with nothing shown: its raw value, date and flags. A newer filing
 *  beside a value that is shown: said so, with the filing's date and any flags present. `withPrefix` is false inside
 *  the dedicated Cash and burn / Share count sections (the section header already names the kind) and true in the
 *  mixed Discovered-pen-only list. */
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
    return item.shares ? [waitingWords("shares_outstanding", item.shares, false)] : [];
  }
  // Mixed list (folded Discovered-pen-only view): keep the type prefixes so each item says what waits.
  const waits: string[] = [];
  if (item.shares) waits.push(waitingWords("shares_outstanding", item.shares, true));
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
  return (
    <li
      className={`sf-row${item.pen_only ? " sf-pen" : ""}`}
      data-testid="sf-row"
      data-pen={item.pen_only ? "true" : undefined}
    >
      <Link to={companyFactsPath(item.security_id, asof)} className="sf-link">
        <span className="sf-who">
          <b>{item.ticker ?? "—"}</b> {item.name ?? ""}
        </span>
        <span className="sf-cards">
          on {item.cards} {plural(item.cards, "card", "cards")}
        </span>
        <span className="sf-what">{waits.join(" · ")}</span>
        <span className="sf-wait" title={`since ${day(item.waiting_since)}`}>
          {waitedWords(item.waiting_since, now)}
        </span>
      </Link>
    </li>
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

/** One paged slice of the queue under one (pen, section, flag) filter. A page the data moved out from under (the last
 *  row was just decided) steps back one page rather than showing nothing. Each new page starts again at its first rows. */
function QueuePageList({
  pen,
  section,
  flag,
  fallbackTotal,
  offset,
  limit,
  onOffset,
  onLimit,
  onClearFlag,
  enabled,
  asof,
}: {
  pen: PlatformQueuePen;
  section: PlatformQueueSection;
  flag: string | null;
  fallbackTotal: number;
  offset: number;
  limit: number;
  onOffset: (o: number) => void;
  onLimit: (fn: (n: number) => number) => void;
  onClearFlag?: () => void;
  enabled: boolean;
  asof: string | null;
}) {
  const q = usePlatformQueue(offset, pen, enabled, section, flag);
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
      <ul className="sf-list" data-testid={pen === "only" ? "sf-pen-list" : "sf-queue"}>
        {shown.map((it) => (
          <Row key={it.security_id} item={it} section={section} asof={asof} now={now} />
        ))}
      </ul>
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

/** One stacked section (User flags, Cash and burn, or Share count) with its own flag filter and independent pager. */
function QueueSection({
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
  const [offset, setOffset] = useState(0);
  const [limit, setLimit] = useState(SHOWN_STEP);

  const visibleFlags = (flagCounts ?? []).filter((f) => f.count > 0);
  const selectFlag = (f: string | null) => {
    setActiveFlag(f);
    setOffset(0);
    setLimit(SHOWN_STEP);
  };

  return (
    <div className="sf-section" data-testid={testId}>
      {/* section headers stay in the plain color; only the card title's total is loud (docs/ADMIN.md, invariant #7) */}
      <h3 className="sf-sec-h">
        {title}{" "}
        <span className="sf-sec-n" data-testid={`${testId}-count`}>
          {sectionTotal}
        </span>
      </h3>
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
      <QueuePageList
        pen="exclude"
        section={section}
        flag={activeFlag}
        fallbackTotal={sectionTotal}
        offset={offset}
        limit={limit}
        onOffset={setOffset}
        onLimit={setLimit}
        onClearFlag={() => selectFlag(null)}
        enabled
        asof={asof}
      />
    </div>
  );
}

/** Folded Discovered-pen-only list: lazy-loaded only when opened, keeping mixed type prefixes (section="all"). */
function PenQueueList({ total, asof }: { total: number; asof: string | null }) {
  const [offset, setOffset] = useState(0);
  const [limit, setLimit] = useState(SHOWN_STEP);
  return (
    <QueuePageList
      pen="only"
      section="all"
      flag={null}
      fallbackTotal={total}
      offset={offset}
      limit={limit}
      onOffset={setOffset}
      onLimit={setLimit}
      enabled
      asof={asof}
    />
  );
}

export function SharedFacts({ other = [] }: { other?: OtherWork[] }) {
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
  const userFlagsCount = sc?.user_flags ?? 0;
  const cashBurnCount = sc?.cash_burn ?? 0;
  const sharesCount = sc?.shares_outstanding ?? 0;
  const hasSections = userFlagsCount > 0 || cashBurnCount > 0 || sharesCount > 0;
  const named = other.filter((o) => o.count > 0);

  return (
    <section className="adm-card" data-testid="adm-shared-facts">
      {/* the owed count is loud in the title only: the whole queue is what is owed, so a loud line over it would
          mark nothing (#7) */}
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

      {head.data && waiting > 0 && hasSections && (
        <div className="sf-sections">
          {userFlagsCount > 0 && (
            <QueueSection
              section="user_flags"
              title="User flags"
              testId="sf-section-user-flags"
              sectionTotal={userFlagsCount}
              asof={asof}
            />
          )}
          {cashBurnCount > 0 && (
            <QueueSection
              section="cash_burn"
              title="Cash and burn"
              testId="sf-section-cash-burn"
              sectionTotal={cashBurnCount}
              flagCounts={fc?.cash_burn}
              asof={asof}
            />
          )}
          {sharesCount > 0 && (
            <QueueSection
              section="shares_outstanding"
              title="Share count"
              testId="sf-section-shares"
              sectionTotal={sharesCount}
              flagCounts={fc?.shares_outstanding}
              asof={asof}
            />
          )}
        </div>
      )}

      {penTotal > 0 && (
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
          {showPen && <PenQueueList total={penTotal} asof={asof} />}
        </div>
      )}

      {named.length > 0 && (
        <div className="adm-sub" data-testid="sf-other">
          Other work:{" "}
          {named.map((o, i) => (
            <span key={o.one}>
              {i > 0 && " · "}
              <Link className="adm-link" to={adminTabPath(o.tab, asof)}>
                {o.count} {plural(o.count, o.one, o.many)}
              </Link>
            </span>
          ))}
        </div>
      )}
    </section>
  );
}
