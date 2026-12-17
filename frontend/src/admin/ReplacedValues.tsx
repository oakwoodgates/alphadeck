import { Link, useLocation, useSearchParams } from "react-router";

import { useReplacedStewardValues, type ReplacedStewardValueOut } from "../api/hooks";
import { ExternalLink } from "../components/ExternalLink";
import { ASOF, companyFactsPath, validAsof } from "../nav";
import { errText } from "../workbench/format";
import { FACT_TITLE, day, valueWords } from "./factWords";
import { Pager } from "./Pager";
import { panelLinkClick, useRowNav, type RowNavProps } from "./panelRows";
import { offsetOf, openEntries, pageAt, pageEntries, readOpen, readPage, useAdminParams } from "./queueView";

// "Replaced by a newer filing" on Facts & flags (docs/PLATFORM_VALUES.md, "The machine writer"): each value the
// steward set that the machine has since replaced from a newer filing. Approval settles a value for its filing; a
// pin holds it across filings. A READ only: nothing here writes. QUIET throughout (WB#3, invariant 7): the machine
// did what the rule says, so nothing is owed; the card is a collapsed fold with its count, shown only when there
// is something in it. A row opens the company in the side panel, where Fix and Pin live.

/** "replaced 2026-11-14": when the machine wrote the value that replaced the steward's. */
export function replacedWhen(r: ReplacedStewardValueOut): string {
  return `replaced ${day(r.machine.recorded_at)}`;
}

/** The steward's value in words: "30,000,000 shares as of 2026-06-30, by s@x.test". */
export function stewardWords(r: ReplacedStewardValueOut): string {
  const v = r.steward;
  return `${valueWords(r.fact_type, v, v.currency)} as of ${v.valid_from}, by ${v.ratified_by ?? "the steward"}`;
}

/** The machine's value in words: "31,000,000 shares as of 2026-09-30". */
export function machineWords(r: ReplacedStewardValueOut): string {
  const v = r.machine;
  return `${valueWords(r.fact_type, v, v.currency)} as of ${v.valid_from}`;
}

function Row({ r, href, selected, nav }: { r: ReplacedStewardValueOut; href: string; selected: boolean; nav: RowNavProps }) {
  return (
    <tr {...nav} className={`sf-row${selected ? " sel" : ""}`} data-testid="rv-row">
      <td className="sf-col-ticker">
        <Link to={href} className="sf-ticker-link" onClick={panelLinkClick}>
          {r.ticker ?? "—"}
        </Link>
      </td>
      <td className="sf-col-company">
        <Link to={href} className="sf-company-link" onClick={panelLinkClick}>
          {r.name ?? ""}
        </Link>
      </td>
      <td data-testid="rv-type">{FACT_TITLE[r.fact_type]}</td>
      <td data-testid="rv-was">{stewardWords(r)}</td>
      <td data-testid="rv-now">
        {machineWords(r)}
        {r.machine.source_ref && (
          <>
            {" · "}
            <span onClick={(e) => e.stopPropagation()}>
              <ExternalLink href={r.machine.source_ref} testId="rv-filing">
                filing
              </ExternalLink>
            </span>
          </>
        )}
      </td>
      <td className="adm-sub" data-testid="rv-when">
        {replacedWhen(r)}
      </td>
    </tr>
  );
}

/** The quiet card. Its own read (the queue cards never wait for it); nothing while it loads or when it is empty. */
export function ReplacedValues() {
  const [sp, write] = useAdminParams();
  const [raw] = useSearchParams();
  const asof = validAsof(raw.get(ASOF));
  const loc = useLocation();
  const here = loc.pathname + loc.search;
  const open = readOpen(sp, "rv");
  const view = readPage(sp, "rv");
  const offset = offsetOf(view);
  const q = useReplacedStewardValues(offset, view.size);
  const d = q.data;
  const items = d?.items ?? [];
  const total = d?.total ?? 0;
  const onOffset = (o: number) => write(pageEntries("rv", { ...view, page: pageAt(o, view.size) }));
  const nav = useRowNav({
    card: "rv",
    ids: [...new Set(items.map((i) => i.security_id))], // a company replaced on both values is one stop
    viewKey: JSON.stringify(view),
    seeded: Boolean(d && !q.isPlaceholderData),
    page: { offset, size: view.size, total, onOffset },
  });

  if (q.isError) {
    return (
      <section className="adm-card" data-testid="sf-section-replaced">
        <div className="adm-h">Replaced by a newer filing</div>
        <div className="adm-err" data-testid="rv-error">
          {errText(q.error)}
        </div>
      </section>
    );
  }
  if (!d || total === 0) return null;
  return (
    <section className="adm-card adm-quiet" data-testid="sf-section-replaced">
      <div className="sf-pen-block">
        <button
          type="button"
          className="adm-linkbtn"
          data-testid="rv-toggle"
          aria-expanded={open}
          onClick={() => write(openEntries("rv", !open))}
        >
          {total} {total === 1 ? "value you set was" : "values you set were"} replaced by a newer filing:{" "}
          {open ? "hide" : "show"}
        </button>
        {open && (
          <>
            <div className="adm-sub" data-testid="rv-rule">
              Approving settles a value for its filing; only a pin holds it against newer filings.
            </div>
            <div className="adm-tblscroll">
              <table ref={nav.tableRef} className="sf-table" data-testid="rv-list">
                <thead>
                  <tr>
                    <th scope="col" className="sf-col-ticker">
                      Ticker
                    </th>
                    <th scope="col" className="sf-col-company">
                      Company
                    </th>
                    <th scope="col">Value</th>
                    <th scope="col">You set</th>
                    <th scope="col">Now shown</th>
                    <th scope="col">When</th>
                  </tr>
                </thead>
                <tbody>
                  {items.map((r) => (
                    <Row
                      key={`${r.security_id}-${r.fact_type}`}
                      r={r}
                      href={companyFactsPath(r.security_id, asof, here)}
                      selected={nav.isSelected(r.security_id)}
                      nav={nav.rowProps(r.security_id)}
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
              onPage={onOffset}
              onSize={(size) => write(pageEntries("rv", { size, page: pageAt(offset, size) }))}
              testId="rv"
            />
          </>
        )}
      </div>
    </section>
  );
}
