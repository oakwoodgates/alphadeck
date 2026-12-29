import { useState } from "react";

import type {
  AdminCikChangeOut,
  AdminDeregistrationOut,
  AdminFeedLimitationOut,
  AdminPriceRepairsOut,
  AdminPriceSymbolChangeOut,
  AdminProbeCandidateOut,
  AdminRenamedRowOut,
  AdminSuccessorCandidateOut,
  AdminSuccessorRowOut,
  AdminUnpriceableRowOut,
} from "../api/hooks";
import {
  useAcknowledgeUnpriceable,
  useAdoptPriceSymbol,
  useAdoptSuccessorCik,
  useMarkLimitedHistory,
  useRevokeAcknowledgment,
  useSetPriceSymbol,
  useUndoCikChange,
  useUndoLimitedHistory,
  useUndoPriceSymbolChange,
} from "../api/hooks";
import { ExternalLink } from "../components/ExternalLink";
import { workbenchPath } from "../nav";
import { errText } from "../workbench/format";
import {
  EVIDENCE_ROWS_SHOWN,
  Evidence,
  EvidenceScope,
  counted,
  evidenceSummary,
  useEvidenceAll,
  useShowAll,
} from "./fold";
import { PredecessorLinksInForce, PredecessorRows } from "./PredecessorLinks";
import { priceRepairsOwed } from "./repairsOwed";
import {
  adoptable,
  candidateFacts,
  candidatesOf,
  edgarClause,
  eventTitles,
  isCrossClass,
  massiveClause,
  vendorShort,
} from "./priceFeedWords";

/** The security ids this panel renders a row for — the freshness card leaves THESE out of its own stale
 *  and closed blocks, so a name is shown once (in the place it can be acted on) and never dropped: a row
 *  the panel does not hold stays in the freshness card (#9). A KNOWN FEED LIMITATION is deliberately NOT
 *  here: the mark quiets nothing, so a marked name whose tape stopped stays a loud stale feed there. */
export function repairHandledIds(r: AdminPriceRepairsOut | null | undefined): Set<string> {
  if (!r) return new Set();
  return new Set([
    ...r.renamed.map((x) => x.security_id),
    ...r.unpriceable.map((x) => x.security_id),
    ...r.acknowledged.map((x) => x.security_id),
    ...r.closed.map((x) => x.security_id),
  ]);
}

const ratio = (c: AdminProbeCandidateOut) => (c.ratio == null ? "—" : `×${c.ratio.toFixed(3)}`);

/** The verb for a standing repair, naming the two SYSTEM authors plainly (the company-list refresh's pin to a
 *  renamed company's old ticker, and the nightly probe's automatic adopt of the new one) — both undoable. */
export function repairVerb(action: string, basis: string): string {
  if (basis === "system:rename-pin") return "pinned automatically (company renamed) to";
  if (basis === "system:auto-adopt") return "adopted automatically";
  return action === "adopt" ? "adopted" : "set to";
}

/** One candidate's splice verdict, in the operator's words. */
function CandidateVerdict({ c }: { c: AdminProbeCandidateOut }) {
  if (c.error) return <span className="adm-sub">fetch failed ({vendorShort(c.error)})</span>;
  const tail = c.last_bar ? `, bars to ${c.last_bar}` : "";
  return (
    <span className={c.verified ? undefined : "adm-sub"} data-testid={c.verified ? "adm-verified" : undefined}>
      {c.verified ? "splice-verified" : "not verified"} ({c.overlap} shared bars, {ratio(c)}
      {tail})
    </span>
  );
}

/** A standing operator change on a row: what was applied, and its Undo (WB#1 — the inverse is on the row). */
function AppliedLine({
  change,
  verb,
  onUndo,
  busy,
}: {
  change: AdminPriceSymbolChangeOut;
  verb: string;
  onUndo: () => void;
  busy: boolean;
}) {
  const switchesTape = change.basis !== "system:rename-pin";
  return (
    <div className="adm-repair-act" data-testid="adm-applied-line">
      <span>
        {verb} <b>{change.new_symbol ?? "the canonical ticker"}</b>
        {change.name_changed && change.new_name ? <> (name → {change.new_name})</> : null}
        {switchesTape ? " — the next nightly pass re-pulls the tape under it" : null}
      </span>
      <button
        type="button"
        className="adm-minibtn"
        disabled={busy || !change.undoable}
        onClick={onUndo}
      >
        Undo {change.action === "adopt" ? "adopt" : "set"}
      </button>
      {!change.undoable && (
        <span className="adm-sub">
          the master changed since (now {change.current_symbol ?? "unset"}) — undo unavailable
        </span>
      )}
    </div>
  );
}

