import { useState } from "react";
import { Link } from "react-router";

import type { AdminFailingFetchesOut, AdminFailingFetchOut } from "../api/hooks";
import { useAdminFailingFetches } from "../api/hooks";
import { adminTabPath, companyFactsPath } from "../nav";
import { errText } from "../workbench/format";
import { Pager } from "./Pager";
import { RunGapLine } from "./RunGapLine";
import { DEFAULT_PAGE_SIZE } from "./queueView";
import { adminTabLabel } from "./tabs";

// The Issues tab's Failing fetches card (GET /admin/failing-fetches; docs/ADMIN.md "Failing fetches"): every nightly
// fetch still failing, one row per company and fetch, until a pass gets it clean. READ-ONLY and plain: the first
// failing night is already announced on Cron health. Absent only when the records were read and nothing fails: when
// one could not be read the card says so, so its absence never stands in for "all clear".

type Row = AdminFailingFetchOut;
type SortKey = "company" | "fetch" | "passes" | "since" | "last_failed" | "reason";
type Dir = "asc" | "desc";

const PRICE = "price";
const plural = (n: number, one: string, many: string) => (n === 1 ? one : many);
const who = (r: Row) => r.ticker ?? r.security_id;

/** "3", or "at least 20" when it was already failing on the oldest record read. */
export const passesWords = (r: Pick<Row, "passes" | "at_least">): string =>
  r.at_least ? `at least ${r.passes}` : `${r.passes}`;

/** What could not be read, and what that means for the list; [] when everything was. */
export function unreadWords(d: AdminFailingFetchesOut): string[] {
  const out: string[] = [];
  const runs = d.unreadable_runs ?? 0;
  const bad = d.unreadable_rows ?? 0;
  if ((d.passes_read ?? 0) === 0) {
    if (runs > 0 || (d.records_read ?? 0) > 0) {
      out.push(
        "Not known: " +
          [
            runs > 0 ? `${runs} run ${plural(runs, "record", "records")} could not be read` : null,
            (d.records_read ?? 0) > 0
              ? `none of the ${d.records_read} that could be read is a finished live pass`
              : null,
          ]
            .filter(Boolean)
            .join(", and ") +
          ". A fetch may be failing.",
      );
    }
  } else if (runs > 0) {
    out.push(
      `${runs} run ${plural(runs, "record", "records")} could not be read, so a failing fetch may be missing here or its count too low.`,
    );
  }
  if (bad > 0) {
    out.push(
      `${bad} ${plural(bad, "row", "rows")} of the run records could not be read, so a failing fetch may be missing here or its count too low.`,
    );
  }
  return out;
}

function sortValue(r: Row, key: SortKey): string | number | null {
  if (key === "company") return who(r).toUpperCase();
  return r[key] ?? null;
}

/** Sorted, ties by company then fetch; a row with no value for the column goes last either way. */
export function sortedFetches(rows: Row[], key: SortKey, dir: Dir): Row[] {
  const sign = dir === "asc" ? 1 : -1;
  const tie = (r: Row) => `${who(r).toUpperCase()} ${r.fetch}`;
  return [...rows].sort((a, b) => {
    const x = sortValue(a, key);
    const y = sortValue(b, key);
    if (x !== y) {
      if (x == null) return 1;
      if (y == null) return -1;
      return x < y ? -sign : sign;
    }
    return tie(a) < tie(b) ? -1 : tie(a) > tie(b) ? 1 : 0;
  });
}

const COLUMNS: ReadonlyArray<readonly [SortKey, string, Dir]> = [
  ["company", "Company", "asc"],
  ["fetch", "Fetch", "asc"],
  ["passes", "Passes running", "desc"],
  ["since", "Failing since", "asc"],
  ["last_failed", "Last failed", "desc"],
  ["reason", "Why", "asc"],
];

