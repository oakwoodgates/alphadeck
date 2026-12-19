import { Link, useLocation } from "react-router";

import type { AdminSkipKindOut, AdminSkipRowOut, AdminSkipSort, AdminSkipsOut } from "../api/hooks";
import { useAdminSkipRows, useAdminSkips } from "../api/hooks";
import { ExternalLink, isSecLink } from "../components/ExternalLink";
import { companyFactsPath } from "../nav";
import { errText } from "../workbench/format";
import { Pager } from "./Pager";
import { pageAt, useAdminParams } from "./queueView";
import type { SkipView } from "./skipView";
import { openedSkipView, readSkipView, skipQuery, skipViewEntries, sortedSkipView } from "./skipView";

// The Issues tab's Skipped filings card (GET /admin/skips; docs/ADMIN.md "Skipped filings"): the filings the nightly
// legs could not use or rightly left to another company. READ-ONLY: no button changes data. One line per kind:
// how many stand and how many are new since the pass before. A NEW loss is the only loud thing (invariant 7, WB#3);
// a standing loss is plain and a correct skip is quiet, folded under its own heading. Opening a kind shows its list,
// filtered, sorted and paged on the server, with the view in the URL (skipView.ts). A company shows as ticker and
// CIK, never a card. A catch-up pass that walked only some theses holds only their skips: the card says so above
// every count and on the list, so a part never reads as the whole.

const plural = (n: number, one: string, many: string) => (n === 1 ? one : many);

/** The partial-pass flag: null for a whole pass. */
export function partialWords(d: Pick<AdminSkipsOut, "partial" | "theses_covered" | "theses_total">): string | null {
  if (!d.partial) return null;
  const of =
    d.theses_covered != null && d.theses_total != null ? `${d.theses_covered} of ${d.theses_total}` : "only some";
  return (
    `Partial pass: this catch-up walked ${of} theses, so the counts and lists hold only their skipped filings. ` +
    "The other theses' skips are not shown; the next full pass lists them all."
  );
}

/** "3 standing · 1 new", the new part only when there is one. */
export function countWords(k: Pick<AdminSkipKindOut, "total" | "new">): string {
  const parts = [`${k.total} standing`];
  if (k.new > 0) parts.push(`${k.new} new`);
  return parts.join(" · ");
}

function KindLine({
  k,
  open,
  onToggle,
}: {
  k: AdminSkipKindOut;
  open: boolean;
  onToggle: (kind: string | null) => void;
}) {
  const loud = k.tone === "loss" && k.new > 0;
  return (
    <li data-testid={`adm-skip-kind-${k.kind}`} data-loud={loud ? "true" : "false"}>
      <span className={loud ? "adm-loud" : k.tone === "loss" ? undefined : "adm-quiet"}>{k.label}</span>
      <span className="adm-sub"> · {countWords(k)}</span>
      {k.total > 0 && !k.rows_recorded && (
        <span className="adm-sub" data-testid="adm-skip-not-recorded">
          {" "}
          · the list starts with the next run
        </span>
      )}
      {k.total > 0 && k.rows_recorded && (
        <>
          {" · "}
          <button
            type="button"
            className="adm-minibtn"
            aria-expanded={open}
            data-testid={`adm-skip-toggle-${k.kind}`}
            onClick={() => onToggle(open ? null : k.kind)}
          >
            {open ? "hide list" : "show list"}
          </button>
        </>
      )}
      <div className="adm-sub">{k.detail}</div>
    </li>
  );
}

function SortHeader({
  col,
  label,
  view,
  onView,
}: {
  col: AdminSkipSort;
  label: string;
  view: SkipView;
  onView: (v: SkipView) => void;
}) {
  const active = view.sort === col;
  const ariaSort = !active ? "none" : view.dir === "asc" ? "ascending" : "descending";
  return (
    <th scope="col" aria-sort={ariaSort}>
      <button
        type="button"
        className={`sf-sort${active ? " on" : ""}`}
        data-testid={`adm-skip-sort-${col}`}
        onClick={() => onView(sortedSkipView(view, col))}
      >
        {label}
        {active && (
          <span className="sf-sort-arrow" aria-hidden="true">
            {view.dir === "asc" ? "▲" : "▼"}
          </span>
        )}
      </button>
    </th>
  );
}

