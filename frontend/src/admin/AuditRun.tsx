import type { MouseEvent } from "react";
import { Link, useLocation } from "react-router";

import {
  useRaiseAuditFindings,
  useShareAudit,
  useShareAuditRows,
  type ShareAuditList,
  type ShareAuditOut,
  type ShareAuditRowOut,
} from "../api/hooks";
import { companyFactsPath } from "../nav";
import { errText } from "../workbench/format";
import { day } from "./factWords";
import { Pager } from "./Pager";
import { usePanel } from "./panelRows";
import { offsetOf, openEntries, pageAt, readOpen, readPage, pageEntries, useAdminParams, type CardKey } from "./queueView";

// The share-count audit on the Audit findings card (Admin > Facts & flags; docs/VALUE_FLAGS.md, "Audit findings"). The
// cron runs the audit each night after the pass and stores what it found; this reads that stored run
// (GET /admin/share-audit) and never runs the audit itself.
//
// - the header line: when the audit last ran and its counts, in the server's plain words; when it has not run in 4
//   days (or ever), or an earlier version of the audit made it, the same line says so plainly. No badge (WB#3).
// - "May show a wrong number (N)": the values whose shown number may be wrong and that have no open audit finding on
//   the value shown now. N is the OWED ones (they count toward the tab's badge through the queue's section_counts).
//   Each row names the company (a link that opens it in the side panel, like every row on this tab), the value and
//   date the audit read, the reason and the evidence. A row that is listed but not owed stays, grayed, and says why
//   (WB#2: it never vanishes): changed since the audit, kept since, a user's flag open, on no card or only in a
//   Discovered pen. One button raises the raisable ones as findings under your account; it shows only while there
//   is something to raise, disabled with the reason beside it when the run may not be raised from.
// - two quiet folds, collapsed, muted, never owed: "Needs a reader (N)" and "Could not be checked (N)", each read
//   from the server only when opened, paged.

const plural = (n: number, one: string, many: string) => (n === 1 ? one : many);

/** The audit's read, shared by the card's parts (one TanStack entry, one request). */
export function useAuditRun() {
  return useShareAudit();
}

/** Does the audit have anything to show on the card: listed rows, or it has not run (missing, unreadable, stale)? */
export function auditHasNews(a: ShareAuditOut | undefined): boolean {
  if (!a) return false;
  const listed = (a.must_see_listed ?? 0) + (a.needs_reader_total ?? 0) + (a.unaudited_total ?? 0) + (a.must_see_unreadable ?? 0);
  return listed > 0 || a.state !== "ok" || Boolean(a.stale) || Boolean(a.code_differs);
}

/** The header line: the server's own words. Loading, error and the line itself each have their state. */
export function AuditSummary({ className = "adm-sub" }: { className?: string }) {
  const q = useAuditRun();
  if (q.isError) {
    return (
      <div className="adm-err" data-testid="sf-audit-error">
        The share-count audit's last run cannot be read: {errText(q.error)}
      </div>
    );
  }
  if (!q.data) {
    return q.isLoading ? <div className="adm-sub">Reading the share-count audit…</div> : null;
  }
  return (
    <div className={className} data-testid="sf-audit-summary">
      {q.data.summary}
    </div>
  );
}

/** A company link that opens the company in this tab's side panel (a modified click opens the full page). */
function CompanyLink({ row, children }: { row: ShareAuditRowOut; children: string }) {
  const panel = usePanel();
  const loc = useLocation();
  const href = companyFactsPath(row.security_id, null, loc.pathname + loc.search);
  const onClick = (e: MouseEvent<HTMLAnchorElement>) => {
    if (e.button === 0 && !e.metaKey && !e.ctrlKey && !e.shiftKey && !e.altKey) {
      e.preventDefault();
      panel.open(null, row.security_id);
    }
  };
  return (
    <Link to={href} className="sf-company-link" onClick={onClick}>
      {children}
    </Link>
  );
}

