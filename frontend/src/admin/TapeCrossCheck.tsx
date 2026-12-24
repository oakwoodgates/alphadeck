import { useState } from "react";

import type { AdminTapeCrosscheckOut, AdminTapeCrosscheckRowOut } from "../api/hooks";
import { Pager } from "./Pager";
import { DEFAULT_PAGE_SIZE } from "./queueView";

// The tape cross-check on Record freshness (GET /admin/status `missing_closes.crosscheck`; docs/FEED_MONITORS.md "The
// tape cross-check"): the last pass's stored closes against Massive.com's, and every earlier night's finding still
// true at that pass. READ-ONLY. A finding shows as counts in the plain color over a list that sorts and filters; a
// clean night is the backend's one quiet line (WB#3). Never paged, so never loud, except the check's own fault, like
// the missing-close check beside it.

type Row = AdminTapeCrosscheckRowOut;
type SortKey = "company" | "kind" | "session" | "ours" | "massive" | "ratio";
type Dir = "asc" | "desc";

/** The kinds in the order they are listed: what may be wrong with the tape first. */
const KINDS: ReadonlyArray<readonly [string, string]> = [
  ["disagree", "closes disagree"],
  ["vendor_gap", "traded, but no stored close"],
  ["stopped_tape", "stopped price tape that traded, no stored close"],
  ["no_trade", "stored close, but no trade on Massive.com"],
  ["unmapped", "no Massive.com symbol to compare"],
];
const kindWords = (kind: string) => KINDS.find(([k]) => k === kind)?.[1] ?? kind;
const kindRank = (kind: string) => {
  const i = KINDS.findIndex(([k]) => k === kind);
  return i < 0 ? KINDS.length : i;
};

const plural = (n: number, one: string, many: string) => (n === 1 ? one : many);
const who = (r: Row) => r.ticker ?? r.security_id;

/** A close in plain decimal digits, never "1e-7". */
const price = (v: number | null | undefined) =>
  v == null ? "—" : v.toLocaleString("en-US", { maximumSignificantDigits: 8, useGrouping: false });

/** The session's own findings, counts first: null when the check found nothing about the tape. */
export function findingWords(cc: AdminTapeCrosscheckOut): string | null {
  const disagree = cc.disagree ?? 0;
  const gaps = cc.vendor_gap ?? 0;
  const stale = (cc.stale_lines ?? []).length;
  const parts: string[] = [];
  if (disagree > 0) parts.push(`${disagree} stored ${plural(disagree, "close disagrees", "closes disagree")} with Massive.com`);
  if (gaps > 0) parts.push(`${gaps} ${plural(gaps, "company", "companies")} traded with no stored close`);
  if (stale > 0) parts.push(`${stale} stopped price ${plural(stale, "tape", "tapes")} still trading`);
  return parts.length > 0 ? parts.join(" · ") : null;
}

/** The earlier nights' findings still open: null when there are none. */
export function earlierWords(cc: AdminTapeCrosscheckOut): string | null {
  const n = cc.earlier ?? 0;
  return n > 0 ? `${n} ${plural(n, "finding", "findings")} from earlier nights still open` : null;
}

function sortValue(r: Row, key: SortKey): string | number | null {
  switch (key) {
    case "company":
      return who(r).toUpperCase();
    case "kind":
      return kindRank(r.kind);
    // how far apart, either way: a stored close at half and one at double rank the same
    case "ratio":
      return r.ratio != null && r.ratio > 0 ? Math.abs(Math.log(r.ratio)) : null;
    default:
      return r[key] ?? null;
  }
}

/** Sorted, ties by company; a row with no value for the column goes last either way. */
export function sortedRows(rows: Row[], key: SortKey, dir: Dir): Row[] {
  const sign = dir === "asc" ? 1 : -1;
  return [...rows].sort((a, b) => {
    const x = sortValue(a, key);
    const y = sortValue(b, key);
    if (x !== y) {
      if (x == null) return 1;
      if (y == null) return -1;
      return x < y ? -sign : sign;
    }
    return who(a) < who(b) ? -1 : who(a) > who(b) ? 1 : 0;
  });
}

const COLUMNS: ReadonlyArray<readonly [SortKey, string, Dir]> = [
  ["company", "Company", "asc"],
  ["kind", "Finding", "asc"],
  ["session", "Night found", "asc"],
  ["ours", "Stored close", "desc"],
  ["massive", "Massive.com", "desc"],
  ["ratio", "Stored / Massive.com", "desc"],
];

