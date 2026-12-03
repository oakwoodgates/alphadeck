import { useState } from "react";

import type { AdminPredecessorCandidateOut, AdminPredecessorLinkOut, AdminPredecessorRowOut } from "../api/hooks";
import { useLinkPredecessor, useUndoPredecessorLink } from "../api/hooks";
import { errText } from "../workbench/format";
import { Evidence, evidenceSummary } from "./fold";

// S31 — the predecessor links in the Successor CIK section of "Price feed repairs" (docs/ADMIN.md). A member
// that is a SUCCESSOR ISSUER (its own 8-K12B / 8-K12G3) has its company's earlier filings under a predecessor's
// CIK, so every filing reader sees a company born on the succession date. The pass RECOMMENDS the predecessor
// only when exactly one sibling master row qualifies (same ticker on another CIK that SEC's ticker map lists no
// symbol for); otherwise the steward types the CIK the company's own 8-K12B names. Nothing links until the
// steward clicks (invariant #10), and every link has its Undo beside it (WB#1). A linked row stays listed with
// its Undo; an undone link brings the row back as owed (WB#2).

/** A CIK the steward may type: digits only (the zero padding optional), never all zeros. */
export const validCik = (s: string): boolean => /^\d{1,10}$/.test(s.trim()) && /[1-9]/.test(s);

/** Owed here: the rows with no standing link (a linked row shows its Undo, and owes nothing). */
export const predecessorOwed = (rows: AdminPredecessorRowOut[] | null | undefined): number =>
  (rows ?? []).filter((r) => !r.linked).length;

/** The evidence fold's summary: the succession report, then the predecessor's row (or that none was found). */
export function predecessorEvidence(r: AdminPredecessorRowOut): string {
  const qualifying = r.candidates.filter((c) => c.qualifies).length;
  return evidenceSummary([
    r.succession_filings.length > 0 && "the succession report",
    r.recommended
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

/** The LOUD block: the successor issuers the pass found with no linked predecessor. Renders nothing when there
 *  are none (honest loudness, WB#3). */
export function PredecessorRows({ rows, asof }: { rows: AdminPredecessorRowOut[]; asof?: string | null }) {
  const link = useLinkPredecessor();
  const undo = useUndoPredecessorLink();
  const [typed, setTyped] = useState<Record<string, string>>({});
  if (rows.length === 0) return null;
  const busy = link.isPending || undo.isPending;
  const failed = [link, undo].find((m) => m.isError);

  return (
    <div className="adm-stale" data-testid="adm-predecessor-links">
      <div className="adm-line">
        <b>{rows.length}</b> successor issuer(s) whose earlier filings sit under a predecessor&apos;s CIK, so their
        history reads from the succession date (Form 4, 8-K, 13D/G and the filing index miss everything before it)
      </div>
      <ul className="adm-repairs adm-divided">
        {rows.map((r) => {
          const succ = r.succession_filings[0];
          const value = typed[r.security_id] ?? "";
          const label = r.ticker ?? r.security_id;
          const held = thesesText(r);
          return (
            <li key={r.security_id} data-testid="adm-predecessor-row">
              <div>
                <b>{label}</b> — CIK {r.member_cik}
                {succ ? (
                  <>
                    {" "}
                    filed <span className="adm-mono">{succ.form}</span> {succ.filed}
                  </>
                ) : null}{" "}
                (successor issuer){held ? <> · held by {held}</> : null}
              </div>
              <Evidence summary={predecessorEvidence(r)}>
                {r.succession_filings.map((f) => (
                  <div key={f.accession} className="adm-sub" data-testid="adm-predecessor-succession">
                    Succession: <span className="adm-mono">{f.form}</span> filed {f.filed} · accession{" "}
                    <span className="adm-mono">{f.accession}</span> (this company&apos;s own filing)
                  </div>
                ))}
                {r.candidates.map((c) => (
                  <CandidateEvidence key={c.cik} c={c} />
                ))}
                {r.candidates.length === 0 && (
                  <div className="adm-sub">
                    No other row on our master holds {label} on another CIK, so nothing is recommended (a name match
                    never decides a link).
                  </div>
                )}
              </Evidence>
              {r.linked ? (
                <LinkedLine
                  link={r.linked}
                  busy={busy}
                  onUndo={() => undo.mutate({ linkId: r.linked!.id })}
                />
              ) : r.recommended ? (
                <div className="adm-repair-act">
                  <button
                    type="button"
                    className="adm-minibtn primary"
                    disabled={busy}
                    onClick={() => link.mutate({ securityId: r.security_id, cik: r.recommended! })}
                  >
                    Confirm link: predecessor CIK {r.recommended}
                  </button>
                  <span className="adm-sub">
                    The next nightly pass reads its filings too; each counts from its own SEC acceptance.
                  </span>
                </div>
              ) : (
                <div className="adm-repair-act">
                  <span className="adm-badge" data-testid="adm-predecessor-unknown">
                    Predecessor unknown
                  </span>
                  <input
                    className="adm-input adm-input-sm"
                    type="text"
                    inputMode="numeric"
                    aria-label={`predecessor CIK for ${label}`}
                    placeholder="Predecessor CIK (digits)"
                    value={value}
                    onChange={(e) => setTyped({ ...typed, [r.security_id]: e.target.value })}
                    disabled={busy}
                  />
                  <button
                    type="button"
                    className="adm-minibtn"
                    disabled={busy || !validCik(value)}
                    onClick={() => link.mutate({ securityId: r.security_id, cik: value.trim() })}
                  >
                    Link typed CIK
                  </button>
                  <span className="adm-sub">
                    The company&apos;s own {succ?.form ?? "succession report"} names its predecessor; read it before
                    typing the CIK.
                  </span>
                </div>
              )}
            </li>
          );
        })}
      </ul>
      <div className="adm-sub">
        A link adds the predecessor&apos;s CIK to this security&apos;s lineage; no master column changes and nothing
        is fetched on the click. Undo takes its filings back out of every reader (they stay stored).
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
