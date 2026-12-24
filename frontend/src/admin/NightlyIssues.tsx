import { Link } from "react-router";

import type { AdminNightlyIssuesOut, AdminNoSecFactsOut } from "../api/hooks";
import { adminTabPath } from "../nav";

/** The Issues tab with one skip kind's list open (skipView.ts's `sk.kind`), scrolled to the card. */
export const skippedFilingsPath = (kind: string) =>
  `${adminTabPath("issues", null)}?sk.kind=${encodeURIComponent(kind)}#adm-skipped-filings`;

type Company = AdminNightlyIssuesOut["refresh_failed"][number];

const plural = (n: number, one: string, many: string) => (n === 1 ? one : many);

/** True when the block has nothing to say (the backend sends null then; an empty object reads the same). */
export function nightlyIssuesEmpty(issues: AdminNightlyIssuesOut | null | undefined): boolean {
  if (!issues) return true;
  return (
    (issues.passenger_failures ?? []).length === 0 &&
    (issues.failed_steps ?? []).length === 0 &&
    (issues.thesis_fundamentals_errors ?? 0) === 0 &&
    issues.fundamentals_not_evaluated_since == null &&
    (issues.refresh_failed ?? []).length === 0 &&
    (issues.refresh_skipped ?? []).length === 0 &&
    (issues.newly_missing ?? []).length === 0 &&
    !issues.cron_at_fallback &&
    issues.non_session == null &&
    issues.late_steps_unfinished_asof == null &&
    (issues.skipped_filings_new ?? []).length === 0 &&
    !issues.missing_closes &&
    !issues.filled_closes &&
    !issues.read_error
  );
}

/** One company row: ticker (else the security id: never dropped, #9), CIK, since, and the detail. */
function CompanyRows({ rows, detail }: { rows: Company[]; detail: (c: Company) => string }) {
  return (
    <ul className="adm-problems">
      {rows.map((c) => (
        <li key={c.security_id}>
          <b>{c.ticker ?? c.security_id}</b>
          {c.cik ? ` · CIK ${c.cik}` : ""} · {detail(c)}
        </li>
      ))}
    </ul>
  );
}

/** The standing "Nightly issues" block (``GET /admin/status`` ``nightly_issues``): what about the nightly pass is
 *  true NOW, each line up while it is true and gone when it is not. Styled like the stopped-feed block (the same
 *  severity: a passenger fault to look at, never the cron verdict); rendered by its caller only when something is
 *  true, so an empty block never shows (WB#3). Theses are a count only: a card name is private workspace data. */
