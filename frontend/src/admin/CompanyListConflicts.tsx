import { useState } from "react";

import {
  useAcknowledgeConflict,
  useApplyConflictRename,
  useRevokeConflictAck,
  useUndoConflictRename,
  type AdminMasterConflictOut,
  type AdminMasterRefreshOut,
  type AdminTickerChangeOut,
} from "../api/hooks";
import { errText } from "../workbench/format";
import {
  ackText,
  changeText,
  holderEvidence,
  holderText,
  nextText,
  readingLabel,
  renameConfirmText,
  renamedText,
  seenText,
} from "./conflictWords";
import { RunGapLine } from "./RunGapLine";
import { Evidence, EvidenceScope, counted, evidenceSummary, useEvidenceAll } from "./fold";

// S28 — the "Company list conflicts" card on Prices & splits (docs/DATA_SOURCES.md, "Company list and identity"): the changes
// the weekly company-list refresh did NOT apply because another company holds the ticker, from the status read.
// A possible successor links to the Successor CIK Adopt on Price feed repairs (above on this tab). PR 2 adds the
// steward's two actions on the rows, each with its inverse beside it (WB#1): Acknowledge ("seen, keep as is", a flag
// that changes nothing in the company list) ⇄ Revoke, and Apply rename (the refresh's own rename, only where the
// holder is a row whose CIK SEC no longer lists; a confirm step first, invariant 10) ⇄ Undo. Loud only for the OWED
// rows (touching a live basket, neither acknowledged nor renamed: the tab's count, #7 / WB#3); the rest sit in a
// quiet fold, acted-on rows grayed, never removed (WB#2).

/** The owed rows (touching a live basket, not acknowledged, not renamed): what the card (and the tab) owe. */
export const conflictsOwed = (refresh: AdminMasterRefreshOut | null | undefined): number =>
  (refresh?.conflicts ?? []).filter((c) => c.owed).length;

type Actions = {
  busy: boolean;
  acknowledge: (key: string, reason: string) => void;
  revoke: (ackId: string) => void;
  rename: (key: string) => void;
  undo: (changeId: string) => void;
};

function RenameUndo({ r, act }: { r: AdminTickerChangeOut; act: Actions }) {
  return (
    <>
      <button
        type="button"
        className="adm-minibtn"
        disabled={act.busy || !r.undoable}
        onClick={() => act.undo(r.id)}
        data-testid="adm-conflict-undo-rename"
      >
        Undo rename
      </button>
      {!r.undoable && <span className="adm-sub"> the row changed since; undo unavailable</span>}
    </>
  );
}