function CrossTable({ rows }: { rows: Row[] }) {
  const [kind, setKind] = useState("");
  const [sort, setSort] = useState<{ key: SortKey; dir: Dir }>({ key: "kind", dir: "asc" });
  const [offset, setOffset] = useState(0);
  const [size, setSize] = useState<number>(DEFAULT_PAGE_SIZE);
  const present = [...new Set(rows.map((r) => r.kind))].sort((a, b) => kindRank(a) - kindRank(b));
  // a refetch can drop the chosen kind or shorten the list: fall back rather than show an empty table
  const chosen = present.includes(kind) ? kind : "";
  const matched = sortedRows(chosen ? rows.filter((r) => r.kind === chosen) : rows, sort.key, sort.dir);
  const start = offset < matched.length ? offset : 0;
  const page = matched.slice(start, start + size);
  return (
    <>
      {present.length > 1 && (
        <label className="adm-sub">
          show{" "}
          <select
            value={chosen}
            data-testid="adm-xc-kind"
            onChange={(e) => {
              setKind(e.target.value);
              setOffset(0);
            }}
          >
            <option value="">all ({rows.length})</option>
            {present.map((k) => (
              <option key={k} value={k}>
                {kindWords(k)} ({rows.filter((r) => r.kind === k).length})
              </option>
            ))}
          </select>
        </label>
      )}
      <div className="adm-tblscroll">
        <table className="sf-table" data-testid="adm-xc-table">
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
                      data-testid={`adm-xc-sort-${key}`}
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
              <th scope="col">Note</th>
            </tr>
          </thead>
          <tbody>
            {page.map((r) => (
              <tr key={`${r.kind}:${r.security_id}:${r.session ?? ""}`} data-testid="adm-xc-row">
                <td>
                  <b>{who(r)}</b>
                </td>
                <td>{kindWords(r.kind)}</td>
                <td>{r.session ?? "—"}</td>
                <td>{price(r.ours)}</td>
                <td>{price(r.massive)}</td>
                <td>{r.ratio != null ? `x${Number(r.ratio.toPrecision(4))}` : "—"}</td>
                <td>
                  {[r.split_shaped ? `near the size of a listed split: ${r.split ?? "unnamed"}` : null, r.otc ? "OTC" : null]
                    .filter(Boolean)
                    .join(" · ")}
                </td>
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
        testId="adm-xc"
      />
    </>
  );
}

export function TapeCrossCheck({ cc }: { cc: AdminTapeCrosscheckOut | null | undefined }) {
  if (!cc) return null;
  const rows = cc.rows ?? [];
  const stale = cc.stale_lines ?? [];
  const tonight = findingWords(cc);
  const earlier = earlierWords(cc);
  const found = [tonight && `${tonight}${cc.session ? ` for ${cc.session}` : ""}`, earlier].filter(Boolean).join(" · ");
  // a check that did not read or judge the night is a fault to see; off or not served yet is a quiet state
  const tone = cc.error ? " adm-loud" : cc.status === "failed" ? "" : " adm-quiet";
  const recheckFault = cc.earlier_error ? (
    <div className="adm-line adm-loud" data-testid="adm-xc-earlier-error">
      Massive.com cross-check · earlier findings could not be re-checked: {cc.earlier_error}
    </div>
  ) : null;
  const unread = cc.unreadable ?? 0;
  const lost = cc.carried_unreadable ?? 0;
  const unreadLines = (
    <>
      {unread > 0 && (
        <div className="adm-line" data-testid="adm-xc-unreadable">
          Massive.com cross-check · {unread} {plural(unread, "row", "rows")} could not be read, so a finding may be
          missing from the list.
        </div>
      )}
      {lost > 0 && (
        <div className="adm-line" data-testid="adm-xc-carried-unreadable">
          Massive.com cross-check · {lost} {plural(lost, "finding", "findings")} from earlier nights could not be read
          on this pass and {plural(lost, "is", "are")} no longer followed.
        </div>
      )}
    </>
  );
  if (rows.length === 0 && stale.length === 0) {
    return (
      <>
        <div className={`adm-line${tone}`} data-testid="adm-crosscheck">
          {cc.line}
        </div>
        {recheckFault}
        {unreadLines}
      </>
    );
  }
  return (
    <>
      {/* no findings of its own: say what became of tonight's check above the earlier nights' list */}
      {earlier && !tonight && (
        <div className={`adm-line${tone}`} data-testid="adm-xc-line">
          {cc.line}
        </div>
      )}
      {recheckFault}
      {unreadLines}
      <details className="adm-quietlist" data-testid="adm-crosscheck">
        <summary className={`adm-line${found ? "" : " adm-quiet"}`}>{found ? `Closing prices · ${found}` : cc.line}</summary>
        {found && (
          <div className="adm-sub">
            {tonight &&
              `${cc.compared ?? 0} stored closes compared with Massive.com's for ${cc.session ?? "the session"}. `}
            {tonight &&
              cc.filled > 0 &&
              `${cc.filled} more ${cc.filled === 1 ? "is" : "are"} Massive.com's own close, not compared. `}
            The check changes no price. A finding stays until the stored close for its night agrees with the
            Massive.com close read that night; each pass re-checks it.
          </div>
        )}
        {stale.length > 0 && (
          <ul className="adm-problems" data-testid="adm-xc-stale">
            {stale.map((l) => (
              <li key={l}>{l}</li>
            ))}
          </ul>
        )}
        {rows.length > 0 && <CrossTable rows={rows} />}
      </details>
    </>
  );
}
