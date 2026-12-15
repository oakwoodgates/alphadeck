import { useState } from "react";

import { apiErrorText } from "../api/errorText";
import type {
  PlatformDecisionOut,
  PlatformUserFlagOut,
  useCloseFlag,
  useReopenFlag,
} from "../api/hooks";
import {
  DECISION_NOTE_HELP,
  type FlagOrigin,
  LINKED_UNDONE_WORDS,
  ORIGIN_WORDS,
  closedWords,
  day,
  decisionWords,
  fixingDecision,
  noteReady,
  seenWords,
} from "./factWords";

// The flags on the steward's company page (V2 W5f), in two blocks by origin (0228): a USER'S FLAG is a user saying
// "this platform value looks wrong"; an AUDIT FINDING is what the share-count audit raised, filed under the steward
// who ran it, and no user reads it. The steward closes either as FIXED (naming the approve or correct that fixed it)
// or KEPT (a note: the user reads it on a flag; on a finding it is for the record, and the next audit shows it), and
// can REOPEN one the steward closed (the close's visible inverse; it adds a new open row, nothing is rewritten). An
// audit finding's close, kept or fixed, needs a note of at least LIMITS.decisionNoteMin characters (the filing, its
// deciding sentence, the second source): its button stays disabled until the note is long enough.
// Loud only while one is open (nothing renders when none is). Every refusal is the server's own sentence, shown on
// the row that made the call. Everything a user or the steward wrote (email, note, outcome note) is a React text
// node: never markup, never a link.

type CloseM = ReturnType<typeof useCloseFlag>;
type ReopenM = ReturnType<typeof useReopenFlag>;

/** The server's refusal of the last write on THIS flag (a close or a reopen), exactly as sent. */
function refusalFor(flagId: string, ...ms: { isError: boolean; error: unknown; variables?: unknown }[]): string | null {
  for (const m of ms) {
    if (m.isError && (m.variables as { flagId?: string } | undefined)?.flagId === flagId) {
      return apiErrorText(m.error) ?? "The request was refused.";
    }
  }
  return null;
}

/** Who raised an open row, and when. */
function RaisedLine({ flag, origin }: { flag: PlatformUserFlagOut; origin: FlagOrigin }) {
  if (origin === "audit") {
    return (
      <div>
        Raised by the share-count audit, run by <b>{flag.user_email ?? "the steward"}</b> on {day(flag.opened_at)}
      </div>
    );
  }
  return (
    <div>
      From <b>{flag.user_email ?? "a user"}</b> · {day(flag.opened_at)}
    </div>
  );
}

function OpenFlag({
  securityId,
  flag,
  origin,
  fixer,
  busy,
  close,
  reopen,
}: {
  securityId: string;
  flag: PlatformUserFlagOut;
  origin: FlagOrigin;
  fixer: PlatformDecisionOut | undefined;
  busy: boolean;
  close: CloseM;
  reopen: ReopenM;
}) {
  const words = ORIGIN_WORDS[origin];
  const [mode, setMode] = useState<"fixed" | "kept" | null>(null);
  const [note, setNote] = useState("");
  const [blank, setBlank] = useState(false);
  const refusal = refusalFor(flag.id, close, reopen);
  // an audit finding's close needs its note either way, long enough to check (the server's floor)
  const finding = origin === "audit";
  const ready = !finding || noteReady(note);

  const pick = (m: "fixed" | "kept") => {
    setMode((cur) => (cur === m ? null : m));
    setBlank(false);
  };
  const cancel = () => {
    setMode(null);
    setNote("");
    setBlank(false);
  };
  const send = () => {
    const text = note.trim();
    if (!ready) return;
    if (mode === "kept") {
      if (!text) {
        setBlank(true);
        return;
      }
      close.mutate({ securityId, flagId: flag.id, outcome: "kept", note: text });
    } else if (mode === "fixed" && fixer) {
      close.mutate({
        securityId,
        flagId: flag.id,
        outcome: "fixed",
        decisionId: fixer.id,
        ...(text ? { note: text } : {}),
      });
    }
  };

  return (
    <li className="cf-flag" data-testid={origin === "audit" ? "cf-finding-open" : "cf-flag-open"}>
      <RaisedLine flag={flag} origin={origin} />
      {flag.reopened_by && (
        <div className="cf-quiet">
          Reopened by {flag.reopened_by} on {day(flag.opened_at)}
        </div>
      )}
      <div className="cf-quiet">
        {words.currentWhen}: {seenWords(flag)}
        {/* a finding on a share count since replaced: plain quiet words, never a badge; it is not owed (WB#3) */}
        {flag.superseded && <span data-testid="cf-finding-superseded"> · on a value since replaced</span>}
      </div>
      {flag.note?.trim() && (
        <div>
          <span className="cf-quiet">{words.noteLead}</span>
          <span className="cf-flag-note">{flag.note}</span>
        </div>
      )}
      <div className="cf-row">
        {fixer && (
          <button type="button" className="adm-minibtn" disabled={busy} onClick={() => pick("fixed")}>
            Close as fixed…
          </button>
        )}
        <button type="button" className="adm-minibtn" disabled={busy} onClick={() => pick("kept")}>
          Close as kept…
        </button>
        {!fixer && (
          <span className="cf-quiet" data-testid="cf-flag-fixed-reason">
            {words.fixedNeedsCorrection}
          </span>
        )}
      </div>
      {mode && (
        <div className="cf-row" data-testid="cf-flag-close-form">
          {mode === "fixed" && fixer && <span className="cf-quiet">Fixed by: {decisionWords(fixer)}</span>}
          <input
            type="text"
            className="cf-note"
            maxLength={2000}
            aria-label={mode === "kept" ? words.noteLabelKept : words.noteLabelFixed}
            placeholder={mode === "kept" ? "Why the value stands" : finding ? "Why this fix is right" : "Note (optional)"}
            value={note}
            onChange={(e) => {
              setNote(e.target.value);
              setBlank(false);
            }}
          />
          {mode === "kept" && <span className="cf-quiet">{words.keptHint}</span>}
          {finding && (
            <span className="cf-quiet" data-testid="cf-finding-note-help">
              {DECISION_NOTE_HELP}
            </span>
          )}
          <button type="button" className="adm-minibtn primary" disabled={busy || !ready} onClick={send}>
            {mode === "kept" ? "Close as kept" : "Close as fixed"}
          </button>
          <button type="button" className="adm-minibtn adm-ghost" onClick={cancel}>
            Cancel
          </button>
          {blank && (
            <div className="adm-err" role="alert">
              {words.keptRequired}
            </div>
          )}
        </div>
      )}
      {refusal && (
        <div className="adm-err" role="alert">
          {refusal}
        </div>
      )}
    </li>
  );
}

