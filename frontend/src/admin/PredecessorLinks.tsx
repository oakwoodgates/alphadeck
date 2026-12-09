import { useState } from "react";

import type {
  AdminPredecessorAckOut,
  AdminPredecessorCandidateOut,
  AdminPredecessorLinkOut,
  AdminPredecessorRowOut,
} from "../api/hooks";
import { useLinkPredecessor, useNoPredecessor, useRevokeNoPredecessor, useUndoPredecessorLink } from "../api/hooks";
import { errText } from "../workbench/format";
import { Evidence, evidenceSummary } from "./fold";

// S31 — the predecessor links in the Successor CIK section of "Price feed repairs" (docs/ADMIN.md). A member
// that is a SUCCESSOR ISSUER (its own 8-K12B / 8-K12G3) has its company's earlier filings under a predecessor's
// CIK, so every filing reader sees a company born on the succession date. The pass RECOMMENDS the predecessor
// only when exactly one sibling master row qualifies (same ticker on another CIK that SEC's ticker map lists no
// symbol for); otherwise the steward types the CIK the company's own 8-K12B names. Nothing links until the
// steward clicks (invariant #10), and every link has its Undo beside it (WB#1). A linked row stays listed with
// its Undo; an undone link brings the row back as owed (WB#2).
//
// RELEVANCE (the pass's rules, docs/ADMIN.md): a row is loud only while it is OWED. One whose newest succession
// report is older than the window, or whose history already sits on its own SEC number, or that the steward marked
// "No link needed", grays into the quiet fold with its reason in plain words, still linkable (WB#2, WB#3). A row
// whose own CIK filed a Form 15 or 25 after its succession report looks like the predecessor itself: it stays loud
// with its own label and no Link, UNLESS the CIK kept reporting (a periodic report after its newest exit form, and it
// still lists a ticker: `reporting_after_exit`). Then the exit form retired a class, not the company: it is shown
// quietly in the evidence with why it does not count, and the row follows the other rules.

/** A CIK the steward may type: digits only (the zero padding optional), never all zeros. */
export const validCik = (s: string): boolean => /^\d{1,10}$/.test(s.trim()) && /[1-9]/.test(s);

/** Is this row owed? The pass's `owed` (an older backend without it: no link stands). */
export const predecessorIsOwed = (r: AdminPredecessorRowOut): boolean => r.owed ?? !r.linked;

/** Owed here: the rows no link, no "No link needed" and no relevance rule has quieted. */
export const predecessorOwed = (rows: AdminPredecessorRowOut[] | null | undefined): number =>
  (rows ?? []).filter(predecessorIsOwed).length;

const years = (days: number | null | undefined): string => {
  if (days == null || days <= 0) return "the relevance window";
  const y = Math.round(days / 365.25);
  return `${y} year${y === 1 ? "" : "s"}`;
};

/** Why a row sits in the quiet fold, in plain words; null when it does not (owed or linked). */
export function quietWords(r: AdminPredecessorRowOut): string | null {
  if (r.linked || predecessorIsOwed(r)) return null;
  if (r.acknowledgment) return "marked no link needed";
  if (r.quiet_reason === "stale_report") return `report older than ${years(r.relevance_days)}`;
  if (r.quiet_reason === "own_history") return "history already on this company's own SEC number";
  return null;
}

/** The evidence fold's summary: the succession report, then the predecessor's row (or that none was found). */
export function predecessorEvidence(r: AdminPredecessorRowOut): string {
  const qualifying = r.candidates.filter((c) => c.qualifies).length;
  return evidenceSummary([
    r.succession_filings.length > 0 && "the succession report",
    r.exit_filing && (r.reporting_after_exit ? "its own Form 15 or 25 (does not count)" : "its own Form 15 or 25"),
    r.own_history && "its own earlier report",
    r.wrong_direction
      ? false
      : r.recommended
        ? "the predecessor's row and its filings"
        : r.candidates.length === 0
          ? "no predecessor row found"
          : qualifying > 1
            ? `${qualifying} rows qualify, so none is recommended`
            : "no other row qualifies",
  ]);
}

const thesesText = (row: { theses?: { name: string }[] }) =>
  (row.theses ?? []).map((t) => t.name).join(", ");

/** What SEC's ticker map says of a sibling's CIK tonight, the fact the recommendation keys on. */
function listedWords(c: AdminPredecessorCandidateOut): string {
  if (c.listed == null) return `SEC's ticker map could not be read for that CIK${c.error ? ` (${c.error})` : ""}`;
  if (c.listed.length === 0) return "SEC's ticker map lists no symbol for that CIK tonight";
  return `SEC's ticker map still lists ${c.listed.join(", ")} for that CIK, so it is not a predecessor`;
}