function ConflictRow({ c, act }: { c: AdminMasterConflictOut; act: Actions }) {
  const [reason, setReason] = useState("");
  const [confirming, setConfirming] = useState(false);
  const { head, what } = changeText(c);
  const holders = c.holders ?? [];
  const seen = seenText(c);
  const successor = c.reading === "possible_successor" && c.successor?.state === "recommended";
  const acted = c.acknowledgment != null || c.renamed != null;
  return (
    <li data-testid="adm-conflict-row" className={acted ? "adm-grayed" : undefined}>
      <div>
        <span className={`adm-reading${c.reading === "possible_successor" ? " r-successor" : ""}`}>
          {readingLabel(c)}
        </span>
        <b>{head}</b> — {what}: {c.ticker} sits on {holders.map(holderText).join("; ") || "another company"}
        {c.cards ? <> · this company is a member of {counted(c.cards, "card")}</> : null}
        {seen ? <> · {seen}</> : null}
        {(c.unreadable ?? 0) > 0 && (
          <span data-testid="adm-conflict-unreadable">
            {" "}
            · {c.unreadable} part(s) of the refresh&apos;s record of it (a holder or a company id) could not be read
          </span>
        )}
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
      {c.acknowledgment && (
        <div className="adm-repair-act" data-testid="adm-conflict-acked">
          <span className="adm-sub">{ackText(c.acknowledgment)}</span>
          <button
            type="button"
            className="adm-minibtn"
            disabled={act.busy}
            onClick={() => act.revoke(c.acknowledgment!.id)}
          >
            Revoke
          </button>
        </div>
      )}
      {c.renamed && (
        <div className="adm-repair-act" data-testid="adm-conflict-renamed">
          <span className="adm-sub">{renamedText(c.renamed)}; this conflict clears at the next refresh</span>
          <RenameUndo r={c.renamed} act={act} />
        </div>
      )}
      <div className="adm-repair-act">
        {successor && (
          <a className="adm-link" href="#adm-price-repairs" data-testid="adm-conflict-successor-link">
            Adopt CIK {c.cik} on Price feed repairs › Successor CIK
          </a>
        )}
        {!acted && <span className="adm-sub">{nextText(c)}</span>}
        {c.moved_since && !c.renamed && (
          <span className="adm-sub" data-testid="adm-conflict-moved">
            · the company list moved since this refresh; the next refresh checks again
          </span>
        )}
      </div>
      {c.rename_offer && !confirming && (
        <div className="adm-repair-act">
          <button
            type="button"
            className="adm-minibtn"
            disabled={act.busy}
            onClick={() => setConfirming(true)}
            data-testid="adm-conflict-rename"
          >
            Apply rename {c.old_ticker} → {c.ticker}…
          </button>
        </div>
      )}
      {c.rename_offer && confirming && (
        <div className="adm-repair-act" data-testid="adm-conflict-rename-confirm">
          <span className="adm-sub">{renameConfirmText(c)}</span>
          <button
            type="button"
            className="adm-minibtn"
            disabled={act.busy}
            onClick={() => {
              act.rename(c.key);
              setConfirming(false);
            }}
          >
            Confirm rename
          </button>
          <button type="button" className="adm-minibtn" disabled={act.busy} onClick={() => setConfirming(false)}>
            Cancel
          </button>
        </div>
      )}
      {c.owed && (
        <div className="adm-repair-act">
          <input
            className="adm-input adm-input-sm"
            type="text"
            aria-label={`reason to keep the ${c.ticker} conflict as it is`}
            placeholder="why keep it as it is (required)"
            maxLength={500}
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            disabled={act.busy}
          />
          <button
            type="button"
            className="adm-minibtn"
            disabled={act.busy || !reason.trim()}
            onClick={() => act.acknowledge(c.key, reason)}
            data-testid="adm-conflict-ack"
          >
            Acknowledge — keep as is
          </button>
        </div>
      )}
    </li>
  );
}