const thesesText = (row: { theses?: { name: string }[] }) =>
  (row.theses ?? []).map((t) => t.name).join(", ");

/** Marks the one action the server (or the evidence) recommends on a row. */
function RecommendedMark() {
  return (
    <span className="adm-badge b-labeled" data-testid="adm-recommended">
      recommended
    </span>
  );
}

/** A deregistered never-priced name's evidence (W4-2): the Form 15 and the 8-K events before it, each with SEC's own
 *  item titles and a link to its filing. A fact for the steward's removal in the basket editor; nothing is decided here. */
function DeregistrationEvidence({ d }: { d: AdminDeregistrationOut }) {
  const cap = useShowAll(d.events, EVIDENCE_ROWS_SHOWN, "adm-dereg-events-all");
  return (
    <div className="adm-sub" data-testid="adm-deregistered">
      <b>Deregistered</b> —{" "}
      <ExternalLink className="adm-link" href={d.filing_url}>
        {d.form}
      </ExternalLink>{" "}
      filed {d.filed}
      {d.events.length > 0 && (
        <ul className="adm-repairs">
          {cap.shown.map((e) => (
            <li key={e.accession} data-testid="adm-dereg-event">
              <ExternalLink className="adm-link" href={e.filing_url}>
                {e.form}
              </ExternalLink>{" "}
              filed {e.filed}
              {eventTitles(e) ? ` — ${eventTitles(e)}` : null}
            </li>
          ))}
        </ul>
      )}
      {cap.toggle}
    </div>
  );
}

// What each owed row's evidence fold holds (docs/ADMIN.md, "Layout"). In view: the row's header line, its choices
// (each candidate with its verdict or facts and its Adopt, Set price symbol, Acknowledge, the removal link) and a
// standing change with its Undo. Folded: what the sources say behind those choices: the successor CIKs SEC's ticker
// map names, Massive.com's reference for the symbol, a deregistration's filings. A row with none of these has no fold.

const successorEvidence = (r: AdminSuccessorRowOut) =>
  r.candidates.length > 0
    ? evidenceSummary([`${counted(r.candidates.length, "candidate CIK")} on SEC's ticker map`])
    : null;

const renamedEvidence = (r: AdminRenamedRowOut) =>
  massiveClause(r.massive_ref) ? evidenceSummary(["Massive.com's reference"]) : null;

/** A deregistration is evidence only while no change stands on the row (the row then shows the applied line alone). */
function unpricedEvidence(u: AdminUnpriceableRowOut): string | null {
  const d = !u.change ? u.deregistered : null;
  const parts = [
    d && `deregistered: ${d.form} filed ${d.filed}`,
    d && d.events.length > 0 && counted(d.events.length, "earlier filing"),
    massiveClause(u.massive_ref) && "Massive.com's reference",
  ];
  return parts.some(Boolean) ? evidenceSummary(parts) : null;
}

/** W6-4 — what Massive.com says of the row's symbol, one quiet line (evidence; nothing is decided by it). Also drawn
 *  on a plain stopped tape in the Overview's stopped feeds (Admin.tsx). */
export function MassiveLine({ m }: { m: AdminUnpriceableRowOut["massive_ref"] | undefined }) {
  const words = massiveClause(m);
  return words ? <div className="adm-sub" data-testid="adm-massive-ref">{words}</div> : null;
}

/** One known feed limitation (0056): what the operator marked and why, the vendor pull that evidenced it,
 *  and its inverse — Undo while it stands; an undone mark stays listed, grayed, with "Mark again" (WB#1/#2).
 *  A marked name whose tape STOPPED says so loudly: the mark never excuses a real gap. */