/** One sibling master row as evidence: the row, the map's verdict, and the CIK's own EDGAR record. */
function CandidateEvidence({ c }: { c: AdminPredecessorCandidateOut }) {
  const dereg = c.deregistrations[0];
  const former = c.former_names[0]?.name;
  return (
    <>
      <div className="adm-sub" data-testid="adm-predecessor-candidate">
        Our master also holds <b>{c.ticker ?? "this name"}</b> on CIK <b>{c.cik}</b>
        {c.master_name ? <> ({c.master_name})</> : null} · {listedWords(c)}
      </div>
      {(dereg || c.entity_name) && (
        <div className="adm-sub">
          CIK {c.cik}
          {dereg ? (
            <>
              {" "}
              filed <span className="adm-mono">{dereg.form}</span> {dereg.filed} (deregistration)
            </>
          ) : null}
          {c.entity_name ? <> · EDGAR name &quot;{c.entity_name}&quot;</> : null}
          {former ? <> (formerly {former})</> : null}
        </div>
      )}
    </>
  );
}

/** The standing link on its row: what was linked, and its Undo (WB#1). */
function LinkedLine({ link, busy, onUndo }: { link: AdminPredecessorLinkOut; busy: boolean; onUndo: () => void }) {
  return (
    <div className="adm-repair-act" data-testid="adm-predecessor-linked">
      <span>
        linked predecessor CIK <b>{link.predecessor_cik}</b> — the next nightly pass reads its filings too; each
        counts from its own SEC acceptance
      </span>
      <button type="button" className="adm-minibtn" disabled={busy} onClick={onUndo}>
        Undo link
      </button>
      {link.current_cik && link.current_cik !== link.successor_cik ? (
        <span className="adm-sub">
          the master&apos;s CIK is now {link.current_cik} (linked to {link.successor_cik})
        </span>
      ) : null}
    </div>
  );
}

/** The steward's "No link needed" on its row, with its Revoke (WB#1). */
function AckLine({ ack, busy, onRevoke }: { ack: AdminPredecessorAckOut; busy: boolean; onRevoke: () => void }) {
  return (
    <div className="adm-repair-act" data-testid="adm-predecessor-acked">
      <span className="adm-sub">
        No link needed: &quot;{ack.reason}&quot; · {ack.actor} · {ack.created_at.slice(0, 10)} (a new succession
        report reopens it)
      </span>
      <button type="button" className="adm-minibtn" disabled={busy} onClick={onRevoke}>
        Revoke
      </button>
    </div>
  );
}

interface Actions {
  busy: boolean;
  link: (securityId: string, cik: string) => void;
  undo: (linkId: string) => void;
  noLink: (securityId: string, reason: string) => void;
  revoke: (ackId: string) => void;
}

