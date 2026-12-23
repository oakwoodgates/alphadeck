import { Link, useLocation } from "react-router";

import type { AdminSkipKindOut, AdminSkipRowOut, AdminSkipSort, AdminSkipsOut } from "../api/hooks";
import { useAdminSkipRows, useAdminSkips } from "../api/hooks";
import { ExternalLink, isSecLink } from "../components/ExternalLink";
import { companyFactsPath } from "../nav";
import { errText } from "../workbench/format";
import { Pager } from "./Pager";
import { RunGapLine } from "./RunGapLine";
import { pageAt, useAdminParams } from "./queueView";
import type { SkipView } from "./skipView";
import { openedSkipView, readSkipView, skipQuery, skipViewEntries, sortedSkipView } from "./skipView";

// The Issues tab's Skipped filings card (GET /admin/skips; docs/ADMIN.md "Skipped filings"): the filings the nightly
// legs could not use or rightly left to another company. READ-ONLY: no button changes data. One line per kind:
// how many stand and how many are new since the pass before. A NEW loss is the only loud thing (invariant 7, WB#3);
// a standing loss is plain and a correct skip is quiet, folded under its own heading. Opening a kind shows its list,
// filtered, sorted and paged on the server, with the view in the URL (skipView.ts). A company shows as ticker and
// CIK, never a card. A catch-up pass that walked only some theses holds only their skips: the card says so above
// every count and on the list, so a part never reads as the whole. A kind whose `source` is "discovery" comes from
// the Build Studio runs instead of a pass: the listed companies they found that have no entry in the shared company
// list. It has its own heading and columns, and needs no pass to show. The other filers they found are one quiet
// count; when SEC's ticker file could not be read the card says so and shows no count as if it were zero. A kind whose
// `source` is "flags" is a data-flag input the nightly check could not read, so the company's flags say "could not
// read" too: its own heading, a line only for a kind with one, and a list by company and file. A kind whose `source`
// is "runs" is a job's newest run record that cannot be read now, listed by job and file: loud while there is one.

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

/** The discovery line's source: how many runs it covers and what new means there. */
export function discoveryWords(d: Pick<AdminSkipsOut, "discovery_runs" | "discovery_unreadable">): string {
  const n = d.discovery_runs ?? 0;
  const bad = d.discovery_unreadable ?? 0;
  if (n === 0 && bad === 0) return "No discovery run has recorded its list yet.";
  return (
    `From ${n} discovery ${plural(n, "run", "runs")}; new means first found by the newest run.` +
    (bad > 0 ? ` ${bad} stored ${plural(bad, "list or row", "lists or rows")} could not be read.` : "")
  );
}

/** The filers SEC's ticker file shows no ticker for: one count, nothing to do. Null when there are none. */
export function noTickerWords(d: Pick<AdminSkipsOut, "discovery_no_ticker" | "discovery_file_at">): string | null {
  const n = d.discovery_no_ticker ?? 0;
  if (n === 0) return null;
  const copy = d.discovery_file_at ? ` (copy of ${d.discovery_file_at.slice(0, 10)})` : "";
  return (
    `${n.toLocaleString("en-US")} other ${plural(n, "filer", "filers")} with no listed stock matched in SEC's ticker file${copy}: ` +
    "subsidiaries, private issuers, funds and people. Not listed here; nothing to do."
  );
}

/** SEC's ticker file could not be read, so nothing was sorted into listed or not. Null when it was read. */
export function uncheckedWords(d: Pick<AdminSkipsOut, "discovery_unchecked">): string | null {
  const n = d.discovery_unchecked ?? 0;
  if (n === 0) return null;
  return (
    `Could not check: SEC's ticker file is missing or unreadable, so ${n.toLocaleString("en-US")} ` +
    `${plural(n, "filer", "filers")} discovery found may include listed companies. ` +
    "The company-list refresh writes that file."
  );
}