function LimitationRow({
  l,
  busy,
  onUndo,
  onMarkAgain,
}: {
  l: AdminFeedLimitationOut;
  busy: boolean;
  onUndo: () => void;
  onMarkAgain: () => void;
}) {
  const bars = l.vendor_bars;
  return (
    <li className={l.active ? undefined : "adm-grayed"} data-testid="adm-limitation-row">
      <b>{l.ticker ?? l.security_id}</b> — the vendor serves no history: its tape builds one bar per night
      and cannot be restated or backfilled · “{l.reason}” · marked {l.created_at.slice(0, 10)}
      {bars != null && (
        <span className="adm-sub">
          {" "}
          (vendor: {bars} bar{bars === 1 ? "" : "s"} at {l.vendor_range ?? "the nightly range"})
        </span>
      )}
      {l.tape_stopped && (
        <span className="adm-loud" data-testid="adm-limitation-stopped">
          {" "}
          · its tape has STOPPED (last bar {l.tape_edge ?? "never"}) — a real gap the mark does not
          excuse; listed with the stale feeds
        </span>
      )}{" "}
      {l.active ? (
        <button type="button" className="adm-minibtn" disabled={busy} onClick={onUndo}>
          Undo
        </button>
      ) : (
        <>
          · undone {l.revoked_at?.slice(0, 10) ?? ""}{" "}
          <button type="button" className="adm-minibtn" disabled={busy} onClick={onMarkAgain}>
            Mark again
          </button>
        </>
      )}
    </li>
  );
}

/** A standing successor-CIK re-point on its row: what was adopted, and its Undo (WB#1). */
function AppliedCikLine({
  change,
  onUndo,
  busy,
}: {
  change: AdminCikChangeOut;
  onUndo: () => void;
  busy: boolean;
}) {
  return (
    <div className="adm-repair-act" data-testid="adm-applied-cik-line">
      <span>
        adopted CIK <b>{change.new_cik}</b>
        {change.new_name && change.new_name !== change.prior_name ? <> (name → {change.new_name})</> : null}{" "}
        — the next nightly pass reads its filings
      </span>
      <button type="button" className="adm-minibtn" disabled={busy || !change.undoable} onClick={onUndo}>
        Undo adopt
      </button>
      {!change.undoable && (
        <span className="adm-sub">
          the master changed since (now CIK {change.current_cik ?? "unset"}) — undo unavailable
        </span>
      )}
    </div>
  );
}

/** What the successor CIK's own filings say it is — the identity an Adopt applies, in the operator's words. */
function SuccessorIdentity({ c }: { c: AdminSuccessorCandidateOut }) {
  if (!c.identity_read) {
    return <span className="adm-sub">its submissions could not be read on that pass ({c.error ?? "unknown"})</span>;
  }
  const forms = c.files_domestic_forms
    ? "files 10-K / 10-Q (insider Form 4s apply)"
    : c.recent_foreign_form
      ? `files ${c.recent_foreign_form}`
      : "no annual / quarterly report yet";
  return (
    <span className="adm-sub">
      {c.incorporation ? `incorporated ${c.incorporation} · ` : ""}
      {forms}
    </span>
  );
}

/** The "Price feed repairs" panel (T2 + Q8 + T3): every price-feed decision the operator owes or has made,
 *  in one place. LOUD only where action is owed — a RENAMED name (its splice-verified successor to Adopt) and
 *  an UNPRICEABLE one (Set a symbol / Acknowledge / Remove); the CLOSED names, the ACKNOWLEDGED ones and the
 *  standing repairs are QUIET counts that open to their lists (still visible, never dropped — #9/WB#2).
 *  T7 adds a LOUD block for a member whose company now files under a NEW CIK (the filing legs read the dead
 *  one) with its recommended successor to Adopt, and a quiet list of the re-points in force.
 *  Every action is the operator's click, and every one has its inverse beside it (WB#1): Adopt/Set ⇄ Undo,
 *  Acknowledge ⇄ Revoke, a known feed limitation ⇄ Undo / Mark again (0056 — a QUIET list). Nothing here is applied by the system (#3). Renders nothing when there is nothing
 *  to show (honest loudness). */
