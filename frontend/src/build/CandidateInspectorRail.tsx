import { useEffect, useRef, useState } from "react";

import {
  useExtractCandidatePurity,
  useRatifyBuildPurity,
  type CandidateOut,
  type CandidateState,
  type CandidateTransitionRequest,
} from "../api/buildHooks";
import type { ContextRole, ExtractedFact, Segment } from "../api/hooks";
import { LIMITS } from "../api/limits";
import { refusalText } from "../api/refusals";
import { ExternalLink, isSecLink } from "../components/ExternalLink";
import { LocatedPassages } from "../components/LocatedPassages";
import { todayISO } from "../util/format";
import {
  businessTypeLabel,
  CONTEXT_ROLE_DESCRIPTION,
  CONTEXT_ROLE_LABEL,
  CONTEXT_ROLES,
  errText,
  capGap,
  originWithFiler,
  shortMoney,
} from "../workbench/format";
import { overhangText } from "../workbench/format";
import { SharedValues } from "../workbench/SharedValues";
import { CapText } from "../workbench/CapText";
import { BENCH, CONTEXT, ETFS, isSilentLink } from "../workbench/useChainDraft";
import "./build.css";

export interface CandidateUndoMeta {
  prevState: CandidateState;
  prevSegments: string[];
  prevSignedOff: boolean;
  prevConviction: number | null;
  prevContextRole: ContextRole | null;
  prevFitSummary: string;
}

export interface CandidateInspectorRailProps {
  thesisId: string;
  asof: string;
  candidate: CandidateOut | null;
  realLinks: Segment[];
  onTransition: (
    candidateId: string,
    body: CandidateTransitionRequest,
    undoMeta?: CandidateUndoMeta,
  ) => void;
  transitionPending?: boolean;
  onSelectThesis?: (thesisId: string, tab?: "build" | "monitor") => void;
}

const LIFECYCLE_LABELS: Record<string, string> = {
  bankruptcy_8k: "Chapter 11 / Bankruptcy (8-K 1.03)",
  delisting_form25: "Delisting notice (Form 25)",
  deregistration_form15: "Deregistration (Form 15)",
  merger_close_8k: "Merger / Acquisition close (8-K)",
  feed_stopped: "Listing / Feed stopped",
};

const STATE_DISPLAY: Record<CandidateState, string> = {
  inbox: "Inbox",
  voting: "Voting",
  silent: "Silent",
  excluded: "Excluded",
  retired: "Retired",
  unresolved: "Unresolved",
};

function MiniPips({ pips, risk = false }: { pips: number | null | undefined; risk?: boolean }) {
  if (pips == null) return <span className="bs-tier-sub">—</span>;
  return (
    <span className="bs-pips-mini" aria-label={`${pips} of 4 pips`}>
      {[0, 1, 2, 3].map((i) => (
        <span key={i} className={`bs-pip-mini${i < pips ? " on" : ""}${risk ? " risk" : ""}`} />
      ))}
    </span>
  );
}

