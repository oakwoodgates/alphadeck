import { useState } from "react";

import type { AdminInsiderHistoryFlagOut } from "../api/hooks";
import { useInsiderHistoryFlags, useSetInsiderHistoryFlag, useUndoInsiderHistoryFlag } from "../api/hooks";
import { MIXED_HISTORY_TAG } from "../cockpit/dataFlags";
import { errText } from "../workbench/format";

// Insider history flags, on Insiders (docs/ADMIN.md): the steward's data flag on a company whose stored insider
// history, before a cutoff, holds trades in other securities of the same issuer (one SEC filer with several listed
// stocks, such as tracking stocks: the Form 4 ingest stores every Form 4 of the CIK under each of its securities).
// The flag changes no stored row and no call; every reader of that history labels the rows before the cutoff and
// grays the insider chips (WB#2). Set and Undo each append a row; an undone flag stays listed, grayed, with "Set
// again" (WB#1). It owes nothing, so it adds no count to the tab and stays quiet (WB#3).

export const NOTE_MAX = 500;

interface Draft {
  ticker: string;
  cutoff: string;
  note: string;
}

const EMPTY: Draft = { ticker: "", cutoff: "", note: "" };

/** Can the form be sent? A ticker, a full date and a non-blank note within the server's limit. */
export function draftReady(d: Draft): boolean {
  return (
    d.ticker.trim().length > 0 &&
    /^\d{4}-\d{2}-\d{2}$/.test(d.cutoff) &&
    d.note.trim().length > 0 &&
    d.note.trim().length <= NOTE_MAX
  );
}

function FlagRow({
  f,
  busy,
  onUndo,
  onSetAgain,
}: {
  f: AdminInsiderHistoryFlagOut;
  busy: boolean;
  onUndo: () => void;
  onSetAgain: () => void;
}) {
  const label = f.ticker ?? f.security_id;
  return (
    <li
      data-testid="adm-insider-history-row"
      className={f.standing ? undefined : "adm-quiet"}
      aria-label={f.standing ? undefined : `${label} (undone)`}
    >
      <div>
        <b className="adm-mono">{label}</b>
        {f.name ? <span className="adm-sub"> {f.name}</span> : null} · insider rows before <b>{f.cutoff}</b>{" "}
        {f.standing ? "in doubt" : "(undone)"}
      </div>
      <div className="adm-sub">{f.note}</div>
      <div className="adm-sub">
        set by {f.set_by} {f.set_at.slice(0, 10)}
        {f.undone_at ? (
          <>
            {" "}
            · undone by {f.undone_by ?? "the steward"} {f.undone_at.slice(0, 10)}
          </>
        ) : null}
      </div>
      <div className="adm-repair-act">
        {f.standing ? (
          <button type="button" className="adm-minibtn" disabled={busy} onClick={onUndo}>
            Undo
          </button>
        ) : (
          <button type="button" className="adm-minibtn" disabled={busy} onClick={onSetAgain}>
            Set again
          </button>
        )}
      </div>
    </li>
  );
}

export function InsiderHistoryFlags() {
  const q = useInsiderHistoryFlags();
  const set = useSetInsiderHistoryFlag();
  const undo = useUndoInsiderHistoryFlag();
  const [draft, setDraft] = useState<Draft>(EMPTY);
  const busy = set.isPending || undo.isPending;
  const failed = [set, undo].find((m) => m.isError);
  const flags = q.data?.flags ?? [];
  const standing = flags.filter((f) => f.standing);
  const undone = flags.filter((f) => !f.standing);
  const edit = (k: keyof Draft) => (e: { target: { value: string } }) => setDraft({ ...draft, [k]: e.target.value });

  const row = (f: AdminInsiderHistoryFlagOut) => (
    <FlagRow
      key={f.id}
      f={f}
      busy={busy}
      onUndo={() => undo.mutate({ flagId: f.id })}
      onSetAgain={() => setDraft({ ticker: f.ticker ?? "", cutoff: f.cutoff, note: f.note })}
    />
  );

  return (
    <section className="adm-card" data-testid="adm-insider-history">
      <div className="adm-h">Insider history flags</div>
      <div className="adm-sub">
        For a company whose stored insider history, before a date, includes trades in other securities of the same
        issuer (one SEC filer with several listed stocks). Its Form 4 rows, insider chips and Form 4 triggers dated
        before the cutoff carry the tag &ldquo;{MIXED_HISTORY_TAG}&rdquo; and its insider cells gray while their
        window reaches before it. Nothing is hidden or deleted, and no call changes.
      </div>

      {q.isError && <div className="adm-err">{errText(q.error)}</div>}

      {standing.length > 0 && (
        <ul className="adm-repairs adm-divided" data-testid="adm-insider-history-standing">
          {standing.map(row)}
        </ul>
      )}

      <form
        className="adm-repair-act"
        data-testid="adm-insider-history-form"
        onSubmit={(e) => {
          e.preventDefault();
          if (!draftReady(draft)) return;
          set.mutate(draft, { onSuccess: () => setDraft(EMPTY) });
        }}
      >
        <input
          className="adm-input adm-input-sm"
          type="text"
          aria-label="ticker"
          placeholder="Ticker"
          value={draft.ticker}
          onChange={edit("ticker")}
          disabled={busy}
        />
        <input
          className="adm-input adm-input-sm"
          type="date"
          aria-label="cutoff"
          title="Insider rows dated before this day are in doubt"
          value={draft.cutoff}
          onChange={edit("cutoff")}
          disabled={busy}
        />
        <input
          className="adm-input"
          type="text"
          aria-label="note"
          placeholder="What the history mixes, and why this date"
          maxLength={NOTE_MAX}
          value={draft.note}
          onChange={edit("note")}
          disabled={busy}
        />
        <button type="submit" className="adm-minibtn" disabled={busy || !draftReady(draft)}>
          Set flag
        </button>
      </form>

      {undone.length > 0 && (
        <details className="adm-quietlist" data-testid="adm-insider-history-undone">
          <summary className="adm-line adm-quiet">Undone ({undone.length})</summary>
          <ul className="adm-problems adm-quietrows">{undone.map(row)}</ul>
        </details>
      )}

      {failed && <div className="adm-err">{errText(failed.error)}</div>}
    </section>
  );
}
