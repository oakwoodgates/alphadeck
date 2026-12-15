import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link } from "react-router";

import { apiErrorText } from "../api/errorText";
import { LIMITS } from "../api/limits";
import {
  useApproveCandidate,
  useClosedFlagPages,
  useCloseFlag,
  useCompanyValues,
  useCorrectValue,
  useDismissCandidate,
  useExplainFlag,
  useExtractNow,
  usePinValue,
  useReopenFlag,
  useUndoDecision,
  useUnpinValue,
  type CompanyValuesOut,
  type ExtractedFact,
  type PlatformCandidateOut,
  type PlatformDecisionOut,
  type PlatformExtractionAttemptOut,
  type PlatformFactType,
  type PlatformUserFlagOut,
  type PlatformValueOut,
} from "../api/hooks";
import { refusalText } from "../api/refusals";
import { ExternalLink, safeHttpUrl } from "../components/ExternalLink";
import { labelCurrency, storedCurrency } from "../components/currency";
import { LocatedPassages, MISSING_FLAGS } from "../components/LocatedPassages";
import { adminTabPath, safeAdminBack } from "../nav";
import { formatMarketCap } from "../workbench/format";
import { CorrectForm, blankInit, initFromCandidate, initFromValue, type CorrectInit } from "./CorrectForm";
import { FactSearch } from "./FactSearch";
import { ClosedFlags, OpenFlags } from "./FlagsFromUsers";
import { GapBadge, VendorEvidence } from "./VendorCheck";
import {
  DECISION_NOTE_HELP,
  EXTRACT_NOTE,
  FACT_TITLE,
  PINNED_FLAG,
  PINNED_HELD_WORDS,
  UNDO_OF_UNDO_WORDS,
  annualWords,
  attemptWords,
  capUnknownWords,
  countsFromWords,
  day,
  decisionHead,
  decisionWords,
  explainBody,
  extractLine,
  isOpen,
  isStanding,
  lowerFirst,
  noteReady,
  approveRefusal,
  paceWords,
  pinEventOf,
  pinWords,
  setWords,
  statusWords,
  undoOf,
  valueWords,
} from "./factWords";

// The steward's company page (V2 W4b, /admin/facts/:securityId): a company's share count and cash/burn, each with its
// state, who set it and when, its filing and date, the evidence behind a waiting candidate, the six actions
// (Approve, Fix, Dismiss, Undo, Pin, Unpin; Fix is the `correct` action, S15) and the history. Workbench interaction principles: every action
// has a way back on this page (an undo cannot itself be undone, so the page says to decide again); nothing
// vanishes (a dismissed candidate and an undone decision stay on screen, gray); loudness marks only what awaits
// the steward. A refusal shows the server's own sentence, as given, inside the block that made the call. Approve and
// Fix each need the steward's note (at least LIMITS.decisionNoteMin characters: the filing, the sentence that decides
// it, the second source); it is stored on the decision and shown, as plain text, wherever the decision is.

type AnyMutation = { isError: boolean; error: unknown; isPending: boolean; variables?: unknown };

interface Mutations {
  approve: ReturnType<typeof useApproveCandidate>;
  correct: ReturnType<typeof useCorrectValue>;
  dismiss: ReturnType<typeof useDismissCandidate>;
  undo: ReturnType<typeof useUndoDecision>;
  pin: ReturnType<typeof usePinValue>;
  unpin: ReturnType<typeof useUnpinValue>;
}

/** What the page carries about the company's flags of one origin (its users' flags, or its audit findings), for ONE
 *  value. `shown` / `total` count every closed row of that origin for the company (both values), loaded against all,
 *  so "Show older" is honest. */
interface FlagProps {
  open: PlatformUserFlagOut[];
  closed: PlatformUserFlagOut[];
  shown: number;
  total: number;
  close: ReturnType<typeof useCloseFlag>;
  reopen: ReturnType<typeof useReopenFlag>;
  paging: { isFetching: boolean; error: string | null };
  onOlder: () => void;
}

/** The fact type a write was made for (every write's variables carry it; a fix's body does). */
function factTypeOfVars(vars: unknown): string | null {
  const v = vars as { factType?: string; body?: { fact_type?: string } } | undefined;
  return v?.factType ?? v?.body?.fact_type ?? null;
}