/** What the audit read, in words: "64,000,000 shares (ADS 1:1), dated 2025-12-31". */
export function readWords(r: ShareAuditRowOut): string {
  const value = r.value_text ? r.value_text : "no value";
  return r.as_of ? `${value}, dated ${day(r.as_of)}` : value;
}

/** Why a listed must-see value is not owed, in plain words (empty for an owed one). */
export function notOwedWords(r: ShareAuditRowOut): string[] {
  const out: string[] = [];
  if (r.changed) out.push("The value shown has changed since the audit read it; the next run checks the new one.");
  if (r.kept) out.push("Kept since the audit: a finding on this value was closed as kept.");
  if (r.user_flag) out.push("A user's flag is open on this value (User flags); no finding is raised over it.");
  if (r.card === "no_card") out.push("On no card, so not owed.");
  if (r.card === "pen_only") out.push("Only in a Discovered pen, so not owed.");
  return out;
}

function MustSeeRow({ row }: { row: ShareAuditRowOut }) {
  const why = notOwedWords(row);
  return (
    <li
      className={`sf-audit-row${row.owed ? "" : " sf-left"}`}
      data-testid="sf-audit-must-see-row"
      data-owed={row.owed ? "true" : "false"}
    >
      <CompanyLink row={row}>{row.ticker ?? "—"}</CompanyLink> {row.name ?? ""}: shown {readWords(row)}.{" "}
      {row.reason && <span data-testid="sf-audit-reason">May be wrong: {row.reason}.</span>}
      {why.length > 0 && (
        <span className="adm-quiet" data-testid="sf-audit-not-owed">
          {" "}
          {why.join(" ")}
        </span>
      )}
      {row.evidence && (
        <details className="adm-quiet">
          <summary>evidence</summary>
          <span data-testid="sf-audit-evidence">{row.evidence}</span>
        </details>
      )}
    </li>
  );
}

/** "May show a wrong number (N)" and its button, owed. Each state says itself (loading, error, empty). */
export function MustSeeList() {
  const q = useAuditRun();
  const raise = useRaiseAuditFindings();
  if (q.isError || !q.data) return null; // the header line says why (AuditSummary)
  const a = q.data;
  const rows = a.must_see ?? [];
  const owed = a.must_see_total ?? 0;
  const unread = a.must_see_unreadable ?? 0;
  const done = raise.data;
  // after a raise, the button waits for the fresh read: it never comes back over rows already raised
  const awaitingFresh = raise.isSuccess && q.dataUpdatedAt <= raise.submittedAt;
  const raisable = (a.raisable ?? 0) > 0 && !awaitingFresh;
  const blocked = a.can_raise ? null : (a.raise_blocked ?? null);
  return (
    <div className="sf-audit-must-see" data-testid="sf-audit-must-see">
      <div className="adm-line">
        May show a wrong number ({owed})
        {raisable && (
          <>
            {" "}
            <button
              type="button"
              className="adm-minibtn primary"
              data-testid="sf-audit-raise"
              disabled={raise.isPending || blocked !== null}
              onClick={() => raise.mutate()}
            >
              {raise.isPending ? "Raising…" : "Raise as findings"}
            </button>
            {blocked && (
              <span className="adm-quiet" data-testid="sf-audit-raise-blocked">
                {" "}
                {blocked}
              </span>
            )}
          </>
        )}
      </div>
      {done && (
        <div className="adm-sub" data-testid="sf-audit-raised">
          {done.summary}
        </div>
      )}
      {raise.isError && (
        <div className="adm-err" data-testid="sf-audit-raise-error">
          {errText(raise.error)}
        </div>
      )}
      {unread > 0 && (
        <div className="adm-line adm-loud" data-testid="sf-audit-unreadable">
          {unread} {plural(unread, "value", "values")} the audit listed could not be read, so{" "}
          {plural(unread, "it is", "they are")} not shown or counted here.
        </div>
      )}
      {rows.length === 0 ? (
        <div className="adm-sub" data-testid="sf-audit-must-see-empty">
          {a.state === "ok"
            ? `Nothing ${unread > 0 ? "else " : ""}the audit found may show a wrong number now` +
              ((a.must_see_with_finding ?? 0) > 0
                ? `; ${a.must_see_with_finding} ${plural(a.must_see_with_finding ?? 0, "waits", "wait")} as a finding below.`
                : ".")
            : "No list until the audit runs."}
        </div>
      ) : (
        <ul className="sf-audit-list">
          {rows.map((r) => (
            <MustSeeRow key={r.security_id} row={r} />
          ))}
        </ul>
      )}
      {(a.must_see_more ?? 0) > 0 && (
        <div className="adm-sub" data-testid="sf-audit-more">
          and {a.must_see_more} more
        </div>
      )}
    </div>
  );
}

