import { useCallback, useEffect, useState, type ReactNode } from "react";
import { Link, useLocation, useSearchParams } from "react-router";

import {
  usePlatformQueue,
  type PlatformAgedValueOut,
  type PlatformQueueFlagCountOut,
  type PlatformQueueItemOut,
  type PlatformQueueOrder,
  type PlatformQueuePen,
  type PlatformQueueSection,
  type PlatformQueueSizeGroup,
  type PlatformQueueSort,
  type PlatformQueueValueOut,
  type PlatformSupersededFindingOut,
} from "../api/hooks";
import { labelCurrency } from "../components/currency";
import { ASOF, adminTabPath, companyFactsPath, validAsof } from "../nav";
import { errText, formatMarketCap } from "../workbench/format";
import { AuditFolds, AuditSummary, MustSeeList, auditHasNews, useAuditRun } from "./AuditRun";
import { FactSearch } from "./FactSearch";
import { leftWords, useHeldRows, type LeftReason } from "./heldRows";
import {
  FACT_TITLE,
  PINNED_FLAG,
  capUnknownWords,
  day,
  findingCountWords,
  flagCountWords,
  valueWords,
} from "./factWords";
import { Pager } from "./Pager";
import { panelLinkClick, usePanel, useRowNav, type RowNavProps } from "./panelRows";
import { reasonWords } from "./staleWords";
import { adminTabLabel } from "./tabs";
import { ReplacedValues } from "./ReplacedValues";
import { GapBadge, VendorDisagrees, VendorEvidence } from "./VendorCheck";
import {
  lastPage,
  offsetOf,
  openEntries,
  pageAt,
  queueViewEntries,
  readOpen,
  readQueueView,
  sortedQueueView,
  useAdminParams,
  type CardKey,
  type QueueView,
} from "./queueView";

// The Shared facts section, split over two Admin tabs (V2 W4c): /admin/facts-flags shows which companies' share
// count, user flags or audit findings (0228) await the steward, as separate `.adm-card` queue cards in order (Share
// count, User flags, Audit findings), with a quiet link to the cash and burn work; /admin/cash-burn shows the Cash
// and burn card alone. The "Massive.com disagrees" card (VendorCheck.tsx, its own read, steward evidence) sits after
// Audit findings
// with sortable 5-column tables, independent paging, and server-side flag filter pills, plus a company search bar above
// the cards. A READ only: it writes nothing (the writes live on the company page, and they refresh every queue slice).
// Each card's sort, order, flag, page and page size live in the URL (queueView.ts), so Back, a reload and a shared
// link restore the exact view. Honest loudness (#7 / WB#3): nothing waiting is one calm card and no list; each
// non-empty section card carries a single loud count in its `.adm-h` header (`N owed`, matching every other Admin
// queue card); empty sections do not render; companies held only in a Discovered pen sit in a quiet folded card
// below, reversible in one click (WB#1), and are not asked for until opened. Rows keep the server's order (no client
// re-sort). The Cash & burn tab lists the small companies (nano, micro, small and every unknown cap) with a quiet
// approximate cap and tier, smallest first, and folds the mid and large ones into one quiet card below (WB#2: an
// explicit, reversible fold, never a removal). The Audit findings card also carries the share-count audit's stored run
// (AuditRun.tsx): when it last ran, the values that may show a wrong number (owed, with "Raise as findings") and two
// quiet folds; its header counts its open findings plus those values.

const DAY_MS = 86_400_000;

/** Synthetic flag slug the server accepts for a newer filing waiting beside a shown value. */
export const NEWER_FILING_FLAG = "newer-filing";
/** Synthetic flag slug for a share count shown past the age limit (18 months): it stays shown and waits for review. */
export const PAST_AGE_LIMIT_FLAG = "past-age-limit";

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
  const why = aged.stale_reason ? ` (reason: ${reasonWords(aged.stale_reason)})` : "";
  return (
    `${prefix}${valueWords("shares_outstanding", aged.value)}, dated ${day(aged.value.valid_from)}, is ` +
    `${aged.age_days} days old, past the ${aged.limit_days}-day limit; it stays shown until a newer count${why}`
  );
}