function Row({ r, loss, here }: { r: AdminSkipRowOut; loss: boolean; here: string }) {
  return (
    <tr data-testid="adm-skip-row" data-new={r.new ? "true" : "false"}>
      <td>
        <Link className="adm-link" to={companyFactsPath(r.security_id, null, here)}>
          {r.ticker ?? r.security_id}
        </Link>
      </td>
      <td>{r.cik ?? "—"}</td>
      <td>{r.form ?? "—"}</td>
      <td>{r.filed ?? "—"}</td>
      <td>
        {isSecLink(r.filing_url) ? (
          <ExternalLink href={r.filing_url} title={r.filing_url ?? undefined}>
            {r.accession} ↗
          </ExternalLink>
        ) : (
          r.accession
        )}
      </td>
      {loss ? <td>{r.reason ?? "—"}</td> : <td>{r.other_cik ? `CIK ${r.other_cik}` : "—"}</td>}
      <td>{r.new ? <b>new</b> : ""}</td>
    </tr>
  );
}

function KindList({
  k,
  view,
  onView,
}: {
  k: AdminSkipKindOut;
  view: SkipView;
  onView: (v: SkipView) => void;
}) {
  const q = useAdminSkipRows(view.kind, skipQuery(view));
  const loc = useLocation();
  const here = loc.pathname + loc.search;
  const data = q.data;
  const loss = k.tone === "loss";
  const set = (over: Partial<SkipView>) => onView({ ...view, ...over, page: over.page ?? 1 });
  const filtered = Boolean(view.q || view.form || view.since || view.until || view.newOnly);
  return (
    <div className="adm-quietlist" data-testid="adm-skip-list">
      <div className="sf-filters" data-testid="adm-skip-filters">
        <label className="adm-sub">
          company{" "}
          <input
            type="search"
            value={view.q}
            maxLength={100}
            placeholder="ticker, CIK or accession"
            data-testid="adm-skip-q"
            onChange={(e) => set({ q: e.target.value })}
          />
        </label>{" "}
        <label className="adm-sub">
          form{" "}
          <select value={view.form} data-testid="adm-skip-form" onChange={(e) => set({ form: e.target.value })}>
            <option value="">any</option>
            {(data?.forms ?? []).map((f) => (
              <option key={f} value={f}>
                {f}
              </option>
            ))}
          </select>
        </label>{" "}
        <label className="adm-sub">
          filed from{" "}
          <input
            type="date"
            value={view.since}
            data-testid="adm-skip-since"
            onChange={(e) => set({ since: e.target.value })}
          />
        </label>{" "}
        <label className="adm-sub">
          to{" "}
          <input
            type="date"
            value={view.until}
            data-testid="adm-skip-until"
            onChange={(e) => set({ until: e.target.value })}
          />
        </label>{" "}
        <label className="adm-sub">
          <input
            type="checkbox"
            checked={view.newOnly}
            data-testid="adm-skip-new"
            onChange={(e) => set({ newOnly: e.target.checked })}
          />{" "}
          new only
        </label>
        {filtered && (
          <>
            {" "}
            <button
              type="button"
              className="adm-minibtn"
              data-testid="adm-skip-clear"
              onClick={() => onView(openedSkipView(view, view.kind))}
            >
              clear filters
            </button>
          </>
        )}
      </div>
      {data == null ? (
        q.isError ? (
          <div className="adm-err">The list is unavailable: {errText(q.error)}</div>
        ) : (
          <div className="adm-sub">loading…</div>
        )
      ) : (
        <>
          <div className="adm-sub" data-testid="adm-skip-matched">
            {filtered
              ? `${data.matched} of ${data.total} ${plural(data.total, "filing", "filings")} match`
              : `${data.total} ${plural(data.total, "filing", "filings")}`}
            {data.partial && " · from the walked theses only (partial pass)"}
            {(data.unreadable ?? 0) > 0 && ` · ${data.unreadable} stored ${plural(data.unreadable ?? 0, "row", "rows")} could not be read`}
          </div>
          <div className="adm-tblscroll">
            <table className="sf-table" data-testid="adm-skip-table">
              <thead>
                <tr>
                  <SortHeader col="company" label="Company" view={view} onView={onView} />
                  <SortHeader col="cik" label="CIK" view={view} onView={onView} />
                  <SortHeader col="form" label="Form" view={view} onView={onView} />
                  <SortHeader col="filed" label="Filed" view={view} onView={onView} />
                  <SortHeader col="accession" label="Accession" view={view} onView={onView} />
                  {loss ? (
                    <SortHeader col="reason" label="Why" view={view} onView={onView} />
                  ) : (
                    <SortHeader col="other_cik" label="Belongs to" view={view} onView={onView} />
                  )}
                  <SortHeader col="new" label="New" view={view} onView={onView} />
                </tr>
              </thead>
              <tbody>
                {data.rows.map((r) => (
                  <Row key={r.accession} r={r} loss={loss} here={here} />
                ))}
              </tbody>
            </table>
          </div>
          {data.rows.length === 0 && <div className="adm-sub">No filing matches these filters.</div>}
          <Pager
            offset={(view.page - 1) * view.size}
            size={view.size}
            total={data.matched}
            shown={data.rows.length}
            onPage={(offset) => set({ page: pageAt(offset, view.size) })}
            onSize={(size) => onView({ ...view, size, page: pageAt((view.page - 1) * view.size, size) })}
            testId="adm-skip"
          />
        </>
      )}
    </div>
  );
}