/** The server's refusal for THIS value, from whichever write last failed on it: its sentence exactly as sent. */
function errorFor(factType: PlatformFactType, m: Mutations): string | null {
  for (const x of Object.values(m) as AnyMutation[]) {
    if (x.isError && factTypeOfVars(x.variables) === factType) {
      return apiErrorText(x.error) ?? "The request was refused.";
    }
  }
  return null;
}

/** A filing link through ExternalLink (a data-fed URL never goes in a bare anchor), or the plain words saying there is none. */
function FilingLink({ href }: { href: string | null | undefined }) {
  return safeHttpUrl(href) ? (
    <ExternalLink href={href} title={href ?? undefined}>
      filing ↗
    </ExternalLink>
  ) : (
    <span className="cf-quiet">no filing link</span>
  );
}

function Flags({ flags }: { flags: string[] }) {
  return (
    <>
      {flags
        .filter((f) => f !== PINNED_FLAG)
        .map((f) => (
          <span className={MISSING_FLAGS.has(f) ? "rflag missing" : "rflag"} key={f}>
            {MISSING_FLAGS.has(f) ? "∅" : "⚠"} {f}
          </span>
        ))}
    </>
  );
}

/** Explain in plain English: an aid grounded in the located passage, never a value. Flag candidates only; a click. */
function Explain({ c }: { c: PlatformCandidateOut }) {
  const explain = useExplainFlag(explainBody(c) as ExtractedFact);
  return (
    <div className="drafted-wrap">
      <button
        type="button"
        className="wb-mini ghost"
        aria-label="Explain in plain English"
        onClick={() => explain.refetch()}
        disabled={explain.isFetching}
      >
        {explain.isFetching ? "Explaining…" : "✦ Explain in plain English"}
      </button>
      {explain.data?.grounded && (
        <div className="drafted">
          <span className="wb-author">drafted</span>
          <span className="drafted-text">{explain.data.explanation}</span>
        </div>
      )}
      {explain.data && !explain.data.grounded && !explain.isFetching && (
        <div className="drafted muted">
          No plain-English read grounded in the passage — read the excerpt above.
        </div>
      )}
      {explain.isError && !explain.isFetching && (
        <div className="drafted muted">
          {refusalText(explain.error) ??
            `Couldn't reach the explainer${apiErrorText(explain.error) ? ` — ${apiErrorText(explain.error)}` : ""}. Click Explain to try again.`}
        </div>
      )}
    </div>
  );
}

/** What a flag candidate holds: the raw value, flags, filing and date, who found it, and the located passages. */
function CandidateEvidence({ c }: { c: PlatformCandidateOut }) {
  const unreadable = c.passages_unreadable ?? 0;
  return (
    <div className="cf-evidence" data-testid="cf-candidate-evidence">
      <div>
        <b>{valueWords(c.fact_type, c, labelCurrency(c.statement_currency, c.flags))}</b> <Flags flags={c.flags ?? []} />
      </div>
      {(c.flags ?? []).includes(PINNED_FLAG) && <div className="cf-quiet">{PINNED_HELD_WORDS}</div>}
      <div className="cf-quiet">
        <FilingLink href={c.source_ref} /> dated {c.event_date ?? "unknown"} · found by {c.source ?? "the extractor"}{" "}
        on {day(c.recorded_at)}
        {c.filing_accession ? ` · accession ${c.filing_accession}` : ""}
      </div>
      {paceWords(c.pace) && (
        <div className="cf-quiet" data-testid="cf-candidate-pace">
          {paceWords(c.pace, labelCurrency(c.statement_currency, c.flags))}
          {c.pace?.caveat ? `. ${c.pace.caveat}` : ""}
        </div>
      )}
      {c.note?.trim() && <div className="cf-quiet">{c.note}</div>}
      {unreadable > 0 && (
        <div className="cf-quiet">
          {unreadable} stored {unreadable === 1 ? "passage" : "passages"} could not be read
        </div>
      )}
      <LocatedPassages passages={c.located_passages ?? []} />
      {c.outcome === "flag" && <Explain c={c} />}
    </div>
  );
}

