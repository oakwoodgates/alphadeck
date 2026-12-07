import { useEffect, useRef, useState } from "react";

import {
  useExtractCandidatePurity,
  useRatifyBuildPurity,
  type CandidateOut,
} from "../api/buildHooks";
import type { ExtractedFact } from "../api/hooks";
import { LIMITS } from "../api/limits";
import { refusalText } from "../api/refusals";
import { ExternalLink, isSecLink } from "../components/ExternalLink";
import { LocatedPassages } from "../components/LocatedPassages";
import { todayISO } from "../util/format";
import { errText, originWithFiler } from "../workbench/format";
import "./build.css";

export interface PuritySprintModalProps {
  thesisId: string;
  asof: string;
  candidates: CandidateOut[];
  onClose: () => void;
}

export function PuritySprintModal({
  thesisId,
  asof,
  candidates,
  onClose,
}: PuritySprintModalProps) {
  const [confirmedIds, setConfirmedIds] = useState<Set<string>>(() => new Set());

  // Queue of voting members missing confirmed purity (captured on open, updated as confirmed)
  const queue = candidates.filter(
    (c) =>
      c.state === "voting" &&
      c.instrument_kind !== "etf" &&
      c.security_id != null &&
      c.confirmed_purity_pct == null &&
      !confirmedIds.has(c.id),
  );

  const [index, setIndex] = useState(0);
  const [confirmedCount, setConfirmedCount] = useState(0);
  const [segment, setSegment] = useState("");
  const [pct, setPct] = useState("");
  const [sourceUrl, setSourceUrl] = useState("");
  const [note, setNote] = useState("");
  const [extracted, setExtracted] = useState<ExtractedFact | null>(null);
  const [confirmExtractPrompt, setConfirmExtractPrompt] = useState(false);

  const extractPurity = useExtractCandidatePurity(thesisId);
  const ratify = useRatifyBuildPurity(thesisId);

  const safeIndex = queue.length > 0 ? Math.min(index, queue.length - 1) : 0;
  const current = queue[safeIndex] ?? null;
  const activeCidRef = useRef<string | null>(current?.id ?? null);
  activeCidRef.current = current?.id ?? null;

  useEffect(() => {
    if (!current) return;
    setSegment(current.est_purity_segment ?? current.segments?.[0] ?? "");
    setPct(current.est_purity_pct != null ? String(current.est_purity_pct) : "");
    setSourceUrl(current.est_purity_source_url ?? current.edgar_url ?? "");
    setNote(current.est_purity_basis ?? "");
    setExtracted(null);
    setConfirmExtractPrompt(false);
    extractPurity.reset();
    ratify.reset();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [current?.id]);

  const canConfirm =
    current != null &&
    current.security_id != null &&
    segment.trim().length > 0 &&
    pct.trim() !== "" &&
    Number.isFinite(Number(pct)) &&
    Number(pct) >= 0 &&
    Number(pct) <= 100 &&
    !ratify.isPending;

  const handleConfirm = async () => {
    if (!current || !current.security_id || !canConfirm) return;
    const targetId = current.id;
    try {
      await ratify.mutateAsync({
        fact_type: "revenue_mix",
        security_id: current.security_id,
        segment_label: segment.trim(),
        mix_pct: Number(pct),
        source:
          extracted?.source ??
          (current.foreign_filer_form
            ? `${current.foreign_filer_form.toLowerCase()}-manual`
            : "operator-manual"),
        source_ref:
          sourceUrl.trim() ||
          extracted?.source_ref ||
          current.est_purity_source_url ||
          current.edgar_url ||
          "manual",
        event_date: extracted?.event_date ?? current.latest_filing_date ?? asof ?? todayISO(),
        note: note.trim() || null,
        estimate: current.est_purity_pct ?? extracted?.value ?? undefined,
      });
      setConfirmedIds((prev) => {
        const next = new Set(prev);
        next.add(targetId);
        return next;
      });
      setConfirmedCount((n) => n + 1);
      if (activeCidRef.current !== targetId) return;
      // Do not increment index here: once the confirmed item drops out of `queue`, the next item
      // shifts naturally into `safeIndex` (and `Math.min(index, queue.length - 1)` clamps the tail).
    } catch {
      // Mutation error is surfaced via ratify.error in the modal.
    }
  };

  const handleSkip = () => {
    if (queue.length <= 1) return;
    setIndex((safeIndex + 1) % queue.length);
  };

  const handleExtractNow = async () => {
    if (!current) return;
    const targetId = current.id;
    setConfirmExtractPrompt(false);
    try {
      const res = await extractPurity.mutateAsync(targetId);
      if (activeCidRef.current !== targetId) return;
      const rev = (res.extraction.facts ?? []).find((f) => f.fact_type === "revenue_mix") ?? null;
      setExtracted(rev);
      if (res.candidate.est_purity_pct != null) setPct(String(res.candidate.est_purity_pct));
      else if (rev?.value != null) setPct(String(rev.value));
      if (res.candidate.est_purity_segment) setSegment(res.candidate.est_purity_segment);
      if (res.candidate.est_purity_source_url) setSourceUrl(res.candidate.est_purity_source_url);
      else if (rev?.source_ref) setSourceUrl(rev.source_ref);
      if (res.candidate.est_purity_basis) setNote(res.candidate.est_purity_basis);
    } catch {
      // Mutation error is surfaced via extractPurity.error in the modal.
    }
  };

  // Keyboard flow inside modal: Enter confirms (outside textarea), Tab on action bar skips, Esc closes
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const totalRemaining = queue.length;
  const origin = current ? originWithFiler(current.origin, current.foreign_filer_form) : null;
  const passages = extracted?.located_passages ?? [];

  return (
    <div className="bs-modal-backdrop" role="dialog" aria-modal="true" aria-label="Purity Sprint">
      <div className="bs-modal">
        <div className="bs-modal-head">
          <div>
            <h2>Purity Sprint</h2>
            <div className="bs-tier-sub">
              {totalRemaining > 0
                ? `${safeIndex + 1} of ${totalRemaining} unconfirmed voting members · ${confirmedCount} confirmed this session`
                : `All voting members have confirmed purity (${confirmedCount} confirmed this session).`}
            </div>
          </div>
          <button type="button" className="bs-btn ghost sm" onClick={onClose}>
            ✕ Close
          </button>
        </div>

        {!current ? (
          <div style={{ padding: "18px 4px", display: "flex", flexDirection: "column", gap: 10 }}>
            <div>Every active voting company on this card has a confirmed revenue purity on file.</div>
            <div>
              <button type="button" className="bs-btn primary" onClick={onClose}>
                Done
              </button>
            </div>
          </div>
        ) : (
          <div className="bs-sprint-grid">
            {/* Left column: Filing evidence & located passage */}
            <div className="bs-bp-card">
              <div style={{ display: "flex", alignItems: "baseline", justifyContent: "space-between", gap: 8 }}>
                <div>
                  <span className="bs-rail-tk">{current.ticker}</span>{" "}
                  <span className="bs-rail-co">{current.company_name}</span>
                </div>
                {current.edgar_url && (
                  <ExternalLink className="bs-chip" href={current.edgar_url}>
                    {isSecLink(current.edgar_url) ? "EDGAR ↗" : "Filing ↗"}
                  </ExternalLink>
                )}
              </div>

              <div className="bs-chips">
                {origin && <span className="bs-chip">{origin}</span>}
                {(current.segments ?? []).map((s) => (
                  <span key={s} className="bs-chip link">
                    {s}
                  </span>
                ))}
                {current.est_purity_pct != null && (
                  <span className="bs-chip purity-est">
                    ~est {current.est_purity_pct}% (unconfirmed)
                  </span>
                )}
              </div>

              {current.fit_summary && (
                <div style={{ fontSize: 12, color: "var(--txt-2)" }}>{current.fit_summary}</div>
              )}

              {current.est_purity_basis && (
                <div className="bs-quote">
                  <b>~est basis:</b> {current.est_purity_basis}
                </div>
              )}

              {current.est_purity_source_url && (
                <div>
                  <ExternalLink className="bs-chip" href={current.est_purity_source_url}>
                    {isSecLink(current.est_purity_source_url)
                      ? "Open ~est SEC filing ↗"
                      : "Open ~est source ↗"}
                  </ExternalLink>
                </div>
              )}

              {current.quote && <div className="bs-quote">&ldquo;{current.quote}&rdquo;</div>}

              {passages.length > 0 && <LocatedPassages passages={passages} />}

              <div style={{ marginTop: "auto", paddingTop: 6 }}>
                {!confirmExtractPrompt ? (
                  <button
                    type="button"
                    className="bs-btn sm"
                    disabled={extractPurity.isPending}
                    onClick={() => setConfirmExtractPrompt(true)}
                  >
                    {extractPurity.isPending ? "Extracting…" : "↻ Extract now (10-K / 20-F)"}
                  </button>
                ) : (
                  <div className="bs-alert-box">
                    <span>
                      Run filing purity extraction for <b>{current.ticker}</b>? This uses 1 extract
                      allowance unit.
                    </span>
                    <div style={{ display: "flex", gap: 6 }}>
                      <button
                        type="button"
                        className="bs-btn primary sm"
                        onClick={handleExtractNow}
                      >
                        Confirm extract (1 unit)
                      </button>
                      <button
                        type="button"
                        className="bs-btn ghost sm"
                        onClick={() => setConfirmExtractPrompt(false)}
                      >
                        Cancel
                      </button>
                    </div>
                  </div>
                )}

                {extractPurity.isError && (
                  <div className="note err" style={{ marginTop: 6 }}>
                    {refusalText(extractPurity.error) ??
                      `Couldn't extract — ${errText(extractPurity.error)}.`}
                  </div>
                )}
              </div>
            </div>

            {/* Right column: Pre-filled or manual purity confirmation */}
            <form
              className="bs-bp-card"
              onSubmit={(e) => {
                e.preventDefault();
                handleConfirm();
              }}
            >
              <div className="bs-rail-h">
                <span>Confirm or enter purity</span>
              </div>

              <label style={{ display: "flex", flexDirection: "column", gap: 3 }}>
                <span className="bs-metric-k">On-thesis segment label</span>
                <input
                  className="bs-input"
                  aria-label="Sprint segment label"
                  maxLength={LIMITS.line}
                  placeholder="e.g. Uranium Production"
                  value={segment}
                  onChange={(e) => setSegment(e.target.value)}
                />
              </label>

              <label style={{ display: "flex", flexDirection: "column", gap: 3 }}>
                <span className="bs-metric-k">Revenue purity (%)</span>
                <input
                  className="bs-input"
                  type="number"
                  min={0}
                  max={100}
                  step="0.1"
                  aria-label="Sprint purity percent"
                  placeholder="0 - 100"
                  value={pct}
                  onChange={(e) => setPct(e.target.value)}
                />
              </label>

              <label style={{ display: "flex", flexDirection: "column", gap: 3 }}>
                <span className="bs-metric-k">Source URL (optional)</span>
                <input
                  className="bs-input"
                  aria-label="Sprint source URL"
                  maxLength={LIMITS.url}
                  placeholder="https://www.sec.gov/..."
                  value={sourceUrl}
                  onChange={(e) => setSourceUrl(e.target.value)}
                />
              </label>

              <label style={{ display: "flex", flexDirection: "column", gap: 3 }}>
                <span className="bs-metric-k">Note / basis</span>
                <textarea
                  className="bs-textarea"
                  aria-label="Sprint note"
                  maxLength={LIMITS.prose}
                  rows={3}
                  value={note}
                  onChange={(e) => setNote(e.target.value)}
                />
              </label>

              {ratify.isError && (
                <div className="note err">
                  Couldn&apos;t confirm purity — {errText(ratify.error)}.
                </div>
              )}

              <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginTop: "auto" }}>
                <button
                  type="submit"
                  className="bs-btn pos"
                  disabled={!canConfirm}
                >
                  {ratify.isPending ? "Saving…" : "✓ Confirm (Enter)"}
                </button>
                <button
                  type="button"
                  className="bs-btn"
                  disabled={queue.length <= 1}
                  onClick={handleSkip}
                >
                  Skip
                </button>
              </div>
            </form>
          </div>
        )}
      </div>
    </div>
  );
}