export function NightlyIssuesBlock({ issues }: { issues: AdminNightlyIssuesOut | null | undefined }) {
  if (!issues || nightlyIssuesEmpty(issues)) return null;
  const legs = issues.passenger_failures ?? [];
  const failed = issues.refresh_failed ?? [];
  const skipped = issues.refresh_skipped ?? [];
  const missing = issues.newly_missing ?? [];
  return (
    <div className="adm-stale" data-testid="adm-nightly-issues">
      <div className="adm-line adm-loud">Nightly issues</div>
      <ul className="adm-problems">
        {issues.missing_closes && <li data-testid="adm-ni-missing-closes">{issues.missing_closes}</li>}
        {issues.filled_closes && <li data-testid="adm-ni-filled-closes">{issues.filled_closes}</li>}
        {legs.map((p) => (
          <li key={p.leg} data-testid="adm-ni-leg">
            Passenger leg <b>{p.leg}</b>{" "}
            {p.raised ? "failed" : `finished with ${p.errors} item ${plural(p.errors, "error", "errors")}`}
            {(p.passes ?? 1) > 1
              ? ` on ${p.passes} passes running, since the ${p.since ?? "earlier"} pass`
              : ` on the ${issues.asof ?? "newest"} pass`}
            {p.sample ? `: ${p.sample}` : ""}
          </li>
        ))}
        {(issues.failed_steps ?? []).map((s) => (
          <li key={s.step} data-testid="adm-ni-step">
            {s.what}
            {(s.passes ?? 1) > 1
              ? ` (${s.passes} passes running, since the ${s.since ?? "earlier"} pass)`
              : ` (the ${s.since ?? "newest"} pass)`}
            {s.detail ? `: ${s.detail}` : ""}
          </li>
        ))}
        {(issues.thesis_fundamentals_errors ?? 0) > 0 && (
          <li data-testid="adm-ni-thesis-errors">
            The fundamentals refresh failed for {issues.thesis_fundamentals_errors} whole{" "}
            {plural(issues.thesis_fundamentals_errors ?? 0, "thesis", "theses")} on the{" "}
            {issues.thesis_fundamentals_errors_asof ?? "newest"} pass
          </li>
        )}
        {issues.fundamentals_not_evaluated_since != null && (
          <li data-testid="adm-ni-not-evaluated">
            The fundamentals refresh check did not run on the newest pass; it has not run since the{" "}
            {issues.fundamentals_not_evaluated_since} pass
          </li>
        )}
        {issues.cron_at_fallback && (
          <li data-testid="adm-ni-cron-at">
            ALPHADECK_CRON_AT is &quot;{issues.cron_at_configured ?? ""}&quot;, not a valid HH:MM, so the cron
            sidecar runs at its 22:30 fallback. Fix the setting and redeploy the cron.
          </li>
        )}
        {issues.late_steps_unfinished_asof != null && (
          <li data-testid="adm-ni-late-steps">
            The late steps did not finish on the newest pass ({issues.late_steps_unfinished_asof}): the passenger legs
            after the run record were stopped or never ran
          </li>
        )}
        {issues.non_session != null &&
          (issues.non_session.run_kind === "cron" ? (
            <li data-testid="adm-ni-non-session">
              A sidecar {issues.non_session.shape ?? "run"} for {issues.non_session.asof ?? "a date"} did nothing: it
              is not a market session. A sidecar run on a non-session date means the shell&apos;s calendar check fell
              back to Mon-Fri.
            </li>
          ) : (
            <li data-testid="adm-ni-non-session">
              A {issues.non_session.shape ?? "run"} for {issues.non_session.asof ?? "a date"} did nothing: it is not a
              market session (no run artifact, nothing recorded).
            </li>
          ))}
        {(issues.skipped_filings_new ?? []).map((k) => (
          <li key={k.kind} data-testid="adm-ni-skipped">
            {k.new} new: {k.label.charAt(0).toLowerCase() + k.label.slice(1)} on the {issues.asof ?? "newest"} pass
            {" · "}
            <Link className="adm-link" to={skippedFilingsPath(k.kind)}>
              open the list
            </Link>
          </li>
        ))}
        {issues.read_error && <li data-testid="adm-ni-read-error">Part of this block could not be read.</li>}
      </ul>
      {failed.length > 0 && (
        <details className="adm-quietlist" data-testid="adm-ni-refresh-failed">
          <summary className="adm-line">
            Fundamentals refresh failed for {failed.length} {plural(failed.length, "company", "companies")}; the
            stored fundamentals stay as last refreshed
          </summary>
          <CompanyRows
            rows={failed}
            detail={(c) => `since the ${c.since ?? "newest"} pass${c.error ? `: ${c.error}` : ""}`}
          />
        </details>
      )}
      {skipped.length > 0 && (
        <details className="adm-quietlist" data-testid="adm-ni-refresh-skipped">
          <summary className="adm-line">
            Fundamentals refresh skipped for {skipped.length} {plural(skipped.length, "company", "companies")}{" "}
            because another job held {plural(skipped.length, "it", "them")}; the stored fundamentals stay as last
            refreshed
          </summary>
          <CompanyRows
            rows={skipped}
            detail={(c) => `skipped on the ${c.since ?? "newest"} pass${c.error ? `: ${c.error}` : ""}`}
          />
        </details>
      )}
      {missing.length > 0 && (
        <details className="adm-quietlist" data-testid="adm-ni-newly-missing">
          <summary className="adm-line">
            SEC fundamentals newly missing for {missing.length} {plural(missing.length, "company", "companies")} (a
            404 after a clean read); the stored fundamentals may be stale
          </summary>
          <CompanyRows
            rows={missing}
            detail={(c) =>
              c.beyond_walk
                ? `404 on every recent pass, at least since the ${c.since ?? "oldest"} pass; fundamentals are stored`
                : `404 since the ${c.since ?? "newest"} pass${c.last_clean ? `, last read clean ${c.last_clean}` : ""}`
            }
          />
        </details>
      )}
    </div>
  );
}

/** The companies SEC has no fundamentals for: a fact, not a fault. One quiet collapsed line, never an alarm,
 *  rendered only when there is one. */
export function NoSecFactsLine({ facts }: { facts: AdminNoSecFactsOut | null | undefined }) {
  const rows = facts?.companies ?? [];
  if (!facts || (facts.count ?? 0) === 0) return null;
  return (
    <details className="adm-quietlist" data-testid="adm-no-sec-facts">
      <summary className="adm-line adm-quiet">
        {facts.count} {plural(facts.count ?? 0, "company has", "companies have")} no SEC fundamentals (SEC&apos;s
        companyfacts has none on the recent passes, or the steward decided the company is gone)
      </summary>
      <ul className="adm-problems adm-quietrows">
        {rows.map((c) => (
          <li key={c.security_id}>
            <b>{c.ticker ?? c.security_id}</b>
            {c.cik ? ` · CIK ${c.cik}` : ""}
            {c.decided ? ` · decided: ${c.decided.replace("_", " ")}` : ""}
          </li>
        ))}
      </ul>
    </details>
  );
}