/** The steward's required note for an Approve: a labeled box, what belongs in it, and the button, disabled until the
 *  note is long enough. The typed note stays after a refusal, so the server's sentence can be answered in place. */
function ApproveNote({
  busy,
  onApprove,
  children,
}: {
  busy: boolean;
  onApprove: (note: string) => void;
  children?: ReactNode;
}) {
  const [note, setNote] = useState("");
  return (
    <div className="cf-approve" data-testid="cf-approve-note">
      <label className="cf-field wide">
        Approve note (required)
        <textarea
          className="cf-note"
          rows={2}
          maxLength={LIMITS.prose}
          value={note}
          onChange={(e) => setNote(e.target.value)}
        />
      </label>
      <div className="cf-quiet">{DECISION_NOTE_HELP}</div>
      <div className="cf-row">
        <button
          type="button"
          className="adm-minibtn primary"
          disabled={busy || !noteReady(note)}
          onClick={() => onApprove(note.trim())}
        >
          Approve
        </button>
        {children}
      </div>
    </div>
  );
}

/** Extract now (W4d): a quiet button that reads the company's latest SEC filings on a click, the honest note of what
 *  it can change, and, after a click, one line per value type (or the failure's reason, or the server's refusal,
 *  exactly as sent). It is not a steward decision, so there is no Undo here: the way back is Fix or Pin. */
function ExtractNow({
  securityId,
  extract,
  busy,
}: {
  securityId: string;
  extract: ReturnType<typeof useExtractNow>;
  busy: boolean;
}) {
  const out = extract.data && extract.data.company.security_id === securityId ? extract.data : undefined;
  const attempt = !extract.isPending ? out?.attempt : undefined;
  const refusal = extract.isError && !extract.isPending ? (apiErrorText(extract.error) ?? "The request was refused.") : null;
  return (
    <div className="cf-extract" data-testid="cf-extract">
      <div className="cf-row">
        <button
          type="button"
          className="adm-minibtn adm-ghost"
          disabled={busy}
          onClick={() => extract.mutate({ securityId })}
        >
          {extract.isPending ? "Extracting…" : "Extract now"}
        </button>
        <span className="cf-quiet">{EXTRACT_NOTE}</span>
      </div>
      {attempt && attempt.status === "error" && (
        <div className="adm-err" role="alert">
          The extraction failed: {attempt.error ?? "no reason recorded"}
        </div>
      )}
      {attempt && attempt.status !== "error" && (
        <ul className="cf-extract-result">
          <li className="cf-quiet" data-testid="cf-extract-line">
            {extractLine("shares_outstanding", attempt.shares)}
          </li>
          <li className="cf-quiet" data-testid="cf-extract-line">
            {extractLine("cash_burn", attempt.cash_burn)}
          </li>
        </ul>
      )}
      {refusal && (
        <div className="adm-err" role="alert">
          {refusal}
        </div>
      )}
    </div>
  );
}

/** The company's approximate market cap today, quiet (display only, never a call input); a withheld cap says the
 *  specific reason the cap rule gave, in words ("withheld" or "unknown": `capUnknownWords`). Nothing when no cap was computed and none is known. */
function CapLine({ d }: { d: CompanyValuesOut }) {
  if (d.cap_usd != null && d.cap_tier != null) {
    return (
      <div className="cf-quiet" data-testid="cf-cap">
        Market cap ~{formatMarketCap(d.cap_usd)} ({d.cap_tier}), approximate: the latest close times the share count
        shown
      </div>
    );
  }
  const why = capUnknownWords(d.cap_gap, d.cap_note);
  if (!why) return null;
  return (
    <div className="cf-quiet" data-testid="cf-cap">
      {why.lead}: {why.full}
    </div>
  );
}