function PredecessorRow({ r, act, quiet }: { r: AdminPredecessorRowOut; act: Actions; quiet: string | null }) {
  const [typed, setTyped] = useState("");
  const [reason, setReason] = useState("");
  const succ = r.succession_filings[0];
  const label = r.ticker ?? r.security_id;
  const held = thesesText(r);
  const exit = r.exit_filing;
  const latestExit = r.latest_exit_filing;
  const carried = r.reporting_after_exit;
  const own = r.own_history;
  return (
    <li data-testid="adm-predecessor-row" className={quiet ? "adm-grayed" : undefined}>
      <div>
        <b>{label}</b> — CIK {r.member_cik}
        {succ ? (
          <>
            {" "}
            filed <span className="adm-mono">{succ.form}</span> {succ.filed}
          </>
        ) : null}{" "}
        (successor issuer){held ? <> · held by {held}</> : null}
        {quiet ? (
          <span className="adm-sub" data-testid="adm-predecessor-quiet-reason">
            {" "}
            · {quiet}
          </span>
        ) : null}
      </div>
      {r.wrong_direction && exit ? (
        <div className="adm-repair-act" data-testid="adm-predecessor-wrong-direction">
          <span className="adm-badge">Looks like the predecessor</span>
          <span className="adm-sub">
            Its own CIK filed <span className="adm-mono">{exit.form}</span> {exit.filed}, after its succession report:
            its successor files under another CIK. This name needs moving to its successor (Successor CIK above, or
            the basket editor); a link here would point the wrong way.
          </span>
        </div>
      ) : null}
      <Evidence summary={predecessorEvidence(r)}>
        {r.succession_filings.map((f) => (
          <div key={f.accession} className="adm-sub" data-testid="adm-predecessor-succession">
            Succession: <span className="adm-mono">{f.form}</span> filed {f.filed} · accession{" "}
            <span className="adm-mono">{f.accession}</span> (this company&apos;s own filing)
          </div>
        ))}
        {own && (
          <div className="adm-sub" data-testid="adm-predecessor-own-history">
            This CIK filed <span className="adm-mono">{own.form}</span> on {own.filed}, before its succession report:
            its earlier history is already on its own SEC number.
          </div>
        )}
        {r.history_window_short && (
          <div className="adm-sub" data-testid="adm-predecessor-window-short">
            EDGAR&apos;s recent list for this CIK starts after its succession report, so whether it filed earlier
            reports could not be told: kept loud.
          </div>
        )}
        {exit && (
          <div className="adm-sub">
            Exit: <span className="adm-mono">{exit.form}</span> filed {exit.filed} · accession{" "}
            <span className="adm-mono">{exit.accession}</span> (this company&apos;s own filing)
          </div>
        )}
        {latestExit && exit && latestExit.accession !== exit.accession && (
          <div className="adm-sub">
            Newest exit: <span className="adm-mono">{latestExit.form}</span> filed {latestExit.filed} · accession{" "}
            <span className="adm-mono">{latestExit.accession}</span>
          </div>
        )}
        {exit && carried && !r.wrong_direction && (
          <div className="adm-sub" data-testid="adm-predecessor-exit-not-counted">
            Does not count: this CIK filed <span className="adm-mono">{carried.form}</span> on {carried.filed}, after
            its newest exit form, and still lists a ticker, so the company kept reporting here (the exit form looks
            like it retired a class of its securities, not the company).
          </div>
        )}
        {r.candidates.map((c) => (
          <CandidateEvidence key={c.cik} c={c} />
        ))}
        {r.candidates.length === 0 && !r.wrong_direction && (
          <div className="adm-sub">
            No other row on our master holds {label} on another CIK, so nothing is recommended (a name match never
            decides a link).
          </div>
        )}
      </Evidence>
      {r.linked ? (
        <LinkedLine link={r.linked} busy={act.busy} onUndo={() => act.undo(r.linked!.id)} />
      ) : r.wrong_direction ? null : r.recommended ? (
        <div className="adm-repair-act">
          <button
            type="button"
            className="adm-minibtn primary"
            disabled={act.busy}
            onClick={() => act.link(r.security_id, r.recommended!)}
          >
            Confirm link: predecessor CIK {r.recommended}
          </button>
          <span className="adm-sub">
            The next nightly pass reads its filings too; each counts from its own SEC acceptance.
          </span>
        </div>
      ) : (
        <div className="adm-repair-act">
          {!quiet && (
            <span className="adm-badge" data-testid="adm-predecessor-unknown">
              Predecessor unknown
            </span>
          )}
          <input
            className="adm-input adm-input-sm"
            type="text"
            inputMode="numeric"
            aria-label={`predecessor CIK for ${label}`}
            placeholder="Predecessor CIK (digits)"
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
            disabled={act.busy}
          />
          <button
            type="button"
            className="adm-minibtn"
            disabled={act.busy || !validCik(typed)}
            onClick={() => act.link(r.security_id, typed.trim())}
          >
            Link typed CIK
          </button>
          <span className="adm-sub">
            The company&apos;s own {succ?.form ?? "succession report"} names its predecessor; read it before typing
            the CIK.
          </span>
        </div>
      )}
      {r.acknowledgment ? (
        <AckLine ack={r.acknowledgment} busy={act.busy} onRevoke={() => act.revoke(r.acknowledgment!.id)} />
      ) : !r.linked ? (
        <div className="adm-repair-act">
          <input
            className="adm-input adm-input-sm"
            type="text"
            aria-label={`reason no predecessor link is needed for ${label}`}
            placeholder="why no link is needed (required)"
            maxLength={500}
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            disabled={act.busy}
          />
          <button
            type="button"
            className="adm-minibtn"
            disabled={act.busy || !reason.trim()}
            onClick={() => act.noLink(r.security_id, reason.trim())}
            data-testid="adm-predecessor-no-link"
          >
            No link needed
          </button>
        </div>
      ) : null}
    </li>
  );
}