/** The card. Its own read (useAdminSkips), so it never waits on the status read. */
export function SkippedFilings() {
  const q = useAdminSkips();
  const [sp, write] = useAdminParams();
  const view = readSkipView(sp);
  const onView = (v: SkipView) => write(skipViewEntries(v));
  const onToggle = (kind: string | null) => onView(openedSkipView(view, kind));
  const data = q.data;
  let body;
  if (data == null) {
    body = q.isError ? (
      <div className="adm-err">Skipped filings unavailable: {errText(q.error)}</div>
    ) : (
      <div className="adm-sub">loading…</div>
    );
  } else if (data.asof == null) {
    body = <div className="adm-line adm-quiet">No live pass has recorded its skipped filings yet.</div>;
  } else {
    const kinds = data.kinds ?? [];
    const losses = kinds.filter((k) => k.tone === "loss");
    const correct = kinds.filter((k) => k.tone !== "loss");
    const open = kinds.find((k) => k.kind === view.kind && k.rows_recorded && k.total > 0) ?? null;
    const lines = (rows: AdminSkipKindOut[]) => (
      <ul className="adm-problems">
        {rows.map((k) => (
          <KindLine key={k.kind} k={k} open={open?.kind === k.kind} onToggle={onToggle} />
        ))}
      </ul>
    );
    const partial = partialWords(data);
    body = (
      <>
        <div className="adm-sub">From the {data.asof} pass; new means not skipped on the pass before.</div>
        {partial && (
          <div className="adm-line" data-testid="adm-skip-partial">
            {partial}
          </div>
        )}
        <div className="adm-line">Filings the platform is missing</div>
        {lines(losses)}
        {open && open.tone === "loss" && <KindList k={open} view={view} onView={onView} />}
        <div className="adm-line adm-quiet">Correct skips: filings that belong to another company</div>
        <div className="adm-quietrows">{lines(correct)}</div>
        {open && open.tone !== "loss" && <KindList k={open} view={view} onView={onView} />}
      </>
    );
  }
  return (
    <section className="adm-card" id="adm-skipped-filings" data-testid="adm-skipped-filings">
      <div className="adm-h">Skipped filings</div>
      {body}
    </section>
  );
}