function ValueBlock({
  securityId,
  v,
  m,
  busy,
  attempts,
  fl,
  af,
}: {
  securityId: string;
  v: PlatformValueOut;
  m: Mutations;
  busy: boolean;
  attempts: PlatformExtractionAttemptOut[];
  fl: FlagProps;
  af: FlagProps;
}) {
  const factType = v.fact_type as PlatformFactType;
  const formKey = useRef(0);
  const [form, setForm] = useState<{ key: number; init: CorrectInit } | null>(null);
  const openForm = (init: CorrectInit) => setForm({ key: ++formKey.current, init });
  const [dismissOpen, setDismissOpen] = useState(false);
  const [reason, setReason] = useState("");
  // an older candidate reopened in the history: its Approve opens its own note box
  const [approveOlder, setApproveOlder] = useState<string | null>(null);
  const [pinNote, setPinNote] = useState("");
  const [histOpen, setHistOpen] = useState(false);

  // a write's answer replaces the read: whatever form was open has done its job
  useEffect(() => {
    setForm(null);
    setDismissOpen(false);
    setReason("");
    setPinNote("");
  }, [v]);

  const status = statusWords(v);
  const value = v.value ?? null;
  const annual = value ? annualWords(value.source, value.valid_from) : null;
  const waiting = v.awaiting ?? v.pending ?? null;
  const pending = v.awaiting == null && v.pending != null;
  const decisions = v.decisions ?? [];
  const candidates = v.candidates ?? [];
  const versions = v.versions ?? [];
  const pinEvent = pinEventOf(v);
  // an older candidate's open note box, and its typed text, outlive a background refetch: it closes only when that
  // candidate is no longer an open, superseded flag (approved, dismissed or gone)
  const olderStillOpen =
    approveOlder !== null &&
    candidates.some((c, i) => c.id === approveOlder && c.outcome === "flag" && isOpen(c) && i > 0);
  useEffect(() => {
    if (approveOlder !== null && !olderStillOpen) setApproveOlder(null);
  }, [approveOlder, olderStillOpen]);
  const error = errorFor(factType, m);

  const lastStanding = decisions.find(isStanding);
  const newest = decisions[0];
  const undoneOne =
    newest?.action === "undo" ? decisions.find((d) => d.id === newest.revokes) : undefined;
  const versionOf = (d: PlatformDecisionOut) => versions.find((x) => x.id === d.fact_id);

  const undo = (d: PlatformDecisionOut) =>
    m.undo.mutate({ securityId, factType, decisionId: d.id });
  const approve = (c: PlatformCandidateOut, note: string) =>
    m.approve.mutate({ securityId, factType, candidateId: c.id, note });
  const correctAgain = (d: PlatformDecisionOut) => {
    const ver = versionOf(d);
    if (ver) openForm(initFromValue(ver));
  };
  const canCorrectAgain = (d: PlatformDecisionOut) => d.action === "correct" && versionOf(d) != null;

  return (
    <section className="cf-block" data-testid={`cf-${v.fact_type === "shares_outstanding" ? "shares" : v.fact_type}`}>
      <h2 className="cf-h">{FACT_TITLE[factType] ?? v.fact_type}</h2>

      <div className={`cf-status${status.loud ? " cf-loud" : ""}`} data-testid="cf-status">
        <b>{status.label}</b>
        {value && (
          <>
            {" · "}
            {valueWords(v.fact_type, value, storedCurrency(value))}
            {paceWords(value.pace) && (
              <>
                {" · "}
                <span data-testid="cf-pace">{paceWords(value.pace, storedCurrency(value))}</span>
              </>
            )}
            {annual && (
              <>
                {" · "}
                <span data-testid="cf-annual">{annual}</span>
              </>
            )}
            {" · "}
            <FilingLink href={value.source_ref} /> dated {day(value.valid_from)}
            {" · "}
            {setWords(value.ratified_by, value.recorded_at)}
          </>
        )}
      </div>
      {/* Massive.com's reference for the share count (steward evidence, folded and quiet; the badge only when the
          count shown differs, WB#3). No stored reading: nothing renders */}
      {v.vendor_check && (
        <div className="cf-vendor">
          <GapBadge v={v.vendor_check} />
          <VendorEvidence v={v.vendor_check} />
        </div>
      )}
      {/* the pace caveat (V2 extractor correctness PR 3): quiet, only when last quarter is far off the year-to-date
          pace; a caveat on the applied value, never something the steward owes a decision on */}
      {value?.pace?.caveat && (
        <div className="cf-quiet" data-testid="cf-pace-caveat">
          {value.pace.caveat}
        </div>
      )}

      {/* withheld on the Stale companies tab: users see no count and no market cap from it on a live view */}
      {v.withheld && (
        <div className="cf-pin">
          <span className="cf-chip" data-testid="cf-withheld-chip">
            Withheld (Stale companies tab): users see no count and no market cap from it; a view of a past date and
            Track Record&apos;s cap tier at a past arm date are unchanged
          </span>
        </div>
      )}

      {v.pinned && (
        <div className="cf-pin">
          <span className="cf-chip" data-testid="cf-pin-chip">
            Pinned: new filings wait for you
          </span>
          {pinEvent && (
            <span className="cf-quiet" data-testid="cf-pin-who">
              {" "}
              {pinWords(pinEvent)}
            </span>
          )}
        </div>
      )}

      {pending && waiting && (
        <div className="cf-pending cf-loud" data-testid="cf-pending">
          A newer filing ({waiting.event_date ?? "undated"}) is awaiting you
        </div>
      )}

      <OpenFlags
        securityId={securityId}
        flags={fl.open}
        decisions={decisions}
        busy={busy}
        close={fl.close}
        reopen={fl.reopen}
      />
      <OpenFlags
        origin="audit"
        securityId={securityId}
        flags={af.open}
        decisions={decisions}
        busy={busy}
        close={af.close}
        reopen={af.reopen}
      />

      {waiting && (
        <div className="cf-candidate" data-testid="cf-candidate">
          <CandidateEvidence c={waiting} />
          {approveRefusal(waiting) === null ? (
            <ApproveNote key={waiting.id} busy={busy} onApprove={(note) => approve(waiting, note)}>
              <button type="button" className="adm-minibtn" disabled={busy} onClick={() => openForm(initFromCandidate(waiting))}>
                Fix…
              </button>
              <button type="button" className="adm-minibtn" disabled={busy} onClick={() => setDismissOpen((o) => !o)}>
                Dismiss…
              </button>
            </ApproveNote>
          ) : (
            <div className="cf-row">
              {/* no value to approve (rule zero), or a count held for its share basis: the server refuses it too; Fix
                  is the way through */}
              <span className="cf-quiet" data-testid="cf-no-value-offered">
                {approveRefusal(waiting)}
              </span>
              <button type="button" className="adm-minibtn" disabled={busy} onClick={() => openForm(initFromCandidate(waiting))}>
                Fix…
              </button>
              <button type="button" className="adm-minibtn" disabled={busy} onClick={() => setDismissOpen((o) => !o)}>
                Dismiss…
              </button>
            </div>
          )}
          {dismissOpen && (
            <div className="cf-row">
              <input
                type="text"
                className="cf-note"
                aria-label="Reason for dismissing"
                placeholder="Why dismiss this candidate?"
                value={reason}
                onChange={(e) => setReason(e.target.value)}
              />
              <button
                type="button"
                className="adm-minibtn primary"
                disabled={busy || !reason.trim()}
                onClick={() => m.dismiss.mutate({ securityId, factType, candidateId: waiting.id, reason: reason.trim() })}
              >
                Dismiss
              </button>
              <button type="button" className="adm-minibtn adm-ghost" onClick={() => setDismissOpen(false)}>
                Cancel
              </button>
            </div>
          )}
        </div>
      )}

      {lastStanding && (
        <div className="cf-last cf-quiet" data-testid="cf-last-decision">
          {decisionWords(lastStanding)}{" "}
          <button type="button" className="adm-minibtn" disabled={busy} onClick={() => undo(lastStanding)}>
            Undo
          </button>
        </div>
      )}

      {undoneOne && (
        <div className="cf-last cf-quiet" data-testid="cf-undone-note">
          {decisionHead(undoneOne)} was undone
          {undoneOne.reason?.trim() ? ` (its note: ${undoneOne.reason.trim()})` : ""}.{" "}
          {undoneOne.action === "correct" && canCorrectAgain(undoneOne) ? (
            <button type="button" className="adm-minibtn" disabled={busy} onClick={() => correctAgain(undoneOne)}>
              Fix again
            </button>
          ) : (
            <span>{UNDO_OF_UNDO_WORDS}</span>
          )}
        </div>
      )}

      {form && (
        <CorrectForm
          key={form.key}
          factType={factType}
          init={form.init}
          busy={busy}
          onSave={(body) => m.correct.mutate({ securityId, body })}
          onCancel={() => setForm(null)}
        />
      )}

      <div className="cf-row cf-quiet-row">
        {!waiting && !form && (
          <button
            type="button"
            className="adm-minibtn adm-ghost"
            disabled={busy}
            onClick={() => openForm(value ? initFromValue(value) : blankInit)}
          >
            Fix…
          </button>
        )}
        <input
          type="text"
          className="cf-note"
          aria-label="Pin note (optional)"
          placeholder="Pin note (optional)"
          value={pinNote}
          onChange={(e) => setPinNote(e.target.value)}
        />
        {v.pinned ? (
          <button
            type="button"
            className="adm-minibtn adm-ghost"
            disabled={busy}
            onClick={() =>
              m.unpin.mutate({ securityId, factType, ...(pinNote.trim() ? { note: pinNote.trim() } : {}) })
            }
          >
            Unpin
          </button>
        ) : (
          <button
            type="button"
            className="adm-minibtn adm-ghost"
            disabled={busy}
            onClick={() =>
              m.pin.mutate({ securityId, factType, ...(pinNote.trim() ? { note: pinNote.trim() } : {}) })
            }
          >
            Pin
          </button>
        )}
      </div>

      {error && (
        <div className="adm-err" role="alert">
          {error}
        </div>
      )}

      <button
        type="button"
        className="adm-linkbtn"
        aria-expanded={histOpen}
        onClick={() => setHistOpen((o) => !o)}
      >
        {histOpen ? "▾ History" : "▸ History"}
      </button>
      {histOpen && (
        <div className="cf-history">
          <h3 className="cf-h3">Versions</h3>
          <ul data-testid="cf-versions">
            {versions.length === 0 && <li className="cf-quiet">No stored value.</li>}
            {versions.map((x) => {
              const dec = decisions.find((d) => d.fact_id === x.id && d.undone);
              const undoer = dec ? undoOf(dec, decisions) : undefined;
              return (
                <li key={x.id} data-testid="cf-version-row" className={x.set_aside ? "cf-undone" : undefined}>
                  {valueWords(v.fact_type, x, storedCurrency(x))} · dated {day(x.valid_from)} · <FilingLink href={x.source_ref} /> ·{" "}
                  {setWords(x.ratified_by, x.recorded_at)}
                  {countsFromWords(v.fact_type, x) && (
                    <span className="cf-quiet" data-testid="cf-version-counts-from">
                      {" "}
                      · {countsFromWords(v.fact_type, x)}
                    </span>
                  )}
                  {x.set_aside && (
                    <b>
                      {" "}
                      · undone{undoer ? ` by ${undoer.decided_by} on ${day(undoer.recorded_at)}` : ""}
                    </b>
                  )}
                </li>
              );
            })}
          </ul>

          <h3 className="cf-h3">Decisions</h3>
          <ul data-testid="cf-decisions">
            {decisions.some((d) => d.action === "undo") && <li className="cf-quiet">{UNDO_OF_UNDO_WORDS}</li>}
            {decisions.length === 0 && <li className="cf-quiet">No decisions yet.</li>}
            {decisions.map((d) => {
              const undoer = d.undone ? undoOf(d, decisions) : undefined;
              return (
                <li key={d.id} data-testid="cf-decision-row" className={d.undone ? "cf-undone" : undefined}>
                  {decisionWords(d)}
                  {d.undone && (
                    <b>
                      {" "}
                      · undone{undoer ? ` by ${undoer.decided_by} on ${day(undoer.recorded_at)}` : ""}
                    </b>
                  )}{" "}
                  {isStanding(d) && (
                    <button type="button" className="adm-minibtn" disabled={busy} onClick={() => undo(d)}>
                      Undo
                    </button>
                  )}
                  {d.undone && canCorrectAgain(d) && (
                    <button type="button" className="adm-minibtn" disabled={busy} onClick={() => correctAgain(d)}>
                      Fix again
                    </button>
                  )}
                </li>
              );
            })}
          </ul>

          <h3 className="cf-h3">Candidates</h3>
          <ul data-testid="cf-candidates">
            {candidates.length === 0 && <li className="cf-quiet">No candidates.</li>}
            {candidates.map((c, i) => {
              const gray = c.decision != null && (c.decision.action === "dismiss" || c.decision.undone);
              const reopenedOlder = c.outcome === "flag" && isOpen(c) && i > 0;
              return (
                <li key={c.id} data-testid="cf-candidate-row" className={gray ? "cf-undone" : undefined}>
                  {c.outcome === "flag"
                    ? `${valueWords(c.fact_type, c, labelCurrency(c.statement_currency, c.flags))} · dated ${c.event_date ?? "unknown"} · `
                    : `Nothing found${c.reason ? `: ${c.reason}` : ""} · ${day(c.recorded_at)}`}
                  {c.outcome === "flag" && <FilingLink href={c.source_ref} />}
                  {c.outcome === "flag" &&
                    (c.decision ? (
                      <> · {lowerFirst(decisionWords(c.decision))}</>
                    ) : reopenedOlder ? (
                      <> · open, superseded by a newer candidate</>
                    ) : (
                      <> · open</>
                    ))}{" "}
                  {reopenedOlder && approveRefusal(c) === null && (
                    <button
                      type="button"
                      className="adm-minibtn"
                      aria-expanded={approveOlder === c.id}
                      disabled={busy}
                      onClick={() => setApproveOlder((cur) => (cur === c.id ? null : c.id))}
                    >
                      Approve…
                    </button>
                  )}
                  {reopenedOlder && approveRefusal(c) === null && approveOlder === c.id && (
                    <ApproveNote key={c.id} busy={busy} onApprove={(note) => approve(c, note)}>
                      <button type="button" className="adm-minibtn adm-ghost" onClick={() => setApproveOlder(null)}>
                        Cancel
                      </button>
                    </ApproveNote>
                  )}
                  {reopenedOlder && approveRefusal(c) !== null && <span className="cf-quiet">{approveRefusal(c)}</span>}
                </li>
              );
            })}
          </ul>

          <ClosedFlags
            securityId={securityId}
            flags={fl.closed}
            busy={busy}
            close={fl.close}
            reopen={fl.reopen}
            shown={fl.shown}
            total={fl.total}
            paging={fl.paging}
            onOlder={fl.onOlder}
          />
          <ClosedFlags
            origin="audit"
            securityId={securityId}
            flags={af.closed}
            busy={busy}
            close={af.close}
            reopen={af.reopen}
            shown={af.shown}
            total={af.total}
            paging={af.paging}
            onOlder={af.onOlder}
          />

          <h3 className="cf-h3">Recent extraction attempts</h3>
          <ul data-testid="cf-attempts">
            {attempts.length === 0 && <li className="cf-quiet">No extraction attempts yet.</li>}
            {attempts.map((a) => (
              <li key={a.id} data-testid="cf-attempt-row" className="cf-quiet">
                {attemptWords(a, factType)}
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}

export function CompanyFacts({
  securityId,
  asof,
  header,
  back = null,
  variant = "page",
  lead,
}: {
  securityId: string;
  asof: string | null;
  header?: ReactNode;
  /** the ?back= the page was opened with: "Back to Admin" returns there when it is an Admin path */
  back?: string | null;
  /** "panel": the body only, inside the Admin side panel (its header names the company; no way back, no title, no
   *  search, since the list stays beside it) */
  variant?: "page" | "panel";
  /** which value's block comes first: the Cash & burn tab leads with cash and burn, everywhere else with the share
   *  count. The other block stays right below it, never hidden (WB#2). The full page opened from Cash & burn (its
   *  ?back= is that tab) leads the same way. */
  lead?: "shares" | "cash_burn";
}) {
  const safeBack = safeAdminBack(back);
  const backTo = safeBack ?? adminTabPath("facts-flags", asof);
  const leadWith = lead ?? (safeBack?.startsWith("/admin/cash-burn") ? "cash_burn" : "shares");
  const q = useCompanyValues(securityId);
  const m: Mutations = {
    approve: useApproveCandidate(),
    correct: useCorrectValue(),
    dismiss: useDismissCandidate(),
    undo: useUndoDecision(),
    pin: usePinValue(),
    unpin: useUnpinValue(),
  };
  const extract = useExtractNow();
  const close = useCloseFlag();
  const reopen = useReopenFlag();
  // a company's writes hold its lock, so one at a time (an extraction, a flag's close or reopen write too)
  const busy =
    (Object.values(m) as AnyMutation[]).some((x) => x.isPending) ||
    extract.isPending ||
    close.isPending ||
    reopen.isPending;
  const d = q.data;
  const attempts = d?.attempts ?? [];

  // the flags: every open one and the first page of closed ones come with the company; "Show older" reads more pages
  const [extraPages, setExtraPages] = useState(0);
  const first = d?.flags?.closed ?? [];
  const older = useClosedFlagPages(securityId, extraPages, d?.flags?.closed_limit ?? 20);
  const closedAll = [...first, ...older.rows.filter((r) => !first.some((f) => f.id === r.id))].filter(
    (r, i, all) => all.findIndex((x) => x.id === r.id) === i,
  );
  const flagsFor = (type: string): FlagProps => ({
    open: (d?.flags?.open ?? []).filter((f) => f.value_type === type),
    closed: closedAll.filter((f) => f.value_type === type),
    shown: closedAll.length,
    total: d?.flags?.closed_total ?? 0,
    close,
    reopen,
    paging: {
      isFetching: older.isFetching,
      error: older.isError ? (apiErrorText(older.error) ?? "The older flags could not be read.") : null,
    },
    onOlder: () => setExtraPages((n) => n + 1),
  });
  // the audit findings (0228): their own block, paged on their own
  const [findingPages, setFindingPages] = useState(0);
  const firstFindings = d?.findings?.closed ?? [];
  const olderFindings = useClosedFlagPages(securityId, findingPages, d?.findings?.closed_limit ?? 20, "audit");
  const findingsAll = [
    ...firstFindings,
    ...olderFindings.rows.filter((r) => !firstFindings.some((f) => f.id === r.id)),
  ].filter((r, i, all) => all.findIndex((x) => x.id === r.id) === i);
  const findingsFor = (type: string): FlagProps => ({
    open: (d?.findings?.open ?? []).filter((f) => f.value_type === type),
    closed: findingsAll.filter((f) => f.value_type === type),
    shown: findingsAll.length,
    total: d?.findings?.closed_total ?? 0,
    close,
    reopen,
    paging: {
      isFetching: olderFindings.isFetching,
      error: olderFindings.isError
        ? (apiErrorText(olderFindings.error) ?? "The older findings could not be read.")
        : null,
    },
    onOlder: () => setFindingPages((n) => n + 1),
  });
  const body = (
    <>
      {q.isLoading && <div className="cf-quiet">Loading…</div>}
      {q.isError && (
        <div className="adm-err" role="alert">
          {apiErrorText(q.error) ?? "Couldn't load this company."}
        </div>
      )}
      {d && (
        <>
          <ExtractNow securityId={securityId} extract={extract} busy={busy} />
          <CapLine d={d} />
          {(leadWith === "cash_burn" ? [d.cash_burn, d.shares] : [d.shares, d.cash_burn]).map((v) => (
            <ValueBlock
              key={v.fact_type}
              securityId={securityId}
              v={v}
              m={m}
              busy={busy}
              attempts={attempts}
              fl={flagsFor(v.fact_type)}
              af={findingsFor(v.fact_type)}
            />
          ))}
        </>
      )}
    </>
  );

  if (variant === "panel") {
    return (
      <div className="cf-wrap cf-in-panel" data-testid="cf-panel-body">
        {body}
      </div>
    );
  }
  return (
    <div className="cf-page">
      {header}
      <div className="cf-wrap">
        <div className="cf-head">
          <Link className="adm-linkbtn" to={backTo}>
            ← Back to Admin
          </Link>
          <h1 className="cf-title">
            {d ? (
              <>
                <span className="cf-ticker">{d.ticker ?? "(no ticker)"}</span>{" "}
                <span className="cf-name">{d.name ?? ""}</span>
              </>
            ) : (
              "Shared facts"
            )}
          </h1>
          <FactSearch asof={asof} back={safeAdminBack(back)} />
        </div>
        {body}
      </div>
    </div>
  );
}