/** The loud block under a value's status line: only while a flag (or a finding) of this value is open. */
export function OpenFlags({
  securityId,
  flags,
  decisions,
  busy,
  close,
  reopen,
  origin = "user",
}: {
  securityId: string;
  flags: PlatformUserFlagOut[];
  decisions: PlatformDecisionOut[];
  busy: boolean;
  close: CloseM;
  reopen: ReopenM;
  origin?: FlagOrigin;
}) {
  if (flags.length === 0) return null;
  return (
    <div className="cf-flags" data-testid={origin === "audit" ? "cf-findings" : "cf-flags"}>
      <div className="cf-loud">{ORIGIN_WORDS[origin].heading}</div>
      <ul>
        {flags.map((f) => (
          <OpenFlag
            key={f.id}
            securityId={securityId}
            flag={f}
            origin={origin}
            fixer={fixingDecision(decisions, f)}
            busy={busy}
            close={close}
            reopen={reopen}
          />
        ))}
      </ul>
    </div>
  );
}

/** The closed flags (or findings) of a value, gray, under History: outcome, notes, who and when; Reopen when the
 *  server says it can be, else the server's reason as quiet text. `shown` / `total` count every closed row of that
 *  origin for the company, loaded against all, so "Show older" stays honest. */
export function ClosedFlags({
  securityId,
  flags,
  busy,
  close,
  reopen,
  shown,
  total,
  paging,
  onOlder,
  origin = "user",
}: {
  securityId: string;
  flags: PlatformUserFlagOut[];
  busy: boolean;
  close: CloseM;
  reopen: ReopenM;
  shown: number;
  total: number;
  paging: { isFetching: boolean; error: string | null };
  onOlder: () => void;
  origin?: FlagOrigin;
}) {
  const words = ORIGIN_WORDS[origin];
  const more = shown < total;
  if (flags.length === 0 && !more) return null;
  return (
    <>
      <h3 className="cf-h3">{words.heading}</h3>
      <ul data-testid={origin === "audit" ? "cf-findings-closed" : "cf-flags-closed"}>
        {flags.map((f) => {
          const refusal = refusalFor(f.id, reopen, close);
          return (
            <li key={f.id} className="cf-undone" data-testid={origin === "audit" ? "cf-finding-closed" : "cf-flag-closed"}>
              <div>
                {closedWords(f)} ·{" "}
                {origin === "audit"
                  ? `raised by the audit, run by ${f.user_email ?? "the steward"} on ${day(f.opened_at)}`
                  : `flagged by ${f.user_email ?? "a user"} on ${day(f.opened_at)}`}
              </div>
              {f.note?.trim() && (
                <div>
                  <span>{words.historyNoteLead}</span>
                  <span>{f.note}</span>
                </div>
              )}
              {f.outcome_note?.trim() && (
                <div>
                  <span>{words.outcomeNoteLead}</span>
                  <span>{f.outcome_note}</span>
                </div>
              )}
              {f.fixed_decision && <div>Linked to: {decisionWords(f.fixed_decision)}</div>}
              {f.fixed_decision_undone && <div>{LINKED_UNDONE_WORDS}</div>}
              {f.can_reopen ? (
                <button
                  type="button"
                  className="adm-minibtn"
                  disabled={busy}
                  onClick={() => reopen.mutate({ securityId, flagId: f.id })}
                >
                  Reopen
                </button>
              ) : (
                f.reopen_refusal && <div className="cf-quiet">{f.reopen_refusal}</div>
              )}
              {refusal && (
                <div className="adm-err" role="alert">
                  {refusal}
                </div>
              )}
            </li>
          );
        })}
      </ul>
      {more && (
        <div className="cf-row">
          <span className="cf-quiet">
            {shown} of {total} {words.closedNoun} shown for this company
          </span>
          <button type="button" className="adm-minibtn" disabled={paging.isFetching} onClick={onOlder}>
            {paging.isFetching ? "Loading…" : "Show older"}
          </button>
        </div>
      )}
      {paging.error && <div className="adm-err">{paging.error}</div>}
    </>
  );
}