export function PriceFeedRepairs({ repairs }: { repairs: AdminPriceRepairsOut }) {
  const adopt = useAdoptPriceSymbol();
  const setSym = useSetPriceSymbol();
  const undo = useUndoPriceSymbolChange();
  const ack = useAcknowledgeUnpriceable();
  const revoke = useRevokeAcknowledgment();
  const adoptCik = useAdoptSuccessorCik();
  const undoCik = useUndoCikChange();
  const markLimited = useMarkLimitedHistory();
  const undoLimited = useUndoLimitedHistory();
  const [symbols, setSymbols] = useState<Record<string, string>>({});
  const [reasons, setReasons] = useState<Record<string, string>>({});
  // "I checked the price basis", per never-priced candidate (security id : symbol): a cross-class Adopt waits on it
  const [priceBasis, setPriceBasis] = useState<Record<string, boolean>>({});

  const { renamed, unpriceable, acknowledged, closed } = repairs;
  const successor = repairs.successor ?? [];
  // a standing repair whose name still has its own row shows on that row; the rest (healed names that
  // left the inventory) keep their Undo in the quiet "applied" list — the inverse never vanishes (WB#1)
  const onRow = new Set([...renamed, ...unpriceable].map((r) => r.security_id));
  const applied = repairs.applied.filter((c) => !onRow.has(c.security_id));
  const onSuccessorRow = new Set(successor.map((r) => r.security_id));
  const cikApplied = (repairs.cik_applied ?? []).filter((c) => !onSuccessorRow.has(c.security_id));
  // S31 — the successor issuers' predecessor links (their own components, PredecessorLinks.tsx)
  const predecessor = repairs.predecessor ?? [];
  const predecessorLinked = repairs.predecessor_linked ?? [];
  const limitations = repairs.limitations ?? [];
  const autoAdoptFailed = repairs.auto_adopt_failed ?? [];
  const activeLimits = limitations.filter((l) => l.active).length;
  const busy =
    adopt.isPending ||
    setSym.isPending ||
    undo.isPending ||
    ack.isPending ||
    revoke.isPending ||
    adoptCik.isPending ||
    undoCik.isPending ||
    markLimited.isPending ||
    undoLimited.isPending;
  const anything =
    renamed.length ||
    unpriceable.length ||
    acknowledged.length ||
    closed.length ||
    applied.length ||
    successor.length ||
    cikApplied.length ||
    predecessor.length ||
    predecessorLinked.length ||
    limitations.length ||
    repairs.successor_error ||
    repairs.successor_unreadable ||
    repairs.predecessor_unreadable ||
    repairs.probe_error ||
    autoAdoptFailed.length ||
    repairs.auto_adopt_error ||
    repairs.auto_adopt_unreadable;
  // the header's expand/collapse-all over the owed rows' evidence; absent when no owed row has a fold
  const evidence = useEvidenceAll(
    successor.some((r) => successorEvidence(r) != null) ||
      predecessor.length > 0 ||
      renamed.some((r) => renamedEvidence(r) != null) ||
      unpriceable.some((u) => unpricedEvidence(u) != null),
  );
  if (!anything) return null;

  const failed = [adopt, setSym, undo, ack, revoke, adoptCik, undoCik, markLimited, undoLimited].find(
    (m) => m.isError,
  );
  // owed here: DISTINCT names across the loud lists, a predecessor row only while it is owed (the tab counts the same)
  const nOwed = priceRepairsOwed(repairs);

  return (
    <EvidenceScope value={evidence.cmd}>
      <section className="adm-card" id="adm-price-repairs" data-testid="adm-price-repairs">
        <div className="adm-h">
          Price feed repairs
          {nOwed > 0 ? (
            <span className="adm-loud" data-testid="adm-repairs-owed-count">
              {nOwed} owed
            </span>
          ) : null}
          {evidence.toggle}
        </div>

        {successor.length > 0 && (
          <div className="adm-stale" data-testid="adm-successor-cik">
            <div className="adm-line">
              <b>{successor.length}</b> name(s) now file under a NEW CIK — the filing legs (Form 4, 8-K,
              13D/G) still read the old one
            </div>
            <ul className="adm-repairs adm-divided">
              {successor.map((r: AdminSuccessorRowOut) => {
                const dereg = r.deregistrations?.[0];
                const rec = r.candidates.find((c) => c.cik === r.recommended) ?? null;
                return (
                  <li key={r.security_id} data-testid="adm-successor-row">
                    <div>
                      <b>{r.ticker ?? r.security_id}</b> — stored CIK {r.stored_cik}
                      {r.old_entity_name ? <> ({r.old_entity_name})</> : null} lists no symbol
                      {dereg ? <> · {dereg.form} filed {dereg.filed}</> : null} · {thesesText(r)}
                    </div>
                    {successorEvidence(r) && (
                      <Evidence summary={successorEvidence(r)!}>
                        {r.candidates.map((c) => {
                          const ev = c.succession_filings?.[0];
                          return (
                            <div key={c.cik} className="adm-sub" data-testid="adm-successor-candidate">
                              SEC now assigns {c.matched_on.join(", ")} to CIK <b>{c.cik}</b>
                              {c.entity_name ? <> ({c.entity_name})</> : null}
                              {ev ? <> · {ev.form} filed {ev.filed}</> : null} · <SuccessorIdentity c={c} />
                            </div>
                          );
                        })}
                      </Evidence>
                    )}
                    {r.change ? (
                      <AppliedCikLine
                        change={r.change}
                        busy={busy}
                        onUndo={() => undoCik.mutate({ changeId: r.change!.id })}
                      />
                    ) : (
                      <div className="adm-repair-act">
                        {rec ? (
                          <button
                            type="button"
                            className="adm-minibtn primary"
                            disabled={busy || !rec.identity_read}
                            onClick={() => adoptCik.mutate({ securityId: r.security_id, cik: rec.cik })}
                          >
                            Adopt CIK {rec.cik}
                          </button>
                        ) : (
                          <span className="adm-sub">
                            SEC&apos;s map names more than one CIK — no single recommendation; repair it by hand
                          </span>
                        )}
                      </div>
                    )}
                  </li>
                );
              })}
            </ul>
            <div className="adm-sub">
              The CIK we store lists no symbol on EDGAR, and SEC&apos;s ticker map assigns ours to the
              successor (checked on the {repairs.successor_asof} pass). Adopt re-points the CIK in place —
              the tape, the facts and the basket stay — and refreshes the identity from the successor&apos;s
              filings; Undo restores the prior values exactly. Nothing changes until you click.
            </div>
          </div>
        )}

        <PredecessorRows rows={predecessor} asof={repairs.successor_asof} />

        {repairs.successor_error && (
          <div className="adm-line adm-loud" data-testid="adm-successor-error">
            The successor-CIK check could not run on the last pass ({repairs.successor_error}).
          </div>
        )}

        {(repairs.successor_unreadable ?? 0) > 0 && (
          <div className="adm-line adm-loud" data-testid="adm-successor-unreadable">
            {repairs.successor_unreadable} of the successor-CIK rows on the {repairs.successor_asof} pass could not be
            read, so a name that now files under a new CIK may be missing from this list.
          </div>
        )}
        {(repairs.predecessor_unreadable ?? 0) > 0 && (
          <div className="adm-line adm-loud" data-testid="adm-predecessor-unreadable">
            {repairs.predecessor_unreadable} of the predecessor-link rows on the {repairs.successor_asof} pass could
            not be read, so a successor issuer owed a link may be missing from this list.
          </div>
        )}

        {renamed.length > 0 && (
          <div className="adm-stale" data-testid="adm-renamed-repairs">
            <div className="adm-line">
              <b>{renamed.length}</b> renamed name(s) — EDGAR lists the company under a symbol the price
              feed does not follow
            </div>
            <ul className="adm-repairs adm-divided">
              {renamed.map((r: AdminRenamedRowOut) => {
                const former = r.former_names?.[0]?.name;
                const filing = r.name_change_filings?.[0];
                // not probed (the probe failed that night): the EDGAR symbols are still adoptable, unverified
                const cands: AdminProbeCandidateOut[] = r.candidates.length
                  ? r.candidates
                  : r.edgar_tickers.map((s) => ({ symbol: s, verified: false, overlap: 0, bars: 0 }));
                const candSymbols = new Set([
                  ...cands.map((c) => c.symbol.toUpperCase()),
                  ...r.edgar_tickers.map((s) => s.toUpperCase()),
                ]);
                const adoptedHere = Boolean(
                  r.change &&
                    r.change.basis !== "system:rename-pin" &&
                    r.change.new_symbol &&
                    candSymbols.has(r.change.new_symbol.toUpperCase()),
                );
                return (
                  <li key={r.security_id} data-testid="adm-renamed-row">
                    <div>
                      <b>{r.ticker ?? r.security_id}</b> — last bar {r.edge ?? "never"} · {thesesText(r)} ·
                      EDGAR now lists {r.edgar_tickers.join(", ")}
                      {r.edgar_name && <> ({r.edgar_name}{former ? <>; formerly {former}</> : null})</>}
                      {filing && <> · 8-K item 5.03 filed {filing.filed}</>}
                    </div>
                    {r.change && (
                      <AppliedLine
                        change={r.change}
                        verb={repairVerb(r.change.action, r.change.basis)}
                        busy={busy}
                        onUndo={() => undo.mutate({ changeId: r.change!.id })}
                      />
                    )}
                    {!adoptedHere && (
                      <div className="adm-repair-act">
                        {!r.probed && <span className="adm-sub">not probed on this pass ·</span>}
                        {cands.map((c) => (
                          <span key={c.symbol} className="adm-cand">
                            <b>{c.symbol}</b> {r.probed && <CandidateVerdict c={c} />}
                            <button
                              type="button"
                              className={`adm-minibtn${c.verified ? " primary" : ""}`}
                              disabled={busy}
                              onClick={() => adopt.mutate({ securityId: r.security_id, symbol: c.symbol })}
                            >
                              Adopt {c.symbol}
                            </button>
                          </span>
                        ))}
                      </div>
                    )}
                    {renamedEvidence(r) && (
                      <Evidence summary={renamedEvidence(r)!}>
                        <MassiveLine m={r.massive_ref} />
                      </Evidence>
                    )}
                  </li>
                );
              })}
            </ul>
            <div className="adm-sub">
              Each symbol EDGAR lists was spliced against our stored tape on the {repairs.asof} pass —
              at least 5 shared dates with the median close within 1% is verified (the same company&apos;s
              tape under its new symbol). Nothing changes until you Adopt; the next nightly pass then
              re-pulls the tape, and Undo restores the prior symbol exactly.
            </div>
          </div>
        )}

        {unpriceable.length > 0 && (
          <div className="adm-stale" data-testid="adm-unpriceable">
            <div className="adm-line">
              <b>{unpriceable.length}</b> name(s) have never been priced — no stored bar, neither closed
              nor renamed
            </div>
            <ul className="adm-repairs adm-divided">
              {unpriceable.map((u: AdminUnpriceableRowOut) => {
                const cands = candidatesOf(u);
                const dereg = u.deregistered;
                // a deregistered name's recommended action is its removal: that link leads the actions
                const remove = (
                  <>
                    <a className="adm-link" href={workbenchPath(null)}>
                      Remove from basket →
                    </a>
                    {dereg && <RecommendedMark />}
                    <span className="adm-sub">(Build tab: open {thesesText(u)} → Chain &amp; Basket → the name → Retire)</span>
                  </>
                );
                return (
                  <li key={u.security_id} data-testid="adm-unpriceable-row">
                    <div data-testid="adm-unpriceable-head">
                      <b>{u.ticker ?? u.security_id}</b> —{" "}
                      {[
                        "no stored bar",
                        vendorShort(u.vendor_error) ? `vendor ${vendorShort(u.vendor_error)}` : "no vendor bars",
                        edgarClause(u),
                        thesesText(u),
                      ]
                        .filter(Boolean)
                        .join(" · ")}
                    </div>
                    {(u.evidence_unreadable ?? 0) > 0 && (
                      <div className="adm-sub" data-testid="adm-dereg-unreadable">
                        {dereg
                          ? `${u.evidence_unreadable} of the filings before the ${dereg.form} could not be read`
                          : "a deregistration filing is recorded for this name and could not be read"}
                      </div>
                    )}
                    {u.change ? (
                      <AppliedLine
                        change={u.change}
                        verb={repairVerb(u.change.action, u.change.basis)}
                        busy={busy}
                        onUndo={() => undo.mutate({ changeId: u.change!.id })}
                      />
                    ) : (
                      <>
                        {cands.map((c) => {
                          const cross = isCrossClass(c, u.member_class);
                          const key = `${u.security_id}:${c.symbol}`;
                          const recommended = u.recommended === c.symbol;
                          return (
                            <div key={c.symbol} className="adm-repair-act" data-testid="adm-unpriced-candidate">
                              <span className={adoptable(c) ? undefined : "adm-sub"}>
                                <b>{c.symbol}</b> · {candidateFacts(c, u.member_class)}
                              </span>
                              {recommended && <RecommendedMark />}
                              {cross && (
                                <label className="adm-sub">
                                  <input
                                    type="checkbox"
                                    checked={Boolean(priceBasis[key])}
                                    onChange={(e) => setPriceBasis({ ...priceBasis, [key]: e.target.checked })}
                                    disabled={busy}
                                  />{" "}
                                  I checked the price basis
                                </label>
                              )}
                              <button
                                type="button"
                                className={`adm-minibtn${recommended ? " primary" : ""}`}
                                disabled={busy || !adoptable(c) || (cross && !priceBasis[key])}
                                onClick={() =>
                                  adopt.mutate(
                                    cross
                                      ? { securityId: u.security_id, symbol: c.symbol, confirmClass: true }
                                      : { securityId: u.security_id, symbol: c.symbol },
                                  )
                                }
                              >
                                Adopt {c.symbol}
                              </button>
                            </div>
                          );
                        })}
                        <div className="adm-repair-act" data-testid="adm-unpriceable-actions">
                          {dereg && remove}
                          <input
                            className="adm-input adm-input-sm"
                            type="text"
                            aria-label={`vendor symbol for ${u.ticker ?? u.security_id}`}
                            placeholder="vendor symbol (e.g. a TSX listing)"
                            value={symbols[u.security_id] ?? ""}
                            onChange={(e) => setSymbols({ ...symbols, [u.security_id]: e.target.value })}
                            disabled={busy}
                          />
                          <button
                            type="button"
                            className="adm-minibtn"
                            disabled={busy || !(symbols[u.security_id] ?? "").trim()}
                            onClick={() =>
                              setSym.mutate({
                                securityId: u.security_id,
                                symbol: (symbols[u.security_id] ?? "").trim(),
                              })
                            }
                          >
                            Set price symbol
                          </button>
                          <input
                            className="adm-input adm-input-sm"
                            type="text"
                            aria-label={`reason to keep ${u.ticker ?? u.security_id} unpriced`}
                            placeholder="why keep it unpriced (optional)"
                            value={reasons[u.security_id] ?? ""}
                            onChange={(e) => setReasons({ ...reasons, [u.security_id]: e.target.value })}
                            disabled={busy}
                          />
                          <button
                            type="button"
                            className="adm-minibtn"
                            disabled={busy}
                            onClick={() =>
                              ack.mutate({ securityId: u.security_id, reason: reasons[u.security_id] })
                            }
                          >
                            Acknowledge — keep unpriced
                          </button>
                          {!dereg && remove}
                        </div>
                      </>
                    )}
                    {unpricedEvidence(u) && (
                      <Evidence summary={unpricedEvidence(u)!}>
                        {dereg && !u.change && <DeregistrationEvidence d={dereg} />}
                        <MassiveLine m={u.massive_ref} />
                      </Evidence>
                    )}
                  </li>
                );
              })}
            </ul>
            <div className="adm-sub">
              A set symbol is validated with one vendor fetch before it is written; an acknowledged name
              goes quiet (no page) and stays listed below, revocable.
            </div>
          </div>
        )}

        {repairs.probe_error && (
          <div className="adm-line adm-loud" data-testid="adm-probe-error">
            The rename probe could not run on the last pass ({repairs.probe_error}) — renamed names carry
            no splice verdict tonight.
          </div>
        )}

        {autoAdoptFailed.length > 0 && (
          <div className="adm-stale" data-testid="adm-auto-adopt-failed">
            <div className="adm-line adm-loud">
              The automatic adoption of a renamed company&apos;s new symbol failed on the last pass
            </div>
            <ul className="adm-repairs">
              {autoAdoptFailed.map((f) => (
                <li key={f.security_id} data-testid="adm-auto-adopt-failed-row">
                  <b>{f.ticker ?? f.security_id}</b> — tried {f.symbol ?? "an unrecorded symbol"}
                  {f.from_symbol ? <>, was priced under {f.from_symbol}</> : null} · {f.reason}
                </li>
              ))}
            </ul>
          </div>
        )}
        {repairs.auto_adopt_error && (
          <div className="adm-line adm-loud" data-testid="adm-auto-adopt-error">
            The automatic adoption of renamed companies&apos; new symbols stopped before it finished on the last
            pass ({repairs.auto_adopt_error}).
          </div>
        )}
        {(repairs.auto_adopt_unreadable ?? 0) > 0 && (
          <div className="adm-line adm-loud" data-testid="adm-auto-adopt-unreadable">
            {repairs.auto_adopt_unreadable} of the last pass&apos;s automatic adoption rows could not be read, so a
            failed one may be missing here.
          </div>
        )}

        {acknowledged.length > 0 && (
          <details className="adm-quietlist" data-testid="adm-acknowledged">
            <summary className="adm-line adm-quiet">
              {acknowledged.length} acknowledged — kept unpriced by the operator (quiet; never paged)
            </summary>
            <ul className="adm-problems adm-quietrows">
              {acknowledged.map((a) => (
                <li key={a.id}>
                  <b>{a.ticker ?? a.security_id}</b> — “{a.reason}” · {a.created_at.slice(0, 10)}
                  {a.still_unpriceable === false && <> · it has bars now (the acknowledgment is moot)</>}{" "}
                  <button
                    type="button"
                    className="adm-minibtn"
                    disabled={busy}
                    onClick={() => revoke.mutate({ ackId: a.id })}
                  >
                    Revoke
                  </button>
                </li>
              ))}
            </ul>
          </details>
        )}

        {limitations.length > 0 && (
          <details className="adm-quietlist" data-testid="adm-limitations">
            <summary className="adm-line adm-quiet">
              {activeLimits} known feed limitation(s) — the vendor serves no history (marked by the
              operator; quiet, never paged)
              {limitations.length > activeLimits && <> · {limitations.length - activeLimits} undone</>}
            </summary>
            <ul className="adm-problems adm-quietrows">
              {limitations.map((l) => (
                <LimitationRow
                  key={l.id}
                  l={l}
                  busy={busy}
                  onUndo={() => undoLimited.mutate({ markId: l.id })}
                  onMarkAgain={() => markLimited.mutate({ securityId: l.security_id, reason: l.reason })}
                />
              ))}
            </ul>
            <div className="adm-sub">
              A marked name&apos;s bar repair reads its missing vendor bars as this known limitation, not
              news. The mark quiets nothing else: a marked tape that stops is still a loud stale feed, and
              its vendor 404 an error.
            </div>
          </details>
        )}

        {closed.length > 0 && (
          <details className="adm-quietlist" data-testid="adm-repairs-closed">
            <summary className="adm-line adm-quiet">
              {closed.length} closed — stopped trading (a delisting form near the last bar); no repair,
              and their vendor 404 is expected
            </summary>
            <ul className="adm-problems adm-quietrows">
              {closed.map((t) => (
                <li key={t.security_id}>
                  <b>{t.ticker ?? t.security_id}</b> — stopped trading {t.closed_at ?? "unknown"} · last bar{" "}
                  {t.edge ?? "never"} · {t.thesis}
                </li>
              ))}
            </ul>
          </details>
        )}

        {applied.length > 0 && (
          <details className="adm-quietlist" data-testid="adm-applied">
            <summary className="adm-line adm-quiet">
              {applied.length} price-symbol repair(s) in force (operator-applied, or automatic after a company
              rename)
            </summary>
            <ul className="adm-problems adm-quietrows">
              {applied.map((c) => (
                <li key={c.id}>
                  <b>{c.ticker ?? c.security_id}</b> — {repairVerb(c.action, c.basis)}{" "}
                  {c.new_symbol ?? "the canonical ticker"} · {c.created_at.slice(0, 10)} ({c.basis}){" "}
                  <button
                    type="button"
                    className="adm-minibtn"
                    disabled={busy || !c.undoable}
                    onClick={() => undo.mutate({ changeId: c.id })}
                  >
                    Undo
                  </button>
                  {!c.undoable && <span className="adm-sub"> the master changed since — undo unavailable</span>}
                </li>
              ))}
            </ul>
          </details>
        )}

        {cikApplied.length > 0 && (
          <details className="adm-quietlist" data-testid="adm-cik-applied">
            <summary className="adm-line adm-quiet">
              {cikApplied.length} successor-CIK re-point(s) in force (operator-applied)
            </summary>
            <ul className="adm-problems adm-quietrows">
              {cikApplied.map((c) => (
                <li key={c.id}>
                  <b>{c.ticker ?? c.security_id}</b> — CIK {c.prior_cik} → {c.new_cik} ·{" "}
                  {c.created_at.slice(0, 10)} ({c.basis}){" "}
                  <button
                    type="button"
                    className="adm-minibtn"
                    disabled={busy || !c.undoable}
                    onClick={() => undoCik.mutate({ changeId: c.id })}
                  >
                    Undo
                  </button>
                  {!c.undoable && <span className="adm-sub"> the master changed since — undo unavailable</span>}
                </li>
              ))}
            </ul>
          </details>
        )}

        <PredecessorLinksInForce links={predecessorLinked} rows={predecessor} />

        {failed && <div className="adm-err">{errText(failed.error)}</div>}
      </section>
      </EvidenceScope>
    );
  }