/** One quiet fold of the stored run: collapsed by default, muted, no badge, never owed (WB#2, WB#3); its rows are
 *  read from the server only when it opens, a page at a time. */
function QuietFold({
  card,
  list,
  title,
  total,
  testId,
  why,
}: {
  card: CardKey;
  list: ShareAuditList;
  title: string;
  total: number;
  testId: string;
  why: (r: ShareAuditRowOut) => string;
}) {
  const [sp, write] = useAdminParams();
  const open = readOpen(sp, card);
  const view = readPage(sp, card);
  const offset = offsetOf(view);
  const q = useShareAuditRows(list, offset, view.size, open && total > 0);
  if (total <= 0) return null;
  const rows = q.data?.rows ?? [];
  return (
    <div className="sf-pen-block adm-quiet" data-testid={testId}>
      <button
        type="button"
        className="adm-linkbtn"
        data-testid={`${testId}-toggle`}
        aria-expanded={open}
        onClick={() => write(openEntries(card, !open))}
      >
        {title} ({total}): {open ? "hide" : "show"}
      </button>
      {open &&
        (q.isError ? (
          <div className="adm-err">{errText(q.error)}</div>
        ) : !q.data ? (
          <div className="adm-sub">Reading the list…</div>
        ) : (
          <>
            {(q.data.unreadable ?? 0) > 0 && (
              <div className="adm-line" data-testid={`${testId}-unreadable`}>
                {q.data.unreadable} of these could not be read and {plural(q.data.unreadable ?? 0, "is", "are")} not
                listed.
              </div>
            )}
            <ul className="sf-audit-list">
              {rows.map((r) => (
                <li key={r.security_id} data-testid={`${testId}-row`}>
                  <CompanyLink row={r}>{r.ticker ?? "—"}</CompanyLink> {r.name ?? ""}: {readWords(r)}. {why(r)}
                </li>
              ))}
            </ul>
            {q.data.total > view.size && (
              <Pager
                offset={offset}
                size={view.size}
                total={q.data.total}
                shown={rows.length}
                onPage={(o) => write(pageEntries(card, { ...view, page: pageAt(o, view.size) }))}
                onSize={(size) => write(pageEntries(card, { size, page: pageAt(offset, size) }))}
                testId={testId}
              />
            )}
          </>
        ))}
    </div>
  );
}

/** The two quiet folds: "Needs a reader (N)" and "Could not be checked (N)". */
export function AuditFolds() {
  const q = useAuditRun();
  if (!q.data) return null;
  return (
    <>
      <QuietFold
        card="anr"
        list="needs_reader"
        title="Needs a reader"
        total={q.data.needs_reader_total ?? 0}
        testId="sf-audit-reader"
        why={(r) => (r.needs_reader ?? []).join("; ")}
      />
      <QuietFold
        card="aun"
        list="unaudited"
        title="Could not be checked"
        total={q.data.unaudited_total ?? 0}
        testId="sf-audit-unaudited"
        why={(r) => (r.unaudited ?? []).join("; ")}
      />
    </>
  );
}