/** User-flag count inside the User flags card: count only, never whose or what note. */
export function openFlagCountWords(n: number): string {
  return n === 1 ? "1 open flag" : `${n} open flags`;
}

/** Audit-finding count inside the Audit findings card: a count only. */
export function openFindingCountWords(n: number): string {
  return n === 1 ? "1 open finding" : `${n} open findings`;
}

/** An audit finding on a share count since replaced, in words: the value it was about and the value shown now. It
 *  stays open (never closed or dropped by the system); it is listed quietly, never owed (WB#2, WB#3). */
export function supersededWords(f: PlatformSupersededFindingOut): string {
  const was = f.seen_value
    ? `${valueWords("shares_outstanding", f.seen_value)}, dated ${day(f.seen_value.valid_from)}`
    : "a value no longer on file";
  const now = f.shown_value
    ? `${valueWords("shares_outstanding", f.shown_value)}, dated ${day(f.shown_value.valid_from)}`
    : "no share count";
  return `a finding raised ${day(f.opened_at)} about ${was}; shown now: ${now}`;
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

/** A row's open flags and findings on each value (a count only): the rest of each total is on the share count. */
function openOn(item: PlatformQueueItemOut) {
  const flagsCash = item.open_flags_cash_burn ?? 0;
  const findingsCash = item.open_findings_cash_burn ?? 0;
  return {
    flagsShares: Math.max(0, (item.open_flags ?? 0) - flagsCash),
    findingsShares: Math.max(0, (item.open_findings ?? 0) - findingsCash),
    flagsCash,
    findingsCash,
  };
}

function rowWaits(item: PlatformQueueItemOut, section: PlatformQueueSection): string[] {
  const on = openOn(item);
  if (section === "user_flags") {
    return on.flagsShares > 0 ? [openFlagCountWords(on.flagsShares)] : [];
  }
  if (section === "audit_findings") {
    return on.findingsShares > 0 ? [openFindingCountWords(on.findingsShares)] : [];
  }
  if (section === "superseded_findings") {
    return (item.superseded_findings ?? []).map(supersededWords);
  }
  if (section === "cash_burn") {
    // a flag or a finding about the cash and burn lists here, never on Facts & flags
    const waits = item.cash_burn ? [waitingWords("cash_burn", item.cash_burn, false)] : [];
    if (on.flagsCash > 0) waits.push(flagCountWords(on.flagsCash));
    if (on.findingsCash > 0) waits.push(findingCountWords(on.findingsCash));
    return waits;
  }
  if (section === "shares_outstanding") {
    const waits = item.shares ? [waitingWords("shares_outstanding", item.shares, false)] : [];
    if (item.aged_shares) waits.push(agedWords(item.aged_shares, false));
    return waits;
  }
  // Mixed list (folded Discovered-pen-only view): keep the type prefixes so each item says what waits. Facts &
  // flags' fold ("facts") leaves the cash and burn out: it waits on the Cash & burn tab.
  const facts = section === "facts";
  const waits: string[] = [];
  if (item.shares) waits.push(waitingWords("shares_outstanding", item.shares, true));
  if (item.aged_shares) waits.push(agedWords(item.aged_shares, true));
  if (item.cash_burn && !facts) waits.push(waitingWords("cash_burn", item.cash_burn, true));
  // a count only (never whose or what note); a company with only a flag has no candidate words, just this
  const nFlags = facts ? on.flagsShares : (item.open_flags ?? 0);
  const nFindings = facts ? on.findingsShares : (item.open_findings ?? 0);
  if (nFlags > 0) waits.push(flagCountWords(nFlags));
  if (nFindings > 0) waits.push(findingCountWords(nFindings));
  return waits;
}

/** A row's approximate market cap and its tier, quiet; an unknown cap says so (display only, never a call input). */
function CapCell({ item }: { item: PlatformQueueItemOut }) {
  const tier = item.cap_tier ?? null;
  const cap = item.cap_usd ?? null;
  if (tier == null || cap == null) {
    // the specific reason the cap rule gave, in words: the short phrase shown, the full reason on hover
    const why = capUnknownWords(item.cap_gap, item.cap_note);
    return (
      <td className="sf-col-cap" data-testid="sf-cap" title={why ? `${why.lead}: ${why.full}` : "market cap unknown"}>
        size unknown
        {why && (
          <span className="cf-quiet" data-testid="sf-cap-why">
            {" "}
            ({why.short})
          </span>
        )}
      </td>
    );
  }
  return (
    <td className="sf-col-cap" data-testid="sf-cap" title="approximate market cap: the latest close times the share count shown">
      <span className="sf-tier" data-testid="sf-tier">
        {tier}
      </span>
      ~{formatMarketCap(cap)}
    </td>
  );
}

function Row({
  item,
  section,
  asof,
  back,
  now,
  left,
  selected,
  nav,
}: {
  item: PlatformQueueItemOut;
  section: PlatformQueueSection;
  asof: string | null;
  /** this Admin view, so the company page's "Back to Admin" returns to it */
  back: string;
  now: number;
  /** why the row is no longer on the server's page (held, grayed); null while it is */
  left: LeftReason | null;
  selected: boolean;
  nav: RowNavProps;
}) {
  const waits = rowWaits(item, section);
  // the share-count sections and the mixed pen list; never a cash-and-burn or user-flag row (a count only). A HELD
  // row (it left the page: decided just now, or moved) carries the item it last had, and so a comparison about a
  // value that may no longer be shown: it shows no badge and no fold, never a stale "21.7% above"
  const vendor =
    left || section === "cash_burn" || section === "user_flags" || section === "superseded_findings"
      ? null
      : (item.vendor_check ?? null);
  // a plain click opens the side panel (the row's click); a modified click opens the full page in a new tab
  const href = companyFactsPath(item.security_id, asof, back);
  return (
    <tr
      {...nav}
      className={`sf-row${item.pen_only ? " sf-pen" : ""}${left ? " sf-left" : ""}${selected ? " sel" : ""}`}
      data-testid="sf-row"
      data-pen={item.pen_only ? "true" : undefined}
      data-left={left ?? undefined}
    >
      <td className="sf-col-ticker">
        <Link to={href} className="sf-ticker-link" onClick={panelLinkClick}>
          {item.ticker ?? "—"}
        </Link>
      </td>
      <td className="sf-col-company">
        <Link to={href} className="sf-company-link" onClick={panelLinkClick}>
          {item.name ?? ""}
        </Link>
      </td>
      <td className="sf-col-cards" title={`on ${item.cards} ${plural(item.cards, "card", "cards")}`}>
        {item.cards}
      </td>
      {section === "cash_burn" && <CapCell item={item} />}
      <td className="sf-col-details">
        <span className="sf-what">{waits.join(" · ")}</span>
        {/* Massive.com's reference, on a share-count row that has a reading: quiet and folded; the badge only when
            the count shown differs (WB#3) */}
        {vendor && (
          <>
            {" "}
            <GapBadge v={vendor} />
            <VendorEvidence v={vendor} inRow />
          </>
        )}
      </td>
      <td className="sf-col-wait" title={`since ${day(item.waiting_since)}`}>
        {/* quiet, like the row: the gray says it left; the words say why (WB#2, WB#3) */}
        {left ? <span data-testid="sf-left">{leftWords(left)}</span> : waitedWords(item.waiting_since, now)}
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


/** This Admin view as a path (path and search): the return address a company link carries. */
function useHere(): string {
  const loc = useLocation();
  return loc.pathname + loc.search;
}

/** One paged, sortable table slice of the queue under one card's view (pen, section, flag, sort, order, page, size).
 *  Its rows are HELD until the view changes (heldRows.ts): a row a decision took off the page stays, grayed. A view
 *  that arrives with no rows on a page past the first (a stale link, a reload, a page the data moved out from under)
 *  steps back to the last page that has rows rather than showing nothing. A row opens the company in the side panel;
 *  ↑ / ↓ step through this card's rows (panelRows.ts). */
function QueuePageTable({
  card,
  pen,
  section,
  view,
  onView,
  fallbackTotal,
  onClearFlag,
  asof,
  sizeGroup = "all",
}: {
  card: CardKey;
  pen: PlatformQueuePen;
  section: PlatformQueueSection;
  view: QueueView;
  onView: (v: QueueView) => void;
  fallbackTotal: number;
  onClearFlag?: () => void;
  asof: string | null;
  sizeGroup?: PlatformQueueSizeGroup;
}) {
  const offset = offsetOf(view);
  const q = usePlatformQueue(
    offset,
    pen,
    true,
    section,
    view.flag,
    view.sort,
    view.order,
    view.size,
    sizeGroup,
  );
  const here = useHere();
  const items = q.data?.items ?? [];
  const listTotal = !q.data
    ? fallbackTotal
    : pen === "only"
      ? (q.data.pen_only_total ?? fallbackTotal)
      : pen === "after"
        ? (q.data.total ?? fallbackTotal)
        : Math.max(0, (q.data.total ?? 0) - (q.data.pen_only_total ?? 0));
  const viewKey = JSON.stringify([pen, section, sizeGroup, view]);
  const { rows, seeded } = useHeldRows(viewKey, q.data?.items, Boolean(q.data && !q.isPlaceholderData));
  const ids = rows.map((r) => r.item.security_id);
  const nav = useRowNav({
    card,
    ids,
    viewKey,
    seeded,
    page: {
      offset,
      size: view.size,
      total: listTotal,
      onOffset: (o) => onView({ ...view, page: pageAt(o, view.size) }),
    },
  });

  const arrivedEmpty = seeded && rows.length === 0 && offset > 0;
  useEffect(() => {
    if (!arrivedEmpty) return;
    const last = lastPage(listTotal, view.size);
    onView({ ...view, page: last < view.page ? last : Math.max(1, view.page - 1) });
  }, [arrivedEmpty, listTotal, view, onView]);

  if (q.isError) {
    return (
      <div className="adm-err" data-testid="sf-error">
        {errText(q.error)}
      </div>
    );
  }
  if (!q.data) return q.isLoading ? <div className="adm-sub">Reading the queue…</div> : null;

  if (rows.length === 0 && offset === 0) {
    return view.flag && onClearFlag ? (
      <div className="adm-sub">
        No companies match this flag.{" "}
        <button type="button" className="adm-linkbtn" onClick={onClearFlag}>
          Show all
        </button>
      </div>
    ) : (
      <div className="adm-sub">Nothing waits here now.</div>
    );
  }

  const now = Date.now();
  const onSort = (col: PlatformQueueSort) => onView(sortedQueueView(view, col));
  return (
    <>
      <div className="adm-tblscroll">
        <table ref={nav.tableRef} className="sf-table" data-testid={pen === "only" ? "sf-pen-list" : "sf-queue"}>
          <thead>
            <tr>
              <SortHeader col="ticker" label="Ticker" className="sf-col-ticker" sort={view.sort} order={view.order} onSort={onSort} />
              <SortHeader col="name" label="Company" className="sf-col-company" sort={view.sort} order={view.order} onSort={onSort} />
              <SortHeader col="cards" label="Cards" className="sf-col-cards" sort={view.sort} order={view.order} onSort={onSort} />
              {section === "cash_burn" && (
                <SortHeader col="size" label="Size (approx.)" className="sf-col-cap" sort={view.sort} order={view.order} onSort={onSort} />
              )}
              <th scope="col" className="sf-col-details">
                Details
              </th>
              <SortHeader col="waiting" label="Waiting" className="sf-col-wait" sort={view.sort} order={view.order} onSort={onSort} />
            </tr>
          </thead>
          <tbody>
            {rows.map(({ item, left }) => (
              <Row
                key={item.security_id}
                item={item}
                section={section}
                asof={asof}
                back={here}
                now={now}
                left={left}
                selected={nav.isSelected(item.security_id)}
                nav={nav.rowProps(item.security_id)}
              />
            ))}
          </tbody>
        </table>
      </div>
      <Pager
        offset={offset}
        size={view.size}
        total={listTotal}
        shown={items.length}
        onPage={(o) => onView({ ...view, page: pageAt(o, view.size) })}
        onSize={(size) => onView({ ...view, size, page: pageAt(offset, size) })}
        testId="sf"
      />
    </>
  );
}

/** One queue card's view, read from and written to the URL. */
function useQueueView(
  card: CardKey,
  withFlag: boolean,
  defaultSort: PlatformQueueSort = "cards",
): [QueueView, (v: QueueView) => void] {
  const [sp, write] = useAdminParams();
  const view = readQueueView(sp, card, withFlag, defaultSort);
  const onView = useCallback(
    (v: QueueView) => write(queueViewEntries(card, v, defaultSort)),
    [write, card, defaultSort],
  );
  return [view, onView];
}

/** One queue section as its own `.adm-card` (Share count, User flags, Audit findings, or Cash and burn), carrying
 *  one loud count in
 *  its `.adm-h` header, optional reversible flag filter pills, sortable columns, and an independent pager. */
function QueueSectionCard({
  card,
  section,
  title,
  testId,
  sectionTotal,
  flagCounts,
  asof,
  sizeGroup = "all",
  owedTotal,
  lead,
  children,
}: {
  card: CardKey;
  section: Exclude<PlatformQueueSection, "all" | "facts" | "superseded_findings">;
  title: string;
  testId: string;
  sectionTotal: number;
  flagCounts?: PlatformQueueFlagCountOut[];
  asof: string | null;
  sizeGroup?: PlatformQueueSizeGroup;
  /** the header's owed count when the card owes more than its table lists (Audit findings: its open findings plus
   *  the share-count audit's must-see values); the table's own total otherwise */
  owedTotal?: number;
  /** content between the header and the table (the Audit findings card's audit run: its line and must-see list) */
  lead?: ReactNode;
  /** quiet content under the table (the Audit findings card's fold of findings on a value since replaced) */
  children?: ReactNode;
}) {
  const [view, onView] = useQueueView(
    card,
    section !== "user_flags" && section !== "audit_findings",
    section === "cash_burn" ? "size" : "cards",
  );
  // a size-grouped card (Cash & burn's small group) counts its pills over its own group: with a `size_group` the
  // server's flag counts are that group's, whatever the flag, sort, order, offset and page size asked for, so they
  // come from the card's own page read. This is the SAME query the table below makes (the same key: TanStack Query
  // sends one request for both), and it keeps the previous page's data while a new page loads, so the pills keep
  // their counts as the table keeps its rows
  const page = usePlatformQueue(
    offsetOf(view),
    "exclude",
    sizeGroup !== "all",
    section,
    view.flag,
    view.sort,
    view.order,
    view.size,
    sizeGroup,
  );
  const pillCounts =
    sizeGroup === "all"
      ? flagCounts
      : section === "cash_burn"
        ? page.data?.flag_counts?.cash_burn
        : page.data?.flag_counts?.shares_outstanding;
  const visibleFlags = (pillCounts ?? []).filter((f) => f.count > 0);
  const selectFlag = (f: string | null) => onView({ ...view, flag: f, page: 1 });
  const owed = owedTotal ?? sectionTotal;

  return (
    <section className="adm-card" data-testid={testId}>
      {/* one loud count per queue card in the title only (docs/ADMIN.md, invariant #7); a card the steward emptied
          this visit stays for its grayed rows, its count quiet */}
      <div className="adm-h">
        {title}
        {owed > 0 ? (
          <span
            className="adm-loud"
            data-testid={`${testId}-count`}
            title={`${owed} ${plural(owed, "company awaits", "companies await")} you`}
          >
            {owed} owed
          </span>
        ) : (
          <span className="adm-sub" data-testid={`${testId}-count`}>
            nothing owed now
          </span>
        )}
      </div>
      {lead}
      {visibleFlags.length > 0 && (
        <div
          className="sf-pills"
          role="group"
          aria-label={`Filter ${title.toLowerCase()} by flag`}
          data-testid={`${testId}-pills`}
        >
          <button
            type="button"
            className={`sf-pill${view.flag === null ? " on" : ""}`}
            aria-pressed={view.flag === null}
            data-testid="sf-pill-all"
            onClick={() => selectFlag(null)}
          >
            All <span className="sf-pill-n">{sectionTotal}</span>
          </button>
          {visibleFlags.map((fc) => {
            const on = view.flag === fc.flag;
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
        card={card}
        pen="exclude"
        section={section}
        view={view}
        onView={onView}
        fallbackTotal={sectionTotal}
        onClearFlag={() => selectFlag(null)}
        asof={asof}
        sizeGroup={sizeGroup}
      />
      {children}
    </section>
  );
}

/** The Audit findings card's quiet fold: the companies whose open audit finding is about a share count since
 *  replaced (the value it was about and the value shown now). Collapsed by default with its count, muted, never a
 *  badge and never owed (WB#3); the findings stay open and listed, and each one is closed on the company page by
 *  the same buttons as any finding (WB#2). Asked for only when opened. */
function SupersededFold({ total, asof }: { total: number; asof: string | null }) {
  const [sp, write] = useAdminParams();
  const open = readOpen(sp, "afs");
  const [view, onView] = useQueueView("afs", false, "waiting");
  if (total <= 0) return null;
  return (
    <div className="sf-pen-block adm-quiet" data-testid="sf-superseded">
      <button
        type="button"
        className="adm-linkbtn"
        data-testid="sf-superseded-toggle"
        aria-expanded={open}
        onClick={() => write(openEntries("afs", !open))}
      >
        On a value since replaced ({total}): {open ? "hide" : "show"}
      </button>
      {open && (
        <QueuePageTable
          card="afs"
          pen="after"
          section="superseded_findings"
          view={view}
          onView={onView}
          fallbackTotal={total}
          asof={asof}
        />
      )}
    </div>
  );
}

/** Folded Discovered-pen-only table: asked for only when opened. On Facts & flags it is the mixed list (section
 *  "facts", type prefixes kept, cash and burn left out); on Cash & burn it is that section's pen-only companies. */
function PenQueueTable({
  total,
  asof,
  section,
}: {
  total: number;
  asof: string | null;
  section: PlatformQueueSection;
}) {
  const [view, onView] = useQueueView("pen", false, section === "cash_burn" ? "size" : "cards");
  return (
    <QueuePageTable
      card="pen"
      pen="only"
      section={section}
      view={view}
      onView={onView}
      fallbackTotal={total}
      asof={asof}
    />
  );
}

/** The quiet folded card of the companies held only in a Discovered pen (asked for only when opened, WB#1). */
function PenCard({ penTotal, asof, section }: { penTotal: number; asof: string | null; section: PlatformQueueSection }) {
  const [sp, write] = useAdminParams();
  const showPen = readOpen(sp, "pen");
  if (penTotal <= 0) return null;
  return (
    <section className="adm-card" data-testid="sf-pen-card">
      <div className="sf-pen-block">
        <button
          type="button"
          className="adm-linkbtn"
          data-testid="sf-pen-toggle"
          aria-expanded={showPen}
          onClick={() => write(openEntries("pen", !showPen))}
        >
          {penTotal} more {plural(penTotal, "is", "are")} only in a Discovered pen: {showPen ? "hide" : "show"}
        </button>
        {showPen && <PenQueueTable total={penTotal} asof={asof} section={section} />}
      </div>
    </section>
  );
}

/** Which part of the queue an Admin tab shows: Facts & flags (share counts, user flags, audit findings) or Cash &
 *  burn (the cash and burn values). */
export type SharedFactsScope = "facts" | "cash_burn";

/** The quiet folded card of the mid and large companies waiting on cash and burn (Cash & burn tab): asked for only
 *  when opened, the same rows and actions inside (WB#2: an explicit, reversible fold; WB#3: no loud count). */
function RestCard({ restTotal, asof }: { restTotal: number; asof: string | null }) {
  const [sp, write] = useAdminParams();
  const open = readOpen(sp, "cbr");
  const [view, onView] = useQueueView("cbr", false, "size");
  if (restTotal <= 0) return null;
  return (
    <section className="adm-card" data-testid="sf-rest-card">
      <div className="sf-pen-block">
        <button
          type="button"
          className="adm-linkbtn"
          data-testid="sf-rest-toggle"
          aria-expanded={open}
          onClick={() => write(openEntries("cbr", !open))}
        >
          {restTotal} mid and large {plural(restTotal, "company", "companies")}: not needed for runway or
          cash-above-market-cap questions: {open ? "hide" : "show"}
        </button>
        {open && (
          <QueuePageTable
            card="cbr"
            pen="exclude"
            section="cash_burn"
            view={view}
            onView={onView}
            fallbackTotal={restTotal}
            asof={asof}
            sizeGroup="rest"
          />
        )}
      </div>
    </section>
  );
}

/** The Cash & burn tab: the Cash and burn card (the small companies: nano, micro, small and every unknown cap,
 *  smallest first), with the company search above it, the quiet fold of the mid and large ones and its own pen-only
 *  fold. Its head read is the section's own (its total, pen-only total and size counts); the card's count is the
 *  small group's, the tab's badge the whole section's. Always one card once read: "nothing owed now" in it is the
 *  calm state. */
function CashBurnQueue({ asof }: { asof: string | null }) {
  const panel = usePanel();
  // sorted by size, so the server reads the section's caps and states `size_counts` (null on a request that
  // neither sorts nor groups by size)
  const head = usePlatformQueue(0, "exclude", true, "cash_burn", null, "size");
  const count = head.data?.size_counts?.small_caps ?? 0;
  const restTotal = head.data?.size_counts?.rest ?? 0;
  const penTotal = head.data?.pen_only_total ?? 0;
  return (
    <div className="sf-stack" data-testid="adm-cash-burn">
      <div className="sf-search">
        <FactSearch asof={asof} onPick={(id) => panel.open(null, id)} />
      </div>
      {head.isError ? (
        <section className="adm-card">
          <div className="adm-h">Cash and burn</div>
          <div className="adm-err" data-testid="sf-error">
            {errText(head.error)}
          </div>
        </section>
      ) : !head.data ? (
        <section className="adm-card">
          <div className="adm-h">Cash and burn</div>
          <div className="adm-sub">Reading the queue…</div>
        </section>
      ) : (
        <QueueSectionCard
          card="cb"
          section="cash_burn"
          title="Cash and burn"
          testId="sf-section-cash-burn"
          sectionTotal={count}
          flagCounts={head.data.flag_counts?.cash_burn}
          asof={asof}
          sizeGroup="small_caps"
        />
      )}
      <RestCard restTotal={restTotal} asof={asof} />
      <PenCard penTotal={penTotal} asof={asof} section="cash_burn" />
    </div>
  );
}

/** The queue on one Admin tab: Facts & flags (the default) or Cash & burn. */
export function SharedFacts({ scope = "facts" }: { scope?: SharedFactsScope }) {
  const [sp] = useSearchParams();
  const asof = validAsof(sp.get(ASOF));
  return scope === "cash_burn" ? <CashBurnQueue asof={asof} /> : <FactsQueue asof={asof} />;
}

/** The Facts & flags tab's queue: Share count, User flags and Audit findings (cash and burn has its own tab). */
function FactsQueue({ asof }: { asof: string | null }) {
  const panel = usePanel();
  // The head read (section "facts": everything but cash and burn, each company once) excludes Discovered-pen-only
  // companies and shares its TanStack Query cache entry with useAdminOwed (both leave the page size and the size group
  // at their defaults). `section_counts` and `flag_counts` always cover all non-pen-only waiting companies; this tab
  // owes `section_counts.facts`, each company once (cash and burn is the Cash & burn tab's).
  const head = usePlatformQueue(0, "exclude", true, "facts");
  // the section's own pen-only count: a company waiting only on cash and burn folds on the Cash & burn tab alone
  const penTotal = head.data?.pen_only_total ?? 0;
  const sc = head.data?.section_counts;
  const fc = head.data?.flag_counts;
  const sharesCount = sc?.shares_outstanding ?? 0;
  const userFlagsCount = sc?.user_flags ?? 0;
  const findingsCount = sc?.audit_findings ?? 0;
  // audit findings on a share count since replaced: listed quietly on the Audit findings card, never owed
  const supersededCount = sc?.superseded_findings ?? 0;
  const cashBurnCount = sc?.cash_burn ?? 0;
  // the share-count audit's must-see values with no open finding (owed; `facts` counts each company once)
  const mustSeeCount = sc?.audit_must_see ?? 0;
  const audit = useAuditRun();
  // the audit's part of the card shows whenever it has anything to say: listed rows, a run that is missing, unreadable
  // or older than 4 days, or a read that failed. A fresh run that found nothing is the calm card's quiet line.
  const auditSays = auditHasNews(audit.data) || audit.isError || mustSeeCount > 0;
  const owed = sc?.facts ?? 0;
  // A card shown this visit stays until the page is left, even when its count reaches 0, so the rows the steward
  // just decided stay on screen, grayed (heldRows.ts); its count turns quiet. A fresh visit shows only non-empty ones.
  const [seen, setSeen] = useState<ReadonlySet<string>>(() => new Set());
  const nonEmpty = [
    sharesCount > 0 && "shares_outstanding",
    userFlagsCount > 0 && "user_flags",
    findingsCount > 0 && "audit_findings",
  ].filter((s): s is string => Boolean(s));
  if (nonEmpty.some((s) => !seen.has(s))) setSeen(new Set([...seen, ...nonEmpty]));
  const shows = (section: string, count: number) => count > 0 || seen.has(section);
  const showSectionCards = Boolean(
    head.data && (owed > 0 || seen.size > 0 || supersededCount > 0 || auditSays),
  );
  // cash and burn waits on its own tab: said quietly here, as a link, so nothing seems to vanish (WB#2)
  const elsewhere =
    cashBurnCount > 0 ? (
      <div className="adm-sub" data-testid="sf-cash-elsewhere">
        {cashBurnCount} {plural(cashBurnCount, "company waits", "companies wait")} on cash and burn:{" "}
        <Link className="adm-link" to={adminTabPath("cash-burn", asof)}>
          open {adminTabLabel("cash-burn")}
        </Link>
      </div>
    ) : null;
  // the search opens the company in the side panel, from no list (nothing to step through)
  const search = <FactSearch asof={asof} onPick={(id) => panel.open(null, id)} />;

  return (
    <div className="sf-stack" data-testid="adm-shared-facts">
      {showSectionCards ? (
        <>
          <div className="sf-search">
            {search}
          </div>
          {shows("shares_outstanding", sharesCount) && (
            <QueueSectionCard
              card="sc"
              section="shares_outstanding"
              title="Share count"
              testId="sf-section-shares"
              sectionTotal={sharesCount}
              flagCounts={fc?.shares_outstanding}
              asof={asof}
            />
          )}
          {shows("user_flags", userFlagsCount) && (
            <QueueSectionCard
              card="uf"
              section="user_flags"
              title="User flags"
              testId="sf-section-user-flags"
              sectionTotal={userFlagsCount}
              asof={asof}
            />
          )}
          {(shows("audit_findings", findingsCount) || supersededCount > 0 || auditSays) && (
            <QueueSectionCard
              card="af"
              section="audit_findings"
              title="Audit findings"
              testId="sf-section-audit-findings"
              sectionTotal={findingsCount}
              owedTotal={findingsCount + mustSeeCount}
              asof={asof}
              lead={
                <>
                  <AuditSummary />
                  <MustSeeList />
                </>
              }
            >
              <SupersededFold total={supersededCount} asof={asof} />
              <AuditFolds />
            </QueueSectionCard>
          )}
          {elsewhere}
          <VendorDisagrees />
          <ReplacedValues />
        </>
      ) : (
        <section className="adm-card">
          <div className="adm-h">Shared facts</div>
          {head.isError ? (
            <div className="adm-err" data-testid="sf-error">
              {errText(head.error)}
            </div>
          ) : !head.data ? (
            <div className="adm-sub">Reading the queue…</div>
          ) : (
            <div className="adm-line adm-quiet">Nothing awaits you here</div>
          )}
          {head.data && <AuditSummary className="adm-sub adm-quiet" />}
          {elsewhere}
          {search}
        </section>
      )}
      {/* with no queue card on screen the card still shows, under the calm one: it is its own read */}
      {!showSectionCards && <VendorDisagrees />}
      {!showSectionCards && <ReplacedValues />}

      <PenCard penTotal={penTotal} asof={asof} section="facts" />
    </div>
  );
}
