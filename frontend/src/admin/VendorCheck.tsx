import { Link, useLocation, useSearchParams } from "react-router";

import { useVendorDisagrees, type VendorDisagreeItemOut, type VendorShareCheckOut } from "../api/hooks";
import { ExternalLink } from "../components/ExternalLink";
import { ASOF, companyFactsPath, validAsof } from "../nav";
import { errText } from "../workbench/format";
import { Evidence, evidenceSummary } from "./fold";
import { Pager } from "./Pager";
import { panelLinkClick, useRowNav, type RowNavProps } from "./panelRows";
import { offsetOf, pageAt, pageEntries, readPage, useAdminParams } from "./queueView";
import {
  VENDOR_EVIDENCE_PART,
  comparisonLines,
  filingSearchWords,
  gapBadge,
  gapBadgeTitle,
  headerWords,
  headlineWords,
  neverRead,
  readingWords,
} from "./vendorWords";

// Massive.com's reference for a company's share count on the steward's screens (docs/VENDOR_SHARE_CHECK.md, "Where
// it shows"). Evidence only: nothing here writes, hides or removes a row (WB#2), and nothing is decided by it.
// - VendorEvidence: the fold "Evidence · Massive.com's reference" on a share-count row that has a reading, closed by
//   default like every Admin fold, holding quiet lines. No reading = no fold (never an agreement that was not
//   computed). After the comparison lines, FilingSearch: the filings the vendor's exact number appears in, as
//   links, in the same quiet text and with no badge (WB#3). Nothing when that number was never searched.
// - GapBadge: the one loud mark, only on a count shown that DIFFERS (WB#3); agreement is quiet text in the fold.
//   The card's headline never claims more than what was compared (vendorWords.ts, headlineWords).
// - VendorDisagrees: the "Massive.com disagrees" card on Facts & flags, its own read (the queue never waits for it).

/** "21.7% above Massive.com", only when the count shown differs; nothing otherwise. It is always about the VALUE
 *  SHOWN: its tooltip and accessible name say so in full, also on a row whose text describes a waiting candidate. */
export function GapBadge({ v }: { v: VendorShareCheckOut | null | undefined }) {
  const words = gapBadge(v);
  const full = gapBadgeTitle(v);
  return words && full ? (
    <span className="adm-badge b-gap" data-testid="vendor-gap" title={full} aria-label={full}>
      {words}
    </span>
  ) : null;
}

/** Where Massive.com's exact number appears in the company's own SEC filings: one quiet line, and for a number that
 *  was found, a link to each filing (through ExternalLink, as every data-fed link). It says the number appears
 *  there, never that it is a share count. Nothing when the number was never searched. */
function FilingSearch({ v }: { v: VendorShareCheckOut }) {
  const words = filingSearchWords(v);
  if (!words) return null;
  return (
    <div className="adm-sub" data-testid="vendor-filings" title={`Searched ${v.filing_search?.searched_on ?? ""}`}>
      {words.line}
      {words.links.map((link, i) => (
        <span key={link.key}>
          {i === 0 ? " " : " · "}
          <ExternalLink href={link.href} testId="vendor-filing">
            {link.label}
          </ExternalLink>
        </span>
      ))}
      {words.more ? ` ${words.more}` : ""}
    </div>
  );
}

/** The fold. Inside a clickable list row its clicks stay its own (`inRow`), so opening it does not open the panel. */
export function VendorEvidence({ v, inRow = false }: { v: VendorShareCheckOut | null | undefined; inRow?: boolean }) {
  if (!v) return null;
  const body = (
    <Evidence summary={evidenceSummary([VENDOR_EVIDENCE_PART])}>
      <div className="adm-sub" data-testid="vendor-reading">
        {readingWords(v)}
      </div>
      {comparisonLines(v).map((line) => (
        <div className="adm-sub" key={line} data-testid="vendor-line">
          {line}
        </div>
      ))}
      <FilingSearch v={v} />
    </Evidence>
  );
  return inRow ? (
    <div data-testid="vendor-evidence" onClick={(e) => e.stopPropagation()}>
      {body}
    </div>
  ) : (
    <div data-testid="vendor-evidence">{body}</div>
  );
}

