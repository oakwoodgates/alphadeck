import { useCallback, useEffect } from "react";
import { Link, useLocation } from "react-router";

import {
  usePlatformCoverage,
  type PlatformCoverageItemOut,
  type PlatformCoverageSort,
  type PlatformCoverageState,
  type PlatformCoverageStateCountsOut,
  type PlatformCoverageValueOut,
  type PlatformFactType,
  type PlatformQueueOrder,
} from "../api/hooks";
import { ASOF, companyFactsPath, validAsof } from "../nav";
import { errText } from "../workbench/format";
import { FACT_TITLE, day, findingCountWords, flagCountWords, fmtInt, statusWords, whoWords } from "./factWords";
import { leftWords, useHeldRows, type LeftReason } from "./heldRows";
import { Pager } from "./Pager";
import { panelLinkClick, useRowNav, type RowNavProps } from "./panelRows";
import {
  coverageViewEntries,
  lastPage,
  offsetOf,
  openEntries,
  pageAt,
  readCoverageView,
  readOpen,
  sortedCoverageView,
  useAdminParams,
  type CoverageFilter,
  type CoverageView,
} from "./queueView";

// Fact Coverage, the card under Shared facts on Admin /admin/facts-flags (docs/PLATFORM_VALUES.md, "Fact Coverage"):
// where the shared facts stand. One row per company on at least one live card in any workspace, with the state of
// its share count and of its cash and burn in the company page's own words (factWords.ts). A READ only; every row
// links to the company page, where the decisions are made. QUIET throughout (invariant 7, WB#3): nothing here is
// owed (what is owed is the queue above), so no state is loud and the tab carries no badge for it. Closed until
// opened, so the read over every company is asked for only when wanted; the filter pills and the sort are reversible
// in one click (WB#1). Rows keep the server's order (no client re-sort). The open state, the filter, the sort, the
// page and the page size live in the URL (queueView.ts, card `fc`), so Back, a reload and a shared link restore them.

const TYPES: PlatformFactType[] = ["shares_outstanding", "cash_burn"];

/** The filter pills, in reading order, with the words the steward's pages already use for each state. */
const STATES: { state: PlatformCoverageState; label: string }[] = [
  { state: "from_filing", label: "from the filing" },
  { state: "verified", label: "verified" },
  { state: "awaiting_steward", label: "awaiting you" },
  { state: "no_value", label: "no value" },
  { state: "pending", label: "newer filing waiting" },
];

const plural = (n: number, one: string, many: string) => (n === 1 ? one : many);

/** One value of a row, in words: its state, who set it, its date and age, a newer filing waiting beside it, a pin,
 *  its open flags from users and its open audit findings (counts only). */
export function coverageWords(v: PlatformCoverageValueOut): string {
  const parts = [statusWords(v).label];
  if (v.valid_from) {
    parts.push(whoWords(v.ratified_by));
    const age = v.age_days ?? 0;
    parts.push(`dated ${day(v.valid_from)}, ${fmtInt(age)} ${plural(age, "day", "days")} old`);
  }
  if (v.pending) parts.push("a newer filing waits");
  if (v.pinned) parts.push("held by your pin");
  if (v.open_flags > 0) parts.push(flagCountWords(v.open_flags));
  if ((v.open_findings ?? 0) > 0) parts.push(findingCountWords(v.open_findings ?? 0));
  return parts.join(" · ");
}

/** "312 companies on at least one live card, 18 of them only in a Discovered pen": what every count rests on. */
export function restsOnWords(companies: number, penOnly: number): string {
  const base = `${fmtInt(companies)} ${plural(companies, "company", "companies")} on at least one live card`;
  return penOnly > 0 ? `${base}, ${fmtInt(penOnly)} of them only in a Discovered pen` : base;
}

type Filter = CoverageFilter;