function FetchTable({ rows }: { rows: Row[] }) {
  const [leg, setLeg] = useState("");
  const [sort, setSort] = useState<{ key: SortKey; dir: Dir }>({ key: "passes", dir: "desc" });
  const [offset, setOffset] = useState(0);
  const [size, setSize] = useState<number>(DEFAULT_PAGE_SIZE);
  const present = [...new Map(rows.map((r) => [r.leg, r.fetch])).entries()].sort((a, b) => (a[1] < b[1] ? -1 : 1));
  // a refetch can drop the chosen fetch or shorten the list: fall back rather than show an empty table
  const chosen = present.some(([k]) => k === leg) ? leg : "";
  const matched = sortedFetches(chosen ? rows.filter((r) => r.leg === chosen) : rows, sort.key, sort.dir);
  const start = offset < matched.length ? offset : 0;
  const page = matched.slice(start, start + size);
  return (
    <>
      {present.length > 1 && (
        <label className="adm-sub">
          show{" "}
          <select
            value={chosen}
            data-testid="adm-ff-fetch"
            onChange={(e) => {
              setLeg(e.target.value);
              setOffset(0);
            }}
          >
            <option value="">all ({rows.length})</option>
            {present.map(([k, words]) => (
              <option key={k} value={k}>
                {words} ({rows.filter((r) => r.leg === k).length})
              </option>
            ))}
          </select>
        </label>
      )}
      <div className="adm-tblscroll">
        <table className="sf-table" data-testid="adm-ff-table">
          <thead>
            <tr>
              {COLUMNS.map(([key, label, first]) => {
                const active = sort.key === key;
                return (
                  <th
                    key={key}
                    scope="col"
                    aria-sort={!active ? "none" : sort.dir === "asc" ? "ascending" : "descending"}
                  >
                    <button
                      type="button"
                      className={`sf-sort${active ? " on" : ""}`}
                      data-testid={`adm-ff-sort-${key}`}
                      onClick={() => {
                        setSort({ key, dir: active ? (sort.dir === "asc" ? "desc" : "asc") : first });
                        setOffset(0);
                      }}
                    >
                      {label}
                      {active && (
                        <span className="sf-sort-arrow" aria-hidden="true">
                          {sort.dir === "asc" ? "▲" : "▼"}
                        </span>
                      )}
                    </button>
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody>
            {page.map((r) => (
              <tr key={`${r.security_id}:${r.leg}`} data-testid="adm-ff-row">
                <td>
                  <Link className="adm-mono" to={companyFactsPath(r.security_id, null, adminTabPath("issues", null))}>
                    {who(r)}
                  </Link>
                  {r.cik ? <span className="adm-sub"> · CIK {r.cik}</span> : null}
                </td>
                <td>
                  {r.fetch}
                  {r.leg === PRICE && (
                    <>
                      {" · "}
                      <Link className="adm-link" to={adminTabPath("prices-splits", null)}>
                        open {adminTabLabel("prices-splits")}
                      </Link>
                    </>
                  )}
                </td>
                <td>{passesWords(r)}</td>
                <td>{r.since ? (r.at_least ? `${r.since} or earlier` : r.since) : "—"}</td>
                <td>{r.last_failed ?? "—"}</td>
                <td>{r.reason}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <Pager
        offset={start}
        size={size}
        total={matched.length}
        shown={page.length}
        onPage={setOffset}
        onSize={(n) => {
          setSize(n);
          setOffset(Math.floor(start / n) * n);
        }}
        testId="adm-ff"
      />
    </>
  );
}

/** The card. Its own read, so it never waits on the status read. */
export function FailingFetches() {
  const q = useAdminFailingFetches();
  const d = q.data;
  if (d == null && !q.isError) return null;
  const rows = d?.rows ?? [];
  const unread = d ? unreadWords(d) : [];
  if (d && rows.length === 0 && unread.length === 0) return null;
  return (
    <section className="adm-card" id="adm-failing-fetches" data-testid="adm-failing-fetches">
      <div className="adm-h">Failing fetches</div>
      {d == null ? (
        <div className="adm-err">Failing fetches unavailable: {errText(q.error)}</div>
      ) : (
        <>
          <RunGapLine
            gap={{ newer_unreadable: d.newer_unreadable }}
            shown={d.asof != null}
            testId="adm-ff-run-gap"
          />
          {unread.map((line) => (
            <div key={line} className="adm-line" data-testid="adm-ff-unread">
              {line}
            </div>
          ))}
          {rows.length > 0 ? (
            <>
              <div className="adm-sub">
                Nightly fetches still failing as of the {d.asof ?? "newest"} pass. A row leaves once a pass gets that
                fetch clean. Passes running counts the passes in a row that tried it and failed, from the newest{" "}
                {d.records_read} run {plural(d.records_read ?? 0, "record", "records")}.
              </div>
              <FetchTable rows={rows} />
            </>
          ) : (
            (d.passes_read ?? 0) > 0 && (
              <div className="adm-sub" data-testid="adm-ff-none">
                No failing fetch in the records that could be read.
              </div>
            )
          )}
        </>
      )}
    </section>
  );
}