export function CandidateInspectorRail({
  thesisId,
  asof,
  candidate,
  realLinks,
  onTransition,
  transitionPending = false,
  onSelectThesis,
}: CandidateInspectorRailProps) {
  const [fitDraft, setFitDraft] = useState("");
  const [excludeReason, setExcludeReason] = useState("");
  const [showShared, setShowShared] = useState(false);

  // Purity editing / manual form state (always available, fixing the 20-F/40-F dead-end)
  const [puritySegment, setPuritySegment] = useState("");
  const [purityPct, setPurityPct] = useState("");
  const [puritySourceUrl, setPuritySourceUrl] = useState("");
  const [purityNote, setPurityNote] = useState("");
  const [extractedFact, setExtractedFact] = useState<ExtractedFact | null>(null);
  const [extractEmptyReason, setExtractEmptyReason] = useState<string | null>(null);
  const [purityConfirmedMsg, setPurityConfirmedMsg] = useState<string | null>(null);

  const extractPurity = useExtractCandidatePurity(thesisId);
  const ratifyPurity = useRatifyBuildPurity(thesisId);

  const cid = candidate?.id ?? null;
  const activeCidRef = useRef<string | null>(cid);
  activeCidRef.current = cid;

  useEffect(() => {
    if (!candidate) return;
    setFitDraft(candidate.fit_summary ?? "");
    setExcludeReason(candidate.decision_reason ?? "");
    setPuritySegment(
      candidate.confirmed_purity_segment ?? candidate.est_purity_segment ?? "",
    );
    setPurityPct(
      candidate.confirmed_purity_pct != null
        ? String(candidate.confirmed_purity_pct)
        : candidate.est_purity_pct != null
          ? String(candidate.est_purity_pct)
          : "",
    );
    setPuritySourceUrl(
      candidate.confirmed_purity_source_url ??
        candidate.est_purity_source_url ??
        candidate.edgar_url ??
        "",
    );
    setPurityNote(candidate.est_purity_basis ?? "");
    setExtractedFact(null);
    setExtractEmptyReason(null);
    setPurityConfirmedMsg(null);
    extractPurity.reset();
    ratifyPurity.reset();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cid]);

  if (!candidate) {
    return (
      <aside className="bs-rail" aria-label="Candidate inspector">
        <div className="bs-rail-empty">
          Select any Inbox or Basket row (or press <kbd>j</kbd>/<kbd>k</kbd>) to inspect filing
          evidence, torque &amp; survival figures, placement, and purity.
        </div>
      </aside>
    );
  }

  const isEtf = candidate.instrument_kind === "etf";
  const currentSegments = candidate.segments ?? [];
  const undoMeta: CandidateUndoMeta = {
    prevState: candidate.state,
    prevSegments: currentSegments,
    prevSignedOff: Boolean(candidate.signed_off),
    prevConviction: candidate.conviction ?? null,
    prevContextRole: (candidate.context_role ?? null) as ContextRole | null,
    prevFitSummary: candidate.fit_summary ?? "",
  };
  const originLabel = originWithFiler(candidate.origin, candidate.foreign_filer_form);
  const effectiveVotingSegments = () => {
    const existingReal = currentSegments.filter((s) => !isSilentLink(s));
    if (existingReal.length > 0) return existingReal;
    const proposedReal = (candidate.proposed_segments ?? []).filter((s) => !isSilentLink(s));
    if (proposedReal.length > 0) return proposedReal;
    return realLinks.length > 0 ? [realLinks[0].label] : [];
  };

  const toggleRealLink = (label: string) => {
    const realNow = currentSegments.filter((s) => !isSilentLink(s));
    const has = realNow.includes(label);
    const next = has ? realNow.filter((x) => x !== label) : [...realNow, label];
    onTransition(
      candidate.id,
      {
        target_state: "voting",
        segments: next,
      },
      undoMeta,
    );
  };

  const saveFitSummary = () => {
    onTransition(
      candidate.id,
      {
        target_state: candidate.state,
        segments: currentSegments,
        thesis_fit: fitDraft.trim(),
      },
      undoMeta,
    );
  };

  const handleExtractPurity = async () => {
    const targetId = candidate.id;
    setPurityConfirmedMsg(null);
    try {
      const res = await extractPurity.mutateAsync(targetId);
      if (activeCidRef.current !== targetId) return;
      const rev = (res.extraction.facts ?? []).find((f) => f.fact_type === "revenue_mix") ?? null;
      setExtractedFact(rev);
      setExtractEmptyReason(res.extraction.empty_reason ?? null);
      if (res.candidate.est_purity_pct != null) {
        setPurityPct(String(res.candidate.est_purity_pct));
      } else if (rev?.value != null) {
        setPurityPct(String(rev.value));
      }
      if (res.candidate.est_purity_segment) {
        setPuritySegment(res.candidate.est_purity_segment);
      }
      if (res.candidate.est_purity_source_url) {
        setPuritySourceUrl(res.candidate.est_purity_source_url);
      } else if (rev?.source_ref) {
        setPuritySourceUrl(rev.source_ref);
      }
      if (res.candidate.est_purity_basis) {
        setPurityNote(res.candidate.est_purity_basis);
      }
    } catch {
      // Mutation error is surfaced via extractPurity.error in the rail.
    }
  };

  const confirmPurity = async (opts?: { useEstimate?: boolean }) => {
    if (!candidate.security_id) return;
    const targetId = candidate.id;
    const pctNum = opts?.useEstimate && candidate.est_purity_pct != null
      ? candidate.est_purity_pct
      : Number(purityPct);
    const segLabel =
      opts?.useEstimate && candidate.est_purity_segment
        ? candidate.est_purity_segment
        : puritySegment.trim() || candidate.proposed_segments?.[0] || "on-thesis";
    if (!Number.isFinite(pctNum) || pctNum < 0 || pctNum > 100 || !segLabel) return;

    const sourceRef =
      puritySourceUrl.trim() ||
      extractedFact?.source_ref ||
      candidate.est_purity_source_url ||
      candidate.edgar_url ||
      "manual";
    const source =
      extractedFact?.source ??
      (candidate.foreign_filer_form ? `${candidate.foreign_filer_form.toLowerCase()}-manual` : "operator-manual");
    const eventDate =
      extractedFact?.event_date ?? candidate.latest_filing_date ?? asof ?? todayISO();

    try {
      await ratifyPurity.mutateAsync({
        fact_type: "revenue_mix",
        security_id: candidate.security_id,
        segment_label: segLabel,
        mix_pct: pctNum,
        source,
        source_ref: sourceRef,
        event_date: eventDate,
        note: purityNote.trim() || null,
        estimate: candidate.est_purity_pct ?? extractedFact?.value ?? undefined,
      });
      if (activeCidRef.current !== targetId) return;
      setPurityConfirmedMsg(`Confirmed ${pctNum}% (${segLabel})`);
    } catch {
      // Mutation error is surfaced via ratifyPurity.error in the rail.
    }
  };

  const alert = candidate.lifecycle_alert ?? null;
  const passages = extractedFact?.located_passages ?? [];

  return (
    <aside className="bs-rail" aria-label="Candidate inspector" data-testid="inspector-rail">
      {/* Header & identity chips */}
      <div className="bs-rail-head">
        <div className="bs-rail-title">
          <div>
            <span className="bs-rail-tk">{candidate.ticker || "UNRESOLVED"}</span>{" "}
            <span className="bs-chip">{STATE_DISPLAY[candidate.state]}</span>
          </div>
          {candidate.edgar_url && (
            <ExternalLink className="bs-chip" href={candidate.edgar_url} title={candidate.edgar_url}>
              {isSecLink(candidate.edgar_url) ? "EDGAR ↗" : "Filing ↗"}
            </ExternalLink>
          )}
        </div>
        <div className="bs-rail-co">{candidate.company_name || "Unknown issuer"}</div>
        <div className="bs-chips">
          {candidate.business_type && (
            <span className="bs-chip">{businessTypeLabel(candidate.business_type)}</span>
          )}
          {candidate.sector && <span className="bs-chip">{candidate.sector}</span>}
          {candidate.exchange && <span className="bs-chip">{candidate.exchange}</span>}
          {originLabel && <span className="bs-chip">{originLabel}</span>}
          {isEtf && <span className="bs-chip link">ETF / Fund</span>}
          {candidate.state === "inbox" && (
            <span className="bs-chip">Tier {candidate.triage_tier}</span>
          )}
        </div>

        {(candidate.other_cards ?? []).length > 0 && (
          <div style={{ display: "flex", flexWrap: "wrap", gap: 4, alignItems: "center", marginTop: 2 }}>
            <span className="bs-tier-sub">Also on:</span>
            {(candidate.other_cards ?? []).map((oc) => (
              <button
                key={oc.thesis_id}
                type="button"
                className="bs-pb-pill"
                onClick={() => onSelectThesis?.(oc.thesis_id, "build")}
              >
                {oc.thesis_name}
                {oc.segment ? ` (${oc.segment})` : ""}
              </button>
            ))}
          </div>
        )}
      </div>

      {/* Lifecycle Alert Banner */}
      {alert && (
        <div className="bs-alert-box danger" data-testid="inspector-lifecycle-alert">
          <div style={{ fontWeight: 700, color: "var(--neg)" }}>
            ⚠ {LIFECYCLE_LABELS[alert.event_kind] ?? alert.event_kind}
          </div>
          <div className="bs-tier-sub">
            {[alert.form, alert.filed, alert.detail].filter(Boolean).join(" · ")}
          </div>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 6, alignItems: "center" }}>
            {alert.source_ref && (
              <ExternalLink className="bs-chip" href={alert.source_ref}>
                {isSecLink(alert.source_ref) ? "EDGAR filing ↗" : "Source ↗"}
              </ExternalLink>
            )}
            {candidate.state !== "retired" && (
              <button
                type="button"
                className="bs-btn danger sm"
                disabled={transitionPending}
                onClick={() =>
                  onTransition(
                    candidate.id,
                    {
                      target_state: "retired",
                      reason: alert.event_kind,
                      retired_source_ref: alert.source_ref ?? null,
                    },
                    undoMeta,
                  )
                }
              >
                Retire member
              </button>
            )}
          </div>
        </div>
      )}

      {candidate.mention_drop && (
        <div className="bs-tier-sub">○ Mention dropped in latest annual filing — review fit below.</div>
      )}

      {/* Placement Controls (WB#1: atomic + reversible) */}
      <div className="bs-rail-sec">
        <div className="bs-rail-h">
          <span>Placement</span>
          <button
            type="button"
            className={`bs-btn sm ${candidate.signed_off ? "pos" : "ghost"}`}
            disabled={transitionPending || !candidate.security_id}
            onClick={() =>
              onTransition(
                candidate.id,
                {
                  target_state: candidate.state,
                  segments: currentSegments,
                  signed_off: !candidate.signed_off,
                },
                undoMeta,
              )
            }
          >
            {candidate.signed_off ? "✓ Signed off" : "Sign off"}
          </button>
        </div>

        <div style={{ display: "flex", flexWrap: "wrap", gap: 5 }}>
          {isEtf ? (
            <button
              type="button"
              className="bs-btn primary sm"
              disabled={transitionPending}
              onClick={() =>
                onTransition(
                  candidate.id,
                  { target_state: "silent", segments: [ETFS] },
                  undoMeta,
                )
              }
            >
              Move to ETFs
            </button>
          ) : (
            <>
              <button
                type="button"
                className={`bs-btn sm ${candidate.state === "voting" ? "pos" : "primary"}`}
                disabled={transitionPending || !candidate.security_id}
                onClick={() =>
                  onTransition(
                    candidate.id,
                    { target_state: "voting", segments: effectiveVotingSegments() },
                    undoMeta,
                  )
                }
              >
                Accept to Voting
              </button>
              <button
                type="button"
                className="bs-btn sm"
                disabled={transitionPending || !candidate.security_id}
                onClick={() =>
                  onTransition(
                    candidate.id,
                    { target_state: "silent", segments: [CONTEXT] },
                    undoMeta,
                  )
                }
              >
                Context
              </button>
              <button
                type="button"
                className="bs-btn sm"
                disabled={transitionPending || !candidate.security_id}
                onClick={() =>
                  onTransition(
                    candidate.id,
                    { target_state: "silent", segments: [BENCH] },
                    undoMeta,
                  )
                }
              >
                Bench
              </button>
            </>
          )}

          {candidate.state === "excluded" || candidate.state === "retired" ? (
            <button
              type="button"
              className="bs-btn pos sm"
              disabled={transitionPending}
              onClick={() =>
                onTransition(candidate.id, { target_state: "inbox" }, undoMeta)
              }
            >
              Restore to Inbox
            </button>
          ) : (
            <>
              <button
                type="button"
                className="bs-btn ghost sm"
                disabled={transitionPending || !candidate.security_id}
                onClick={() =>
                  onTransition(
                    candidate.id,
                    {
                      target_state: "excluded",
                      reason: excludeReason.trim() || null,
                    },
                    undoMeta,
                  )
                }
              >
                Exclude
              </button>
              <button
                type="button"
                className="bs-btn ghost sm"
                disabled={transitionPending || !candidate.security_id}
                onClick={() =>
                  onTransition(
                    candidate.id,
                    {
                      target_state: "retired",
                      reason: excludeReason.trim() || "retired",
                      retired_source_ref: alert?.source_ref ?? null,
                    },
                    undoMeta,
                  )
                }
              >
                Retire
              </button>
            </>
          )}
        </div>

        {/* Value-chain link checkboxes */}
        {!isEtf && realLinks.length > 0 && candidate.security_id && (
          <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <span className="bs-metric-k">Value-chain links</span>
            <div className="bs-check-grid">
              {realLinks.map((seg) => {
                const on = currentSegments.includes(seg.label);
                return (
                  <label key={seg.label} className={`bs-check-pill${on ? " on" : ""}`}>
                    <input
                      type="checkbox"
                      checked={on}
                      disabled={transitionPending}
                      onChange={() => toggleRealLink(seg.label)}
                    />
                    <span>{seg.label}</span>
                  </label>
                );
              })}
            </div>
          </div>
        )}

        {/* Context role selector */}
        {!isEtf && candidate.security_id && (
          <label style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 11.5 }}>
            <span className="bs-metric-k" style={{ minWidth: 82 }}>Context role</span>
            <select
              className="bs-select"
              aria-label="Context role"
              value={candidate.context_role ?? ""}
              disabled={transitionPending}
              onChange={(e) => {
                const val = (e.target.value || null) as ContextRole | null;
                onTransition(
                  candidate.id,
                  {
                    target_state: candidate.state === "inbox" ? "silent" : candidate.state,
                    segments:
                      candidate.state === "inbox"
                        ? [CONTEXT]
                        : currentSegments,
                    context_role: val,
                  },
                  undoMeta,
                );
              }}
            >
              <option value="">None</option>
              {CONTEXT_ROLES.map((r) => (
                <option key={r} value={r} title={CONTEXT_ROLE_DESCRIPTION[r]}>
                  {CONTEXT_ROLE_LABEL[r]}
                </option>
              ))}
            </select>
          </label>
        )}

        {/* Quiet 1-5 Focus weight (strictly display-only, Invariant 4) */}
        {candidate.security_id && (
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 6 }}>
            <span className="bs-metric-k" title="Display & sorting only — never a call input">
              Focus weight <em style={{ fontWeight: 400, textTransform: "none" }}>(display only)</em>
            </span>
            <div className="bs-focus-row">
              {[1, 2, 3, 4, 5].map((n) => (
                <button
                  key={n}
                  type="button"
                  className={`bs-focus-btn${candidate.conviction === n ? " on" : ""}`}
                  aria-label={`Focus weight ${n}`}
                  disabled={transitionPending}
                  onClick={() =>
                    onTransition(
                      candidate.id,
                      {
                        target_state: candidate.state,
                        segments: currentSegments,
                        conviction: candidate.conviction === n ? null : n,
                      },
                      undoMeta,
                    )
                  }
                >
                  {n}
                </button>
              ))}
            </div>
          </div>
        )}
      </div>

      {/* Filing Evidence & Thesis Fit */}
      <div className="bs-rail-sec">
        <div className="bs-rail-h">
          <span>Filing Evidence &amp; Fit</span>
          <span className="bs-num" style={{ fontSize: 10 }}>
            {candidate.latest_form ? `${candidate.latest_form} · ` : ""}
            {candidate.filing_hit_count} hits ({candidate.operating_hits} op)
            {candidate.latest_filing_date ? ` · ${candidate.latest_filing_date}` : ""}
          </span>
        </div>

        {candidate.off_thesis && (
          <div className="bs-alert-box" data-testid="inspector-off-thesis">
            <b>Off-thesis flag:</b> {candidate.off_thesis_reason || "Filing evidence appears tangential."}
          </div>
        )}

        <textarea
          className="bs-textarea"
          aria-label="Thesis fit summary"
          maxLength={LIMITS.prose}
          placeholder="Concise filing-grounded note on why this company fits the thesis..."
          value={fitDraft}
          onChange={(e) => setFitDraft(e.target.value)}
        />
        {fitDraft.trim() !== (candidate.fit_summary ?? "").trim() && (
          <div>
            <button
              type="button"
              className="bs-btn sm"
              disabled={transitionPending}
              onClick={saveFitSummary}
            >
              Save fit note
            </button>
          </div>
        )}

        {(candidate.matched_terms ?? []).length > 0 && (
          <div className="bs-chips">
            {(candidate.matched_terms ?? []).map((t) => (
              <span key={t} className="bs-chip link">
                {t}
              </span>
            ))}
          </div>
        )}

        {(candidate.sample_filings ?? []).length > 0 && (
          <div className="bs-chips">
            {(candidate.sample_filings ?? []).map((sf, idx) => (
              <ExternalLink
                key={`${sf.accession ?? idx}`}
                className="bs-chip"
                href={sf.url}
                title={sf.url ?? undefined}
              >
                {sf.form ?? "Filing"} · {sf.filed ?? "—"} ↗
              </ExternalLink>
            ))}
          </div>
        )}

        {candidate.quote && <div className="bs-quote">&ldquo;{candidate.quote}&rdquo;</div>}

        {(candidate.etf_weights ?? []).length > 0 && (
          <div className="bs-chips">
            {(candidate.etf_weights ?? []).map((ew, i) => (
              <ExternalLink key={i} className="bs-chip" href={ew.source_ref}>
                {ew.etf_ticker}
                {ew.pct_val != null ? ` ${ew.pct_val.toFixed(2)}%` : ""}
              </ExternalLink>
            ))}
          </div>
        )}
      </div>

      {/* Torque & Survival Snapshot (Read-only DATA scope) */}
      <div className="bs-rail-sec">
        <div className="bs-rail-h">
          <span>Torque &amp; Survival (DATA)</span>
          {candidate.security_id && (
            <button
              type="button"
              className="bs-btn ghost sm"
              onClick={() => setShowShared((v) => !v)}
            >
              {showShared ? "Hide shared values" : "Shared values / Flag"}
            </button>
          )}
        </div>

        <div className="bs-metric-grid">
          <div className="bs-metric-box">
            <span className="bs-metric-k">Market cap</span>
            <span className="bs-metric-v">
              <CapText value={candidate.market_cap_usd} gap={capGap(candidate.market_cap_gap, candidate.market_cap_note)} />
            </span>
            <span className="bs-metric-sub">
              {candidate.market_cap_gap
                ? (candidate.market_cap_note ?? candidate.market_cap_gap)
                : (candidate.cap_tier ?? "unclassified")}
            </span>
          </div>
          <div className="bs-metric-box">
            <span className="bs-metric-k">20d ADV liquidity</span>
            <span className="bs-metric-v">
              {candidate.adv_20d_usd != null ? shortMoney(candidate.adv_20d_usd) : "—"}
            </span>
            <span className="bs-metric-sub">
              {candidate.adv_20d_usd == null && candidate.adv_20d_note
                ? candidate.adv_20d_note
                : "avg daily dollar vol"}
            </span>
          </div>
          <div className="bs-metric-box">
            <span className="bs-metric-k">Last close</span>
            <span className="bs-metric-v">
              {candidate.latest_price != null ? `$${candidate.latest_price.toFixed(2)}` : "—"}
            </span>
            <span className="bs-metric-sub">{candidate.latest_price_date ?? "no bar"}</span>
          </div>
          <div className="bs-metric-box">
            <span className="bs-metric-k">Runway</span>
            <span className="bs-metric-v">
              {candidate.cash_generative
                ? "Cash-gen"
                : candidate.runway_months != null
                  ? `${Math.round(candidate.runway_months)} mo`
                  : "—"}
            </span>
            <MiniPips pips={candidate.runway_pips} />
          </div>
          <div className="bs-metric-box">
            <span className="bs-metric-k">Dilution overhang</span>
            <span
              className="bs-metric-v"
              title={overhangText(candidate.dilution_overhang_pct, candidate.dilution_read).title}
            >
              {overhangText(candidate.dilution_overhang_pct, candidate.dilution_read, true).text}
            </span>
            <MiniPips pips={candidate.dilution_pips} risk />
          </div>
          <div className="bs-metric-box">
            <span className="bs-metric-k">Discovery sources</span>
            <span className="bs-metric-sub">
              {(candidate.discovery_sources ?? []).join(", ") || "—"}
            </span>
          </div>
        </div>

        {showShared && candidate.security_id && (
          <div style={{ marginTop: 4 }}>
            <SharedValues securityId={candidate.security_id} asof={asof} />
          </div>
        )}
      </div>

      {/* Purity Block: Confirmed OR ~est + Extract + Always-Available Manual Form */}
      {candidate.security_id && !isEtf && (
        <div className="bs-rail-sec" data-testid="inspector-purity-block">
          <div className="bs-rail-h">
            <span>Revenue Purity (yours to confirm)</span>
            <button
              type="button"
              className="bs-btn sm"
              disabled={extractPurity.isPending}
              onClick={handleExtractPurity}
            >
              {extractPurity.isPending ? "Extracting…" : "↻ Extract from filings (10-K / 20-F)"}
            </button>
          </div>

          {candidate.confirmed_purity_pct != null ? (
            <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 6 }}>
              <span className="bs-chip purity-ok">
                ✓ Confirmed {candidate.confirmed_purity_pct}%
              </span>
              {candidate.confirmed_purity_segment && (
                <span className="bs-tier-sub">{candidate.confirmed_purity_segment}</span>
              )}
              {candidate.confirmed_purity_source_url && (
                <ExternalLink className="bs-chip" href={candidate.confirmed_purity_source_url}>
                  source ↗
                </ExternalLink>
              )}
            </div>
          ) : candidate.est_purity_pct != null ? (
            <div className="bs-alert-box" data-testid="inspector-est-purity">
              <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 6 }}>
                <span className="bs-chip purity-est">
                  ~est {candidate.est_purity_pct}% (unconfirmed)
                </span>
                {candidate.est_purity_segment && (
                  <span style={{ fontWeight: 600 }}>{candidate.est_purity_segment}</span>
                )}
              </div>
              {candidate.est_purity_basis && (
                <div className="bs-tier-sub">{candidate.est_purity_basis}</div>
              )}
              <div style={{ display: "flex", flexWrap: "wrap", gap: 6, alignItems: "center" }}>
                <button
                  type="button"
                  className="bs-btn pos sm"
                  disabled={ratifyPurity.isPending}
                  onClick={() => confirmPurity({ useEstimate: true })}
                >
                  ✓ Confirm ~est {candidate.est_purity_pct}%
                </button>
                {candidate.est_purity_source_url && (
                  <ExternalLink className="bs-chip" href={candidate.est_purity_source_url}>
                    {isSecLink(candidate.est_purity_source_url) ? "EDGAR ↗" : "Source ↗"}
                  </ExternalLink>
                )}
              </div>
            </div>
          ) : (
            <div className="bs-tier-sub">
              No purity on file yet. Extract from filings or enter manually below (works for 20-F / 40-F and pre-revenue names).
            </div>
          )}

          {extractPurity.isError && (
            <div className="note err">
              {refusalText(extractPurity.error) ??
                `Couldn't extract purity — ${errText(extractPurity.error)}.`}
            </div>
          )}

          {extractEmptyReason && passages.length === 0 && (
            <div className="bs-tier-sub">
              Extractor note: {extractEmptyReason}. Enter purity manually below.
            </div>
          )}

          {passages.length > 0 && <LocatedPassages passages={passages} />}

          {/* Always-available manual / override purity form */}
          <div style={{ display: "flex", flexDirection: "column", gap: 6, marginTop: 4 }}>
            <div style={{ display: "grid", gridTemplateColumns: "1fr 84px", gap: 6 }}>
              <input
                className="bs-input"
                aria-label="Manual purity segment"
                maxLength={LIMITS.line}
                placeholder="On-thesis segment (e.g. Uranium)"
                value={puritySegment}
                onChange={(e) => setPuritySegment(e.target.value)}
              />
              <input
                className="bs-input"
                type="number"
                min={0}
                max={100}
                step="0.1"
                aria-label="Manual purity percent"
                placeholder="%"
                value={purityPct}
                onChange={(e) => setPurityPct(e.target.value)}
              />
            </div>
            <input
              className="bs-input"
              aria-label="Manual purity source URL"
              maxLength={LIMITS.url}
              placeholder="Filing URL (optional, defaults to EDGAR)"
              value={puritySourceUrl}
              onChange={(e) => setPuritySourceUrl(e.target.value)}
            />
            <input
              className="bs-input"
              aria-label="Manual purity note"
              maxLength={LIMITS.prose}
              placeholder="Basis / note (optional)"
              value={purityNote}
              onChange={(e) => setPurityNote(e.target.value)}
            />
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <button
                type="button"
                className="bs-btn sm"
                disabled={
                  ratifyPurity.isPending ||
                  !puritySegment.trim() ||
                  purityPct.trim() === "" ||
                  !Number.isFinite(Number(purityPct)) ||
                  Number(purityPct) < 0 ||
                  Number(purityPct) > 100
                }
                onClick={() => confirmPurity({ useEstimate: false })}
              >
                {ratifyPurity.isPending ? "Saving…" : "Save / Override purity"}
              </button>
              {purityConfirmedMsg && (
                <span style={{ fontSize: 11, color: "var(--pos)" }}>✓ {purityConfirmedMsg}</span>
              )}
            </div>
            {ratifyPurity.isError && (
              <div className="note err">
                Couldn&apos;t save purity — {errText(ratifyPurity.error)}.
              </div>
            )}
          </div>
        </div>
      )}
    </aside>
  );
}