function StatePills({
  factType,
  counts,
  filter,
  onFilter,
}: {
  factType: PlatformFactType;
  counts: PlatformCoverageStateCountsOut;
  filter: Filter;
  onFilter: (f: Filter) => void;
}) {
  return (
    <div
      className="sf-pills"
      role="group"
      aria-label={`Filter by the state of the ${FACT_TITLE[factType].toLowerCase()}`}
      data-testid={`fc-pills-${factType}`}
    >
      <span className="adm-sub">{FACT_TITLE[factType]}</span>
      {STATES.map(({ state, label }) => {
        const on = filter?.value === factType && filter.state === state;
        return (
          <button
            key={state}
            type="button"
            className={`sf-pill${on ? " on" : ""}`}
            aria-pressed={on}
            data-testid={`fc-pill-${factType}-${state}`}
            onClick={() => onFilter(on ? null : { value: factType, state })}
          >
            {label} <span className="sf-pill-n">{counts[state]}</span>
          </button>
        );
      })}
    </div>
  );
}

function SortHeader({
  col,
  label,
  sort,
  order,
  onSort,
}: {
  col: PlatformCoverageSort;
  label: string;
  sort: PlatformCoverageSort;
  order: PlatformQueueOrder;
  onSort: (c: PlatformCoverageSort) => void;
}) {
  const active = sort === col;
  return (
    <th scope="col" aria-sort={!active ? "none" : order === "asc" ? "ascending" : "descending"}>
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

function Row({
  item,
  asof,
  back,
  left,
  selected,
  nav,
}: {
  item: PlatformCoverageItemOut;
  asof: string | null;
  back: string;
  /** why the row is no longer on the server's page (held, grayed: heldRows.ts); null while it is */
  left: LeftReason | null;
  selected: boolean;
  nav: RowNavProps;
}) {
  // a plain click opens the side panel (the row's click); a modified click opens the full page in a new tab
  const href = companyFactsPath(item.security_id, asof, back);
  return (
    <tr
      {...nav}
      className={`sf-row${item.pen_only ? " sf-pen" : ""}${left ? " sf-left" : ""}${selected ? " sel" : ""}`}
      data-testid="fc-row"
      data-left={left ?? undefined}
    >
      <td className="sf-col-ticker">
        <Link to={href} className="sf-ticker-link" onClick={panelLinkClick}>
          {item.ticker ?? "—"}
        </Link>
        {left ? (
          <div className="adm-sub" data-testid="fc-left">
            {leftWords(left)}
          </div>
        ) : null}
      </td>
      <td className="sf-col-company">
        <Link to={href} className="sf-company-link" onClick={panelLinkClick}>
          {item.name ?? ""}
        </Link>
      </td>
      <td
        className="sf-col-cards"
        title={`on ${item.cards} ${plural(item.cards, "card", "cards")}${item.pen_only ? ", only in a Discovered pen" : ""}`}
      >
        {item.cards}
        {item.pen_only ? <span className="adm-sub"> pen only</span> : null}
      </td>
      <td data-testid="fc-shares">{coverageWords(item.shares)}</td>
      <td data-testid="fc-cash-burn">{coverageWords(item.cash_burn)}</td>
    </tr>
  );
}

function CoverageBody({ asof }: { asof: string | null }) {
  const [sp, write] = useAdminParams();
  const view = readCoverageView(sp);
  const onView = useCallback((v: CoverageView) => write(coverageViewEntries(v)), [write]);
  const loc = useLocation();
  const back = loc.pathname + loc.search;
  const offset = offsetOf(view);
  const filter = view.filter;
  const q = usePlatformCoverage(
    offset,
    filter?.state ?? null,
    filter?.value ?? "any",
    view.sort,
    view.order,
    true,
    view.size,
  );
  const total = q.data?.total ?? 0;
  const items = q.data?.items ?? [];
  // rows are held until the view changes, so a decision that takes a company out of a filtered view grays its row
  // instead of shifting the list (heldRows.ts); a row opens the side panel and ↑ / ↓ step (panelRows.ts)
  const viewKey = JSON.stringify(view);
  const { rows, seeded } = useHeldRows(viewKey, q.data?.items, Boolean(q.data && !q.isPlaceholderData));
  const nav = useRowNav({
    card: "fc",
    ids: rows.map((r) => r.item.security_id),
    viewKey,
    seeded,
    page: { offset, size: view.size, total, onOffset: (o) => onView({ ...view, page: pageAt(o, view.size) }) },
  });

  // a view that arrives with no rows on a page past the first steps back to the last page that has rows
  const arrivedEmpty = seeded && rows.length === 0 && offset > 0;
  useEffect(() => {
    if (!arrivedEmpty) return;
    const last = lastPage(total, view.size);
    onView({ ...view, page: last < view.page ? last : Math.max(1, view.page - 1) });
  }, [arrivedEmpty, total, view, onView]);

  if (q.isError) {
    return (
      <div className="adm-err" data-testid="fc-error">
        {errText(q.error)}
      </div>
    );
  }
  if (!q.data) return <div className="adm-sub">Reading the coverage…</div>;

  const d = q.data;
  const companies = d.totals?.companies ?? 0;
  const pick = (f: Filter) => onView({ ...view, filter: f, page: 1 });
  const onSort = (col: PlatformCoverageSort) => onView(sortedCoverageView(view, col));
  const { sort, order } = view;

  return (
    <>
      <div className="adm-line adm-quiet" data-testid="fc-rests-on">
        Rests on {restsOnWords(companies, d.totals?.pen_only ?? 0)}. Ages count to {d.market_day}.
      </div>
      {companies > 0 && (
        <>
          {TYPES.map((ft) => {
            const counts = d.totals?.[ft];
            return counts ? (
              <StatePills key={ft} factType={ft} counts={counts} filter={filter} onFilter={pick} />
            ) : null;
          })}
          {filter && (
            <div className="adm-sub" data-testid="fc-filter">
              Showing {total} {plural(total, "company", "companies")} whose{" "}
              {FACT_TITLE[filter.value].toLowerCase()} is{" "}
              {STATES.find((s) => s.state === filter.state)?.label}.{" "}
              <button type="button" className="adm-linkbtn" onClick={() => pick(null)}>
                show all
              </button>
            </div>
          )}
          <div className="adm-tblscroll">
            <table ref={nav.tableRef} className="sf-table" data-testid="fc-table">
              <thead>
                <tr>
                  <SortHeader col="ticker" label="Ticker" sort={sort} order={order} onSort={onSort} />
                  <SortHeader col="name" label="Company" sort={sort} order={order} onSort={onSort} />
                  <SortHeader col="cards" label="Cards" sort={sort} order={order} onSort={onSort} />
                  <SortHeader col="shares_age" label="Share count, by age" sort={sort} order={order} onSort={onSort} />
                  <SortHeader
                    col="cash_burn_age"
                    label="Cash and burn, by age"
                    sort={sort}
                    order={order}
                    onSort={onSort}
                  />
                </tr>
              </thead>
              <tbody>
                {rows.map(({ item, left }) => (
                  <Row
                    key={item.security_id}
                    item={item}
                    asof={asof}
                    back={back}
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
            total={total}
            shown={items.length}
            onPage={(o) => onView({ ...view, page: pageAt(o, view.size) })}
            onSize={(size) => onView({ ...view, size, page: pageAt(offset, size) })}
            testId="fc"
          />
        </>
      )}
    </>
  );
}

export function FactCoverage() {
  const [sp, write] = useAdminParams();
  const asof = validAsof(sp.get(ASOF));
  const open = readOpen(sp, "fc");
  return (
    <section className="adm-card" data-testid="adm-fact-coverage">
      <div className="adm-h">
        Fact coverage
        <button
          type="button"
          className="adm-linkbtn adm-h-tool"
          aria-expanded={open}
          data-testid="fc-toggle"
          onClick={() => write(openEntries("fc", !open))}
        >
          {open ? "hide" : "show"}
        </button>
      </div>
      <div className="adm-sub">
        Where the shared facts stand: every company on a live card, with the state of its share count and of its
        cash and burn. Nothing here is owed; what awaits you is in the queue above.
      </div>
      {open && <CoverageBody asof={asof} />}
    </section>
  );
}