export function CompanyListConflicts({ refresh }: { refresh: AdminMasterRefreshOut }) {
  const ack = useAcknowledgeConflict();
  const revoke = useRevokeConflictAck();
  const rename = useApplyConflictRename();
  const undo = useUndoConflictRename();
  const rows = refresh.conflicts ?? [];
  // a standing rename whose conflict left the list (the next refresh cleared it) keeps its Undo here (WB#1)
  const onRow = new Set(rows.map((c) => c.renamed?.id).filter(Boolean));
  const renames = (refresh.renames ?? []).filter((r) => !onRow.has(r.id));
  const evidence = useEvidenceAll(rows.length > 0);
  const unreadable = refresh.conflicts_unreadable ?? 0;
  const newer = refresh.conflicts_newer_unreadable ?? 0;
  if (rows.length === 0 && renames.length === 0 && unreadable === 0 && newer === 0) return null;
  const loud = rows.filter((c) => c.owed);
  const quiet = rows.filter((c) => !c.owed);
  const act: Actions = {
    busy: ack.isPending || revoke.isPending || rename.isPending || undo.isPending,
    acknowledge: (key, reason) => ack.mutate({ key, reason }),
    revoke: (ackId) => revoke.mutate({ ackId }),
    rename: (key) => rename.mutate({ key }),
    undo: (changeId) => undo.mutate({ changeId }),
  };
  const failed = [ack, revoke, rename, undo].find((m) => m.isError);

  return (
    <EvidenceScope value={evidence.cmd}>
      <section className="adm-card" data-testid="adm-company-list-conflicts">
        <div className="adm-h">
          Company list conflicts
          {loud.length > 0 ? (
            <span className="adm-loud" data-testid="adm-conflicts-owed-count">
              {loud.length} owed: touch{loud.length === 1 ? "es" : ""} a live basket
            </span>
          ) : null}
          {rows.length > 0 && evidence.toggle}
        </div>
        {rows.length > 0 && (
          <div className="adm-line adm-quiet">
            The refresh of {refresh.refreshed_on ?? "its last finished run"} left <b>{rows.length}</b> change
            {rows.length === 1 ? "" : "s"} unapplied: SEC&apos;s file gives a ticker to a company while another
            company&apos;s row already holds it. An acknowledgment changes nothing in the company list; a rename
            applies the refresh&apos;s own change, with an exact Undo.
          </div>
        )}
        {refresh.conflicts_from && (
          <div className="adm-line adm-loud" data-testid="adm-conflicts-from">
            The newest refresh failed; these are from the last finished one ({refresh.conflicts_from}).
          </div>
        )}

        <RunGapLine gap={{ newer_unreadable: newer }} testId="adm-conflicts-run-gap" />
        {unreadable > 0 && (
          <div className="adm-line adm-loud" data-testid="adm-conflicts-unreadable">
            {unreadable} of the refresh&apos;s conflicts could not be read, so one may be missing from this list.
          </div>
        )}

        {loud.length > 0 && (
          <div className="adm-stale" data-testid="adm-conflicts-loud">
            <div className="adm-line">
              <b>{loud.length}</b> touch{loud.length === 1 ? "es" : ""} a live basket, not acknowledged
            </div>
            <ul className="adm-repairs adm-divided">
              {loud.map((c) => (
                <ConflictRow key={c.key || `${c.kind}-${c.cik}-${c.ticker}`} c={c} act={act} />
              ))}
            </ul>
          </div>
        )}

        {quiet.length > 0 && (
          <details className="adm-stale adm-quietlist" data-testid="adm-conflicts-quiet">
            <summary>
              <b>{quiet.length}</b> owed by nobody: touching no live basket, acknowledged or renamed
            </summary>
            <ul className="adm-repairs adm-divided adm-quietrows">
              {quiet.map((c) => (
                <ConflictRow key={c.key || `${c.kind}-${c.cik}-${c.ticker}`} c={c} act={act} />
              ))}
            </ul>
          </details>
        )}

        {renames.length > 0 && (
          <details className="adm-quietlist" data-testid="adm-conflict-renames">
            <summary className="adm-line adm-quiet">
              {renames.length} steward rename{renames.length === 1 ? "" : "s"} in force (the conflict cleared)
            </summary>
            <ul className="adm-problems adm-quietrows">
              {renames.map((r) => (
                <li key={r.id}>
                  {renamedText(r)} <RenameUndo r={r} act={act} />
                </li>
              ))}
            </ul>
          </details>
        )}

        {refresh.successor_scan_unread && rows.length > 0 && (
          <div className="adm-line adm-loud" data-testid="adm-conflicts-scan-unread">
            The successor-CIK scan could not be fully read, so a row here may be a possible successor without saying
            so; no rename is offered until it reads.
          </div>
        )}
        {refresh.conflicts_error && (
          <div className="adm-sub" data-testid="adm-conflicts-error">
            The rows now could not be read ({refresh.conflicts_error}); each row shows what the refresh recorded.
          </div>
        )}
        {failed && <div className="adm-err">{errText(failed.error)}</div>}
        {rows.length > 0 && (
          <div className="adm-sub">
            Each row is the refresh&apos;s own record; the cards, tickers, tapes and your actions are read now. A
            row clears when a refresh no longer finds it.
          </div>
        )}
      </section>
    </EvidenceScope>
  );
}