/** The nightly check of the data flags' inputs: when it ran, and a newer check that failed. */
export function flagInputWords(d: Pick<AdminSkipsOut, "flag_inputs_asof" | "flag_inputs_error">, unread: boolean): string {
  const failed = d.flag_inputs_error ? ` The last run could not check: ${d.flag_inputs_error}` : "";
  if (!d.flag_inputs_asof) return `No live pass has checked them yet.${failed}`;
  const what = unread ? "new means not unread on the check before." : "every input was read.";
  return `From the ${d.flag_inputs_asof} pass; ${what}${failed}`;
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
  const loud = k.tone === "loss" && (k.source === "runs" ? k.total : k.new) > 0;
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

/** A company discovery found with no company-list entry: it has no page to link to, only its filing. */
function CompanyRow({ r }: { r: AdminSkipRowOut }) {
  return (
    <tr data-testid="adm-skip-row" data-new={r.new ? "true" : "false"}>
      <td>{r.name ?? "—"}</td>
      <td>{r.ticker ?? "—"}</td>
      <td>{r.cik ?? "—"}</td>
      <td>{r.found_by ?? "—"}</td>
      <td>{r.last_found ?? "—"}</td>
      <td>{r.form ?? "—"}</td>
      <td>{r.filed ?? "—"}</td>
      <td>
        {isSecLink(r.filing_url) ? (
          <ExternalLink href={r.filing_url} title={r.filing_url ?? undefined}>
            {r.accession} ↗
          </ExternalLink>
        ) : (
          (r.accession ?? "—")
        )}
      </td>
      <td>{r.new ? <b>new</b> : ""}</td>
    </tr>
  );
}

function Row({ r, loss, here }: { r: AdminSkipRowOut; loss: boolean; here: string }) {
  return (
    <tr data-testid="adm-skip-row" data-new={r.new ? "true" : "false"}>
      <td>
        {r.security_id ? (
          <Link className="adm-link" to={companyFactsPath(r.security_id, null, here)}>
            {r.ticker ?? r.security_id}
          </Link>
        ) : (
          (r.ticker ?? "—")
        )}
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

/** A data-flag input that could not be read. With no company it is a record every company's flags read. */
function FlagInputRow({ r, here }: { r: AdminSkipRowOut; here: string }) {
  return (
    <tr data-testid="adm-skip-row" data-new={r.new ? "true" : "false"}>
      <td>
        {r.security_id ? (
          <Link className="adm-link" to={companyFactsPath(r.security_id, null, here)}>
            {r.ticker ?? r.security_id}
          </Link>
        ) : (
          "not one company's"
        )}
      </td>
      <td>{r.cik ?? "—"}</td>
      <td>{r.source ?? "—"}</td>
      <td>{r.reason ?? "—"}</td>
      <td>{r.new ? <b>new</b> : ""}</td>
    </tr>
  );
}

/** A job's run record that could not be read, so the job's line shows the run before it. */
function RunFileRow({ r }: { r: AdminSkipRowOut }) {
  return (
    <tr data-testid="adm-skip-row">
      <td>{r.name ?? "—"}</td>
      <td>{r.last_found ?? "—"}</td>
      <td>{r.source ?? "—"}</td>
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
  const companies = k.source === "discovery";
  const inputs = k.source === "flags";
  const runFiles = k.source === "runs";
  const noun = (n: number) =>
    companies
      ? plural(n, "company", "companies")
      : inputs
        ? plural(n, "input", "inputs")
        : runFiles
          ? plural(n, "run record", "run records")
          : plural(n, "filing", "filings");
  const set = (over: Partial<SkipView>) => onView({ ...view, ...over, page: over.page ?? 1 });
  const filtered = Boolean(view.q || view.form || view.since || view.until || view.newOnly);
  return (
    <div className="adm-quietlist" data-testid="adm-skip-list">
      <div className="sf-filters" data-testid="adm-skip-filters">
        <label className="adm-sub">
          {runFiles ? "job" : "company"}{" "}
          <input
            type="search"
            value={view.q}
            maxLength={100}
            placeholder={
              companies
                ? "name, ticker or CIK"
                : inputs
                  ? "ticker, CIK or file"
                  : runFiles
                    ? "job or file"
                    : "ticker, CIK or accession"
            }
            data-testid="adm-skip-q"
            onChange={(e) => set({ q: e.target.value })}
          />
        </label>{" "}
        {!inputs && !runFiles && (
          <>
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
          </>
        )}
        {!runFiles && (
          <label className="adm-sub">
            <input
              type="checkbox"
              checked={view.newOnly}
              data-testid="adm-skip-new"
              onChange={(e) => set({ newOnly: e.target.checked })}
            />{" "}
            new only
          </label>
        )}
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
              ? `${data.matched} of ${data.total} ${noun(data.total)} match`
              : `${data.total} ${noun(data.total)}`}
            {data.partial && " · from the walked theses only (partial pass)"}
            {(data.unreadable ?? 0) > 0 && ` · ${data.unreadable} stored ${plural(data.unreadable ?? 0, "row", "rows")} could not be read`}
          </div>
          <div className="adm-tblscroll">
            <table className="sf-table" data-testid="adm-skip-table">
              <thead>
                {runFiles ? (
                  <tr>
                    <SortHeader col="name" label="Job" view={view} onView={onView} />
                    <SortHeader col="last_found" label="Run started" view={view} onView={onView} />
                    <SortHeader col="source" label="File" view={view} onView={onView} />
                  </tr>
                ) : (
                  <tr>
                    {companies && <SortHeader col="name" label="Name" view={view} onView={onView} />}
                    <SortHeader col="company" label={companies ? "Ticker" : "Company"} view={view} onView={onView} />
                    <SortHeader col="cik" label="CIK" view={view} onView={onView} />
                    {companies && (
                      <>
                        <SortHeader col="found_by" label="Found by" view={view} onView={onView} />
                        <SortHeader col="last_found" label="Last found" view={view} onView={onView} />
                      </>
                    )}
                    {inputs ? (
                      <SortHeader col="source" label="File or record" view={view} onView={onView} />
                  ) : (
                      <>
                        <SortHeader col="form" label="Form" view={view} onView={onView} />
                        <SortHeader col="filed" label="Filed" view={view} onView={onView} />
                        <SortHeader col="accession" label="Accession" view={view} onView={onView} />
                      </>
                    )}
                    {companies ? null : loss ? (
                      <SortHeader col="reason" label="Why" view={view} onView={onView} />
                  ) : (
                      <SortHeader col="other_cik" label="Belongs to" view={view} onView={onView} />
                    )}
                    <SortHeader col="new" label="New" view={view} onView={onView} />
                  </tr>
                )}
              </thead>
              <tbody>
                {data.rows.map((r) =>
                  companies ? (
                    <CompanyRow key={r.row_id} r={r} />
                  ) : inputs ? (
                    <FlagInputRow key={r.row_id} r={r} here={here} />
                  ) : runFiles ? (
                    <RunFileRow key={r.row_id} r={r} />
                  ) : (
                    <Row key={r.row_id} r={r} loss={loss} here={here} />
                  ),
                )}
              </tbody>
            </table>
          </div>
          {data.rows.length === 0 && <div className="adm-sub">No {noun(1)} matches these filters.</div>}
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
  } else {
    const all = data.kinds ?? [];
    const discovery = all.filter((k) => k.source === "discovery");
    const flagInputs = all.filter((k) => k.source === "flags");
    const runFiles = all.filter((k) => k.source === "runs" && k.total > 0);
    const kinds = all.filter((k) => !["discovery", "flags", "runs"].includes(k.source ?? ""));
    const losses = kinds.filter((k) => k.tone === "loss");
    const correct = kinds.filter((k) => k.tone !== "loss");
    const open = all.find((k) => k.kind === view.kind && k.rows_recorded && k.total > 0) ?? null;
    const lines = (rows: AdminSkipKindOut[]) => (
      <ul className="adm-problems">
        {rows.map((k) => (
          <KindLine key={k.kind} k={k} open={open?.kind === k.kind} onToggle={onToggle} />
        ))}
      </ul>
    );
    const partial = partialWords(data);
    const unchecked = uncheckedWords(data);
    const noTicker = noTickerWords(data);
    const nightly = data.asof == null ? (
      <div className="adm-line adm-quiet">No live pass has recorded its skipped filings yet.</div>
    ) : (
      <>
        <div className="adm-sub">From the {data.asof} pass; new means not skipped on the pass before.</div>
        {partial && (
          <div className="adm-line" data-testid="adm-skip-partial">
            {partial}
          </div>
        )}
        <div className="adm-line">Filings the platform is missing</div>
        {lines(losses)}
        {open && kinds.includes(open) && open.tone === "loss" && <KindList k={open} view={view} onView={onView} />}
        <div className="adm-line adm-quiet">Correct skips: filings that belong to another company</div>
        <div className="adm-quietrows">{lines(correct)}</div>
        {open && kinds.includes(open) && open.tone !== "loss" && (
          <KindList k={open} view={view} onView={onView} />
        )}
      </>
    );
    body = (
      <>
        <RunGapLine
          gap={{ newer_unreadable: data.newer_unreadable }}
          shown={data.asof != null}
          testId="adm-skip-run-gap"
        />
        {nightly}
        {discovery.length > 0 && (
          <div data-testid="adm-skip-discovery">
            <div className="adm-line">Companies the platform is missing</div>
            <div className="adm-sub">{discoveryWords(data)}</div>
            {unchecked ? (
              <div className="adm-line adm-loud" data-testid="adm-skip-unchecked">
                {unchecked}
              </div>
            ) : (
              lines(discovery)
            )}
            {open?.source === "discovery" && <KindList k={open} view={view} onView={onView} />}
            {noTicker && (
              <div className="adm-line adm-quiet" data-testid="adm-skip-no-ticker">
                {noTicker}
              </div>
            )}
          </div>
        )}
        <div data-testid="adm-skip-flags">
          <div className={flagInputs.length > 0 ? "adm-line" : "adm-line adm-quiet"}>
            Data flag checks that could not be read
          </div>
          <div className={data.flag_inputs_error ? "adm-sub adm-loud" : "adm-sub"}>
            {flagInputWords(data, flagInputs.length > 0)}
          </div>
          {flagInputs.length > 0 && lines(flagInputs)}
          {open?.source === "flags" && <KindList k={open} view={view} onView={onView} />}
        </div>
        {runFiles.length > 0 && (
          <div data-testid="adm-skip-runs">
            <div className="adm-line">Job runs whose record could not be read</div>
            {lines(runFiles)}
            {open?.source === "runs" && <KindList k={open} view={view} onView={onView} />}
          </div>
        )}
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
