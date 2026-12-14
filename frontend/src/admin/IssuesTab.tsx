import { Link } from "react-router";

import type { AdminIssueFactOut, AdminIssueOut, AdminIssuesOut } from "../api/hooks";
import { useAdminIssues } from "../api/hooks";
import { adminTabPath } from "../nav";
import { errText } from "../workbench/format";
import { adminTabLabel, isAdminTab } from "./tabs";

// The Issues tab (GET /admin/issues; docs/ADMIN.md "Issues"): what the platform noticed went wrong. READ-ONLY: no
// button, no fix. Nothing here is owed, so it adds nothing to the Owed card and its tab label carries at most a
// quiet count of what is open (Admin.tsx). Quiet when empty (WB#3); loud only for the two areas that touch a user's
// numbers or access (values, access). Only the fields named here render: a card or thesis name never shows, even if
// a payload carried one.

/** The areas in the order they are listed, each with its plain heading. */
export const AREA_HEADINGS: ReadonlyArray<readonly [string, string]> = [
  ["values", "Stale or wrong values"],
  ["jobs", "Nightly and scheduled jobs"],
  ["notify", "Notifications"],
  ["access", "Sign-in and access"],
  ["model", "Model calls"],
  ["discovery", "Discovery"],
];

/** The areas whose open heading may be loud: a value a user reads may be wrong, or a user cannot get in. */
const LOUD_AREAS = new Set(["values", "access"]);

/** How many items are open now (the tab label's quiet count); 0 before the read lands or when it failed. */
export function openIssueCount(data: AdminIssuesOut | null | undefined): number {
  return (data?.open ?? []).length;
}

/** An instant as "2026-12-13 03:30 UTC" (the server's zone never matters); the raw text if it does not parse. */
export function fmtWhen(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return iso;
  return `${new Date(t).toISOString().slice(0, 16).replace("T", " ")} UTC`;
}

/** When an item was seen and how often: "at X", or "since X · last Y", then "· 4 times" above one. */
export function whenWords(i: Pick<AdminIssueOut, "since" | "last" | "count">): string {
  const since = fmtWhen(i.since);
  const last = fmtWhen(i.last);
  const parts: string[] = [];
  if (since && last && since !== last) parts.push(`since ${since}`, `last ${last}`);
  else if (last ?? since) parts.push(`at ${last ?? since}`);
  if ((i.count ?? 1) > 1) parts.push(`${i.count} times`);
  return parts.join(" · ");
}

function IssueLink({ link, asof }: { link: AdminIssueOut["link"]; asof: string | null }) {
  if (!link || !isAdminTab(link.tab)) return null;
  const to = `${adminTabPath(link.tab, asof)}${link.anchor ? `#${encodeURIComponent(link.anchor)}` : ""}`;
  return (
    <>
      {" · "}
      <Link className="adm-link" to={to} data-testid="adm-issue-link">
        open {adminTabLabel(link.tab)}
      </Link>
    </>
  );
}

function IssueRow({ i, asof }: { i: AdminIssueOut; asof: string | null }) {
  const muted = [i.subject, i.detail].filter(Boolean).join(" · ");
  const when = whenWords(i);
  return (
    <li data-testid="adm-issue-row">
      {i.label}
      {muted && <span className="adm-sub"> · {muted}</span>}
      {when && <span className="adm-sub"> · {when}</span>}
      <IssueLink link={i.link} asof={asof} />
    </li>
  );
}

/** One section's items grouped by area, plain headings, only the areas that have rows. */
function ByArea({
  items,
  section,
  asof,
}: {
  items: AdminIssueOut[];
  section: "open" | "recent";
  asof: string | null;
}) {
  const known = new Set(AREA_HEADINGS.map(([a]) => a));
  const groups: (readonly [string, string])[] = [
    ...AREA_HEADINGS,
    // an area this build does not know still shows (never dropped), under its own name
    ...[...new Set(items.map((i) => i.area).filter((a) => !known.has(a)))].map((a) => [a, a] as const),
  ];
  return (
    <>
      {groups.map(([area, heading]) => {
        const rows = items.filter((i) => i.area === area);
        if (rows.length === 0) return null;
        const loud = section === "open" && LOUD_AREAS.has(area);
        return (
          <div key={area} data-testid={`adm-issues-${section}-${area}`}>
            <div className={`adm-line${loud ? " adm-loud" : ""}`}>{heading}</div>
            <ul className={section === "open" ? "adm-problems" : "adm-problems adm-quietrows"}>
              {rows.map((i, n) => (
                <IssueRow key={`${i.kind}:${i.subject ?? ""}:${n}`} i={i} asof={asof} />
              ))}
            </ul>
          </div>
        );
      })}
    </>
  );
}

function Facts({ facts }: { facts: AdminIssueFactOut[] }) {
  if (facts.length === 0) return null;
  return (
    <details className="adm-quietlist" data-testid="adm-issues-facts">
      <summary className="adm-line adm-quiet">Facts ({facts.length}): records, not issues</summary>
      <ul className="adm-problems adm-quietrows">
        {facts.map((f, n) => (
          <li key={`${f.kind}:${f.subject ?? ""}:${n}`}>
            {f.label}
            {f.subject ? ` · ${f.subject}` : ""}
            {f.detail ? ` · ${f.detail}` : ""}
          </li>
        ))}
      </ul>
    </details>
  );
}

/** The Issues tab's body: Open now, the last days, and the quiet facts. Its own read (useAdminIssues). */
export function IssuesTab({ asof = null }: { asof?: string | null }) {
  const q = useAdminIssues();
  const data = q.data;
  if (data == null) {
    if (q.isError) return <div className="adm-err">Issues unavailable: {errText(q.error)}</div>;
    return <div className="adm-sub">loading…</div>;
  }
  const open = data.open ?? [];
  const recent = data.recent ?? [];
  const days = data.days ?? 7;
  return (
    <>
      {data.read_error && (
        <div className="adm-line" data-testid="adm-issues-read-error">
          Part of this page could not be read.
        </div>
      )}
      <section className="adm-card" data-testid="adm-issues-open">
        <div className="adm-h">Open now</div>
        {open.length === 0 ? (
          <div className="adm-line adm-quiet">Nothing open.</div>
        ) : (
          <ByArea items={open} section="open" asof={asof} />
        )}
      </section>
      <section className="adm-card" data-testid="adm-issues-recent">
        <div className="adm-h">{days === 1 ? "Last day" : `Last ${days} days`}</div>
        {recent.length === 0 ? (
          <div className="adm-line adm-quiet">{days === 1 ? "Nothing in the last day." : `Nothing in the last ${days} days.`}</div>
        ) : (
          <ByArea items={recent} section="recent" asof={asof} />
        )}
      </section>
      {(data.facts ?? []).length > 0 && (
        <section className="adm-card">
          <Facts facts={data.facts ?? []} />
        </section>
      )}
    </>
  );
}