function Row({
  item,
  href,
  selected,
  nav,
}: {
  item: VendorDisagreeItemOut;
  href: string;
  selected: boolean;
  nav: RowNavProps;
}) {
  return (
    <tr {...nav} className={`sf-row${selected ? " sel" : ""}`} data-testid="vd-row">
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
      <td className="sf-col-details">
        <GapBadge v={item.vendor_check} />
        <VendorEvidence v={item.vendor_check} inRow />
      </td>
    </tr>
  );
}

/** The "Massive.com disagrees" card: every company whose share count shown differs from Massive.com's latest stored
 *  reading, largest gap first. A row opens the company in the side panel (where Fix lives), its links the full
 *  page, like every queue card. The list is the server's, computed on each read: a company leaves it once its value
 *  is fixed. With no reading stored anywhere it says so in one quiet line, never "0 disagreements". */
export function VendorDisagrees() {
  const [sp, write] = useAdminParams();
  const [raw] = useSearchParams();
  const asof = validAsof(raw.get(ASOF));
  const loc = useLocation();
  const here = loc.pathname + loc.search;
  const view = readPage(sp, "vd");
  const offset = offsetOf(view);
  const q = useVendorDisagrees(offset, view.size);
  const d = q.data;
  const items = d?.items ?? [];
  const total = d?.total ?? 0;
  const onOffset = (o: number) => write(pageEntries("vd", { ...view, page: pageAt(o, view.size) }));
  const nav = useRowNav({
    card: "vd",
    ids: items.map((i) => i.security_id),
    viewKey: JSON.stringify(view),
    seeded: Boolean(d && !q.isPlaceholderData),
    page: { offset, size: view.size, total, onOffset },
  });

  // quiet until its own read answers: no empty card while it loads (the queue cards never wait for it)
  if (!d && !q.isError) return null;
  return (
    <section className="adm-card" data-testid="sf-section-vendor">
      <div className="adm-h">Massive.com disagrees</div>
      {q.isError ? (
        <div className="adm-err" data-testid="vd-error">
          {errText(q.error)}
        </div>
      ) : !d ? null : neverRead(d) ? (
        <div className="adm-line adm-quiet" data-testid="vd-never-read">
          No Massive.com share count has been read yet, so no stored share count has been checked against it.
        </div>
      ) : (
        <>
          <div className="adm-line" data-testid="vd-summary">
            {headlineWords(d, total, d.threshold_pct)}
          </div>
          <div className="adm-sub" data-testid="vd-header">
            {headerWords(d)}. Evidence only: Massive.com gives no date for its count and can be the stale side.
          </div>
          {items.length > 0 && (
            <div className="adm-tblscroll">
              <table ref={nav.tableRef} className="sf-table" data-testid="vd-list">
                <thead>
                  <tr>
                    <th scope="col" className="sf-col-ticker">
                      Ticker
                    </th>
                    <th scope="col" className="sf-col-company">
                      Company
                    </th>
                    <th scope="col" className="sf-col-details">
                      Gap
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {items.map((item) => (
                    <Row
                      key={item.security_id}
                      item={item}
                      href={companyFactsPath(item.security_id, asof, here)}
                      selected={nav.isSelected(item.security_id)}
                      nav={nav.rowProps(item.security_id)}
                    />
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <Pager
            offset={offset}
            size={view.size}
            total={total}
            shown={items.length}
            onPage={onOffset}
            onSize={(size) => write(pageEntries("vd", { size, page: pageAt(offset, size) }))}
            testId="vd"
          />
        </>
      )}
    </section>
  );
}