/** The predecessor block: the LOUD rows (owed, plus a linked row with its Undo), then the QUIET fold (a row the
 *  relevance rules or the steward's "No link needed" quieted: grayed, its reason in words, still linkable).
 *  Renders nothing when there are no rows (honest loudness, WB#3). */
export function PredecessorRows({ rows, asof }: { rows: AdminPredecessorRowOut[]; asof?: string | null }) {
  const link = useLinkPredecessor();
  const undo = useUndoPredecessorLink();
  const noLink = useNoPredecessor();
  const revoke = useRevokeNoPredecessor();
  if (rows.length === 0) return null;
  const busy = link.isPending || undo.isPending || noLink.isPending || revoke.isPending;
  const failed = [link, undo, noLink, revoke].find((m) => m.isError);
  const act: Actions = {
    busy,
    link: (securityId, cik) => link.mutate({ securityId, cik }),
    undo: (linkId) => undo.mutate({ linkId }),
    noLink: (securityId, reason) => noLink.mutate({ securityId, reason }),
    revoke: (ackId) => revoke.mutate({ ackId }),
  };
  const owed = rows.filter(predecessorIsOwed);
  const loud = rows.filter((r) => predecessorIsOwed(r) || r.linked);
  const quiet = rows.filter((r) => !predecessorIsOwed(r) && !r.linked);

  return (
    <div className="adm-stale" data-testid="adm-predecessor-links">
      {loud.length > 0 && (
        <>
          <div className="adm-line">
            <b>{owed.length}</b> successor issuer(s) whose earlier filings may sit under a predecessor&apos;s CIK, so
            their history reads from the succession date (Form 4, 8-K, 13D/G and the filing index miss everything
            before it)
          </div>
          <ul className="adm-repairs adm-divided">
            {loud.map((r) => (
              <PredecessorRow key={r.security_id} r={r} act={act} quiet={null} />
            ))}
          </ul>
        </>
      )}
      {quiet.length > 0 && (
        <details className="adm-quietlist" data-testid="adm-predecessor-quiet">
          <summary className="adm-line adm-quiet">
            <b>{quiet.length}</b> successor issuer(s) need no predecessor link now: an old report, history already on
            the company&apos;s own SEC number, or marked no link needed
          </summary>
          <ul className="adm-repairs adm-divided adm-quietrows">
            {quiet.map((r) => (
              <PredecessorRow key={r.security_id} r={r} act={act} quiet={quietWords(r)} />
            ))}
          </ul>
        </details>
      )}
      <div className="adm-sub">
        A link adds the predecessor&apos;s CIK to this security&apos;s lineage; no master column changes and nothing
        is fetched on the click. Undo takes its filings back out of every reader (they stay stored). No link needed
        writes only the steward&apos;s note; Revoke takes it back.
        {asof ? <> Checked on the {asof} pass.</> : null} Nothing changes until you click.
      </div>
      {failed && <div className="adm-err">{errText(failed.error)}</div>}
    </div>
  );
}

/** The QUIET list: every standing link whose name has no row above, each with its Undo (WB#1). Undo appends the
 *  inverse; the next pass lists the name again (WB#2). */
export function PredecessorLinksInForce({
  links,
  rows,
}: {
  links: AdminPredecessorLinkOut[];
  rows: AdminPredecessorRowOut[];
}) {
  const undo = useUndoPredecessorLink();
  const onRow = new Set(rows.filter((r) => r.linked).map((r) => r.security_id));
  const shown = links.filter((l) => !onRow.has(l.security_id));
  if (shown.length === 0) return null;
  return (
    <details className="adm-quietlist" data-testid="adm-predecessor-in-force">
      <summary className="adm-line adm-quiet">Predecessor links in force ({shown.length})</summary>
      <ul className="adm-problems adm-quietrows">
        {shown.map((l) => (
          <li key={l.id}>
            <b>{l.ticker ?? l.security_id}</b> — predecessor CIK {l.predecessor_cik} linked to CIK {l.successor_cik} ·{" "}
            {l.basis} · {l.created_at.slice(0, 10)}{" "}
            <button
              type="button"
              className="adm-minibtn"
              disabled={undo.isPending}
              onClick={() => undo.mutate({ linkId: l.id })}
            >
              Undo
            </button>
            <span className="adm-sub"> Appends the inverse; the next pass lists the name again.</span>
          </li>
        ))}
      </ul>
      <div className="adm-sub">A successor-CIK Adopt in force already counts its prior CIK; it needs no link.</div>
      {undo.isError && <div className="adm-err">{errText(undo.error)}</div>}
    </details>
  );
}
