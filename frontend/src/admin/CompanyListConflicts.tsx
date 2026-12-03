import type { AdminMasterConflictOut, AdminMasterRefreshOut } from "../api/hooks";
import { changeText, holderEvidence, holderText, nextText, readingLabel, seenText } from "./conflictWords";
import { Evidence, EvidenceScope, counted, evidenceSummary, useEvidenceAll } from "./fold";

// S28 — the "Company list conflicts" card on Prices & splits (docs/DATA_SOURCES.md, "Company list and identity"): the changes
// the weekly company-list refresh did NOT apply because another company holds the ticker, from the status read.
// READ-ONLY: nothing here settles a conflict. A possible successor links to the Successor CIK Adopt on Price feed
// repairs (above on this tab), which has its own exact Undo. Loud only for the rows touching a live basket (the
// tab's owed count, #7 / WB#3); the rest sit in a quiet fold, open, never removed (WB#2).

/** The rows touching a live basket: what the card (and the tab) owe. */
export const conflictsOwed = (refresh: AdminMasterRefreshOut | null | undefined): number =>
  (refresh?.conflicts ?? []).filter((c) => c.touches_basket).length;

function ConflictRow({ c }: { c: AdminMasterConflictOut }) {
  const { head, what } = changeText(c);
  const holders = c.holders ?? [];
  const seen = seenText(c);
  const successor = c.reading === "possible_successor" && c.successor?.state === "recommended";
  return (
    <li data-testid="adm-conflict-row">
      <div>
        <span className={`adm-reading${c.reading === "possible_successor" ? " r-successor" : ""}`}>
          {readingLabel(c)}
        </span>
        <b>{head}</b> — {what}: {c.ticker} sits on {holders.map(holderText).join("; ") || "another company"}
        {c.cards ? <> · this company is a member of {counted(c.cards, "card")}</> : null}
        {seen ? <> · {seen}</> : null}
      </div>
      <Evidence summary={evidenceSummary([counted(holders.length, "holder"), "SEC's file", "the rows now"])}>
        {holders.map((h, i) => (
          <div key={`${h.cik}-${i}`} className="adm-sub" data-testid="adm-conflict-holder">
            {holderEvidence(h, c.ticker)}
          </div>
        ))}
        {c.security_id && (
          <div className="adm-sub">
            our row now {c.current_ticker ?? "not found"} · last bar {c.last_bar ?? "never"}
          </div>
        )}
        {c.detail && <div className="adm-sub">the refresh&apos;s record: {c.detail}</div>}
      </Evidence>
      <div className="adm-repair-act">
        {successor && (
          <a className="adm-link" href="#adm-price-repairs" data-testid="adm-conflict-successor-link">
            Adopt CIK {c.cik} on Price feed repairs › Successor CIK
          </a>
        )}
        <span className="adm-sub">{nextText(c)}</span>
        {c.moved_since && (
          <span className="adm-sub" data-testid="adm-conflict-moved">
            · the company list moved since this refresh; the next refresh checks again
          </span>
        )}
      </div>
    </li>
  );
}

export function CompanyListConflicts({ refresh }: { refresh: AdminMasterRefreshOut }) {
  const rows = refresh.conflicts ?? [];
  const evidence = useEvidenceAll(rows.length > 0);
  if (rows.length === 0) return null;
  const loud = rows.filter((c) => c.touches_basket);
  const quiet = rows.filter((c) => !c.touches_basket);

  return (
    <EvidenceScope value={evidence.cmd}>
      <section className="adm-card" data-testid="adm-company-list-conflicts">
        <div className="adm-h">
          Company list conflicts
          {loud.length > 0 ? (
            <span className="adm-loud" data-testid="adm-conflicts-owed-count">
              {loud.length} touch{loud.length === 1 ? "es" : ""} a live basket
            </span>
          ) : null}
          {evidence.toggle}
        </div>
        <div className="adm-line adm-quiet">
          The refresh of {refresh.refreshed_on ?? "its last finished run"} left <b>{rows.length}</b> change
          {rows.length === 1 ? "" : "s"} unapplied: SEC&apos;s file gives a ticker to a company while another
          company&apos;s row already holds it. Nothing here changed the company list.
        </div>
        {refresh.conflicts_from && (
          <div className="adm-line adm-loud" data-testid="adm-conflicts-from">
            The newest refresh failed; these are from the last finished one ({refresh.conflicts_from}).
          </div>
        )}

        {loud.length > 0 && (
          <div className="adm-stale" data-testid="adm-conflicts-loud">
            <div className="adm-line">
              <b>{loud.length}</b> touch{loud.length === 1 ? "es" : ""} a live basket
            </div>
            <ul className="adm-repairs adm-divided">
              {loud.map((c) => (
                <ConflictRow key={`${c.kind}-${c.cik}-${c.ticker}`} c={c} />
              ))}
            </ul>
          </div>
        )}

        {quiet.length > 0 && (
          <details className="adm-stale adm-quietlist" data-testid="adm-conflicts-quiet">
            <summary>
              <b>{quiet.length}</b> touch{quiet.length === 1 ? "es" : ""} no live basket
            </summary>
            <ul className="adm-repairs adm-divided adm-quietrows">
              {quiet.map((c) => (
                <ConflictRow key={`${c.kind}-${c.cik}-${c.ticker}`} c={c} />
              ))}
            </ul>
          </details>
        )}

        {refresh.conflicts_error && (
          <div className="adm-sub" data-testid="adm-conflicts-error">
            The rows now could not be read ({refresh.conflicts_error}); each row shows what the refresh recorded.
          </div>
        )}
        <div className="adm-sub">
          Each row is the refresh&apos;s own record; the cards, tickers and tapes are read now. A row clears when a
          refresh no longer finds it.
        </div>
      </section>
    </EvidenceScope>
  );
}
