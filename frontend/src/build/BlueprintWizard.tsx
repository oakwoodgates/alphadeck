import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import {
  useCommitBlueprint,
  useGenerateBlueprint,
  type BlueprintResponseOut,
  type CommitBlueprintCatalystIn,
  type CommitBlueprintLinkIn,
  type CommitBlueprintTermIn,
  type ProbedTermOut,
} from "../api/buildHooks";
import { api } from "../api/client";
import { BLUEPRINT_LIMITS, LIMITS } from "../api/limits";
import { ErrorToast } from "../components/ErrorToast";
import { errText } from "../workbench/format";
import { reservedLinkName } from "../workbench/useChainDraft";
import "./build.css";

export interface BlueprintWizardProps {
  mode: "create" | "upgrade";
  layout?: "page" | "modal";
  existingThesisId?: string;
  initialName?: string;
  initialNarrative?: string;
  initialAnchorTickers?: string[];
  initialAnchorEtfs?: string[];
  initialSeedTerms?: string[];
  onCreated: (result: { primaryThesisId: string; playbookId?: string | null }) => void;
  onClose?: () => void;
}

interface EditableTerm {
  term: string;
  tier: "signal" | "broad";
  source: string;
  included: boolean;
  probe?: ProbedTermOut["probe"];
}

interface EditableLink {
  label: string;
  descriptor: string;
  role: "direct" | "bottleneck" | "ecosystem";
  why_capital_rotates: string;
  included: boolean;
  terms: EditableTerm[];
}

interface EditableEtf {
  ticker: string;
  reason: string;
  included: boolean;
}

interface EditableCatalyst {
  description: string;
  date_hint: string;
  included: boolean;
}

interface EditableKill {
  text: string;
  included: boolean;
}

const parseList = (raw: string): string[] =>
  raw
    .split(/[,\n]+/)
    .map((s) => s.trim())
    .filter(Boolean);

const parseTickers = (raw: string): string[] =>
  Array.from(new Set(parseList(raw).map((t) => t.toUpperCase())));

/** The typed seed terms, a repeat (in any case) dropped as the server drops it. */
const parseTerms = (raw: string): string[] => {
  const seen = new Set<string>();
  return parseList(raw).filter((t) => {
    const key = t.toLowerCase();
    return !seen.has(key) && !!seen.add(key);
  });
};

type LinkIssue = "reserved" | "blank" | "repeat";

const LINK_ISSUE_TEXT: Record<LinkIssue, string> = {
  reserved:
    "Context, ETFs and Bench are built-in links on every card. Rename this link, or it and its terms are not saved.",
  blank: "This link has no name. Name it, or it and its terms are not saved.",
  repeat: "An earlier link has this name. Rename this one, or it and its terms are not saved.",
};

/** Why each included link would be left out of the save; null for one that saves or is unchecked. */
function linkIssues(links: EditableLink[]): (LinkIssue | null)[] {
  const seen = new Set<string>();
  return links.map((l) => {
    if (!l.included) return null;
    const key = l.label.trim().toLowerCase();
    if (!key) return "blank";
    if (reservedLinkName(key)) return "reserved";
    if (seen.has(key)) return "repeat";
    seen.add(key);
    return null;
  });
}

/** What the server's limits leave out of the typed anchors: past the draft's limit, or past the save's. */
function AnchorsPastLimit({
  noun,
  list,
  draftMax,
  saveMax,
}: {
  noun: string;
  list: string[];
  draftMax: number;
  saveMax: number;
}) {
  const saveOnly = list.slice(draftMax, saveMax);
  const left = list.slice(saveMax);
  if (saveOnly.length === 0 && left.length === 0) return null;
  return (
    <div className="bs-tier-sub" role="alert">
      {saveOnly.length > 0 &&
        `The blueprint reads the first ${draftMax} ${noun}. Added to the card but not read: ${saveOnly.join(", ")}. `}
      {left.length > 0 && `A save takes ${saveMax} ${noun}. Not added to the card: ${left.join(", ")}.`}
    </div>
  );
}

const ROLE_LABEL: Record<EditableLink["role"], string> = {
  direct: "Direct",
  bottleneck: "Bottleneck",
  ecosystem: "Ecosystem",
};

function toEditableTerms(items: ProbedTermOut[] | undefined): EditableTerm[] {
  return (items ?? []).map((t) => {
    const p = t.probe ?? null;
    // Auto-uncheck terms whose live SEC filing probe returned 0 hits OR exceeded the broad collision
    // cap (e.g. "service center", "CMC"); operator can still re-check any term with one click.
    const autoUncheck =
      p != null && !p.error && (p.total_hits === 0 || Boolean(p.will_cap_broad));
    return {
      term: t.term,
      tier: t.recommended_tier === "broad" ? "broad" : "signal",
      source: t.source || "blueprint",
      included: !autoUncheck,
      probe: p,
    };
  });
}

export function BlueprintWizard({
  mode,
  layout = "page",
  existingThesisId,
  initialName = "",
  initialNarrative = "",
  initialAnchorTickers = [],
  initialAnchorEtfs = [],
  initialSeedTerms = [],
  onCreated,
  onClose,
}: BlueprintWizardProps) {
  const [step, setStep] = useState<1 | 2>(1);

  // Step 1 intake state
  const [name, setName] = useState(initialName);
  const [narrative, setNarrative] = useState(initialNarrative);
  const [seedsOpen, setSeedsOpen] = useState(
    initialAnchorTickers.length > 0 || initialAnchorEtfs.length > 0 || initialSeedTerms.length > 0,
  );
  const [anchorTickersRaw, setAnchorTickersRaw] = useState(initialAnchorTickers.join(", "));
  const [anchorEtfsRaw, setAnchorEtfsRaw] = useState(initialAnchorEtfs.join(", "));
  const [seedTermsRaw, setSeedTermsRaw] = useState(initialSeedTerms.join(", "));
  const [webSearch, setWebSearch] = useState(true);

  // Step 2 editable blueprint state
  const [blueprint, setBlueprint] = useState<BlueprintResponseOut | null>(null);
  const [links, setLinks] = useState<EditableLink[]>([]);
  const [umbrellaTerms, setUmbrellaTerms] = useState<EditableTerm[]>([]);
  const [suggestedEtfs, setSuggestedEtfs] = useState<EditableEtf[]>([]);
  const [catalysts, setCatalysts] = useState<EditableCatalyst[]>([]);
  const [killCriteria, setKillCriteria] = useState<EditableKill[]>([]);
  const [commitMode, setCommitMode] = useState<"single_card" | "playbook">("single_card");
  const [playbookName, setPlaybookName] = useState("");
  const [autoDiscover, setAutoDiscover] = useState(true);
  const [newTermByLink, setNewTermByLink] = useState<Record<number, string>>({});
  const [newUmbrellaTerm, setNewUmbrellaTerm] = useState("");
  const [discoverStarting, setDiscoverStarting] = useState(false);

  const qc = useQueryClient();
  const generate = useGenerateBlueprint();
  const commit = useCommitBlueprint();
  // the card is saved but some typed anchors are not on it: said once, before the page moves on to the card
  const [savedWithout, setSavedWithout] = useState<{
    anchors: string[];
    result: { primaryThesisId: string; playbookId: string | null };
  } | null>(null);
  // Quick Create is a single-card commit with nothing but the name and narrative: its own mutation, so its
  // pending and error states stay apart from the full Blueprint commit's.
  const quickCreate = useCommitBlueprint();

  const canGenerate = name.trim().length > 0 && narrative.trim().length > 0 && !generate.isPending;

  const typedTickers = parseTickers(anchorTickersRaw);
  const typedEtfs = parseTickers(anchorEtfsRaw);
  const typedSeeds = parseTerms(seedTermsRaw);
  const seedsPastLimit = typedSeeds.slice(BLUEPRINT_LIMITS.draftSeedTerms);
  // the typed ETFs first, so a full list leaves out a suggested one before a typed one
  const etfsToSave = Array.from(
    new Set([
      ...typedEtfs,
      ...suggestedEtfs.filter((e) => e.included).map((e) => e.ticker.toUpperCase()),
    ]),
  );

  const handleGenerate = async () => {
    commit.reset?.();
    try {
      const res = await generate.mutateAsync({
        name: name.trim(),
        narrative: narrative.trim(),
        anchor_tickers: typedTickers.slice(0, BLUEPRINT_LIMITS.draftTickers),
        anchor_etfs: typedEtfs.slice(0, BLUEPRINT_LIMITS.draftEtfs),
        seed_terms: typedSeeds.slice(0, BLUEPRINT_LIMITS.draftSeedTerms),
        web_search: webSearch,
      });
      setBlueprint(res);
      setNewTermByLink({});
      setNewUmbrellaTerm("");
      setLinks(
        (res.links ?? []).map((l) => ({
          label: l.label,
          descriptor: l.descriptor ?? "",
          role: l.role ?? "direct",
          why_capital_rotates: l.why_capital_rotates ?? "",
          included: true,
          terms: toEditableTerms(l.terms),
        })),
      );
      const mergedUmbrella = [
        ...toEditableTerms(res.umbrella_terms),
        ...toEditableTerms(res.reverse_seeded_terms),
      ];
      const seen = new Set<string>();
      setUmbrellaTerms(
        mergedUmbrella.filter((t) => {
          const k = t.term.toLowerCase();
          if (seen.has(k)) return false;
          seen.add(k);
          return true;
        }),
      );
      setSuggestedEtfs(
        (res.suggested_etfs ?? []).map((e) => ({
          ticker: e.ticker,
          reason: e.reason ?? "",
          included: true,
        })),
      );
      setCatalysts(
        (res.draft_catalysts ?? []).map((c) => ({
          description: c.description,
          date_hint: c.date_hint ?? "",
          included: true,
        })),
      );
      setKillCriteria(
        (res.draft_kill_criteria ?? []).map((text) => ({
          text,
          included: true,
        })),
      );
      setPlaybookName(`${name.trim()} Playbook`);
      setStep(2);
    } catch {
      // Error surfaced via generate.error.
    }
  };

  const handleQuickCreate = async () => {
    try {
      const out = await quickCreate.mutateAsync({
        mode: "single_card",
        name: name.trim(),
        narrative: narrative.trim(),
        links: [],
        umbrella_terms: [],
        anchor_tickers: [],
        anchor_etfs: [],
        draft_catalysts: [],
        draft_kill_criteria: [],
      });
      const primaryThesisId = out.cards?.[0]?.thesis_id;
      if (primaryThesisId) onCreated({ primaryThesisId, playbookId: null });
    } catch {
      // Error surfaced via quickCreate.error.
    }
  };

  const issues = linkIssues(links);
  const includedLinks = links.filter((l, i) => l.included && issues[i] === null);

  const effectiveMode =
    mode === "upgrade" || includedLinks.length < 2 ? "single_card" : commitMode;

  const handleCommit = async () => {
    const commitLinks: CommitBlueprintLinkIn[] = includedLinks.map((l) => ({
      label: l.label.trim(),
      descriptor: l.descriptor.trim(),
      role: l.role,
      role_note: l.why_capital_rotates.trim() || null,
      terms: l.terms
        .filter((t) => t.included && t.term.trim())
        .map<CommitBlueprintTermIn>((t) => ({
          term: t.term.trim(),
          tier: t.tier,
          scope_segment: l.label.trim(),
          source: t.source || "blueprint",
          ...(t.probe && !t.probe.error
            ? {
                probe_hits: t.probe.total_hits,
                probe_op_ratio: t.probe.operating_ratio,
                probe_sample_tickers: (t.probe.sample_tickers ?? []).slice(0, 20),
              }
            : {}),
        })),
    }));

    const commitUmbrella: CommitBlueprintTermIn[] = umbrellaTerms
      .filter((t) => t.included && t.term.trim())
      .map((t) => ({
        term: t.term.trim(),
        tier: t.tier,
        scope_segment: null,
        source: t.source || "blueprint",
        ...(t.probe && !t.probe.error
          ? {
              probe_hits: t.probe.total_hits,
              probe_op_ratio: t.probe.operating_ratio,
              probe_sample_tickers: (t.probe.sample_tickers ?? []).slice(0, 20),
            }
          : {}),
      }));

    const draftCatalysts: CommitBlueprintCatalystIn[] = catalysts
      .filter((c) => c.included && c.description.trim())
      .map((c) => ({
        label: c.description.trim(),
        kind: "macro",
        when_date: null,
        when_label: c.date_hint.trim() || null,
      }));

    const draftKillCriteria = killCriteria
      .filter((k) => k.included && k.text.trim())
      .map((k) => k.text.trim());

    try {
      const out = await commit.mutateAsync({
        mode: effectiveMode,
        name: name.trim(),
        narrative: narrative.trim(),
        playbook_name: effectiveMode === "playbook" ? playbookName.trim() || `${name.trim()} Playbook` : null,
        links: commitLinks,
        umbrella_terms: commitUmbrella,
        anchor_tickers: typedTickers.slice(0, BLUEPRINT_LIMITS.saveTickers),
        anchor_etfs: etfsToSave.slice(0, BLUEPRINT_LIMITS.saveEtfs),
        draft_catalysts: draftCatalysts,
        draft_kill_criteria: draftKillCriteria,
        existing_thesis_id: mode === "upgrade" ? existingThesisId ?? null : null,
      });

      const primaryThesisId = out.cards?.[0]?.thesis_id ?? existingThesisId ?? "";
      if (autoDiscover && out.cards && out.cards.length > 0) {
        setDiscoverStarting(true);
        try {
          await Promise.allSettled(
            out.cards.map((c) =>
              api.POST("/build/theses/{thesis_id}/discover", {
                params: { path: { thesis_id: c.thesis_id } },
                body: { scope_segment: null, include_tail_sweep: true, force_fresh_sweep: false },
              }),
            ),
          );
          for (const c of out.cards) {
            qc.invalidateQueries({ queryKey: ["build-studio", c.thesis_id] });
            qc.invalidateQueries({ queryKey: ["build-active-job", c.thesis_id] });
          }
        } finally {
          setDiscoverStarting(false);
        }
      }

      const result = { primaryThesisId, playbookId: out.playbook_id ?? null };
      const anchors = (out.cards ?? []).flatMap((c) => c.anchors_not_added ?? []);
      if (anchors.length > 0) setSavedWithout({ anchors, result });
      else onCreated(result);
    } catch {
      // Error surfaced via commit.error.
    }
  };

  const renderTermChip = (
    t: EditableTerm,
    onToggleInclude: () => void,
    onToggleTier: () => void,
    key: string,
  ) => {
    const p = t.probe;
    const opPct = p?.operating_ratio != null ? Math.round(p.operating_ratio * 100) : null;
    const willCap = p ? (t.tier === "signal" ? p.will_cap_signal : p.will_cap_broad) : false;
    return (
      <div
        key={key}
        className={`bs-term-chip ${t.tier}${willCap ? " capped" : ""}`}
        style={{ opacity: t.included ? 1 : 0.42 }}
      >
        <input
          type="checkbox"
          checked={t.included}
          aria-label={`Include term ${t.term}`}
          onChange={onToggleInclude}
        />
        <span>{t.term}</span>
        <button
          type="button"
          className="bs-btn ghost sm"
          onClick={onToggleTier}
          title="Toggle SIGNAL vs BROAD tier"
        >
          {t.tier === "signal" ? "↑ signal" : "↓ broad"}
        </button>
        {p && (
          <span className="bs-term-probe">
            {p.total_hits} hits
            {opPct != null ? ` · ${opPct}% op` : ""}
            {willCap ? " · ⚠ cap" : ""}
            {p.sample_tickers && p.sample_tickers.length > 0
              ? ` · ${p.sample_tickers.slice(0, 4).join(", ")}`
              : ""}
          </span>
        )}
      </div>
    );
  };

  const headingTitle =
    mode === "upgrade" ? "Upgrade Card to Thesis Blueprint" : "New Thesis Blueprint";
  const stepSubtitle =
    step === 1
      ? "Step 1 of 2 · Describe your hunch — optional tickers, ETFs, and seed terms sharpen the web-grounded blueprint."
      : "Step 2 of 2 · Review value-chain links, live SEC filing probes (0-hit and high-collision capped terms auto-unchecked), ETFs, and draft spine before creating.";

  const wizardBody = (
    <>
        {savedWithout && (
          <>
            <div className="bs-job-strip warn" role="status" data-testid="anchors-not-added">
              <span className="bs-job-stage">⚠ Saved, but not everything was added</span>
              <span className="bs-job-detail">
                Not in the company list, so not on the card: {savedWithout.anchors.join(", ")}
              </span>
            </div>
            <div>
              <button
                type="button"
                className="bs-btn primary"
                onClick={() => onCreated(savedWithout.result)}
              >
                Continue to the card
              </button>
            </div>
          </>
        )}
        {!savedWithout && step === 1 && (
          <>
            <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
              <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                <span className="bs-metric-k">Thesis name</span>
                <input
                  className="bs-input"
                  aria-label="Blueprint thesis name"
                  maxLength={LIMITS.line}
                  placeholder="e.g. Grid-Scale Nuclear & SMR Build-Out"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                />
              </label>

              <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                <span className="bs-metric-k">Narrative / raw hunch</span>
                <textarea
                  className="bs-textarea"
                  aria-label="Blueprint thesis narrative"
                  maxLength={LIMITS.narrative}
                  rows={5}
                  placeholder="Describe the macro catalyst, economic bottleneck, or multi-year structural shift..."
                  value={narrative}
                  onChange={(e) => setNarrative(e.target.value)}
                />
              </label>

              <div>
                <button
                  type="button"
                  className="bs-btn ghost sm"
                  onClick={() => setSeedsOpen((v) => !v)}
                >
                  {seedsOpen ? "▾ Hide optional seeds" : "▸ Add anchor tickers, ETFs, or seed terms (optional)"}
                </button>
              </div>

              {seedsOpen && (
                <div className="bs-bp-card">
                  <label style={{ display: "flex", flexDirection: "column", gap: 3 }}>
                    <span className="bs-metric-k">Anchor tickers (comma-separated)</span>
                    <input
                      className="bs-input"
                      aria-label="Anchor tickers"
                      maxLength={LIMITS.prose}
                      placeholder="e.g. CCJ, SMR, BWXT"
                      value={anchorTickersRaw}
                      onChange={(e) => setAnchorTickersRaw(e.target.value)}
                    />
                  </label>
                  <AnchorsPastLimit
                    noun="anchor tickers"
                    list={typedTickers}
                    draftMax={BLUEPRINT_LIMITS.draftTickers}
                    saveMax={BLUEPRINT_LIMITS.saveTickers}
                  />
                  <label style={{ display: "flex", flexDirection: "column", gap: 3 }}>
                    <span className="bs-metric-k">Anchor ETFs (comma-separated)</span>
                    <input
                      className="bs-input"
                      aria-label="Anchor ETFs"
                      maxLength={LIMITS.prose}
                      placeholder="e.g. URA, NLR"
                      value={anchorEtfsRaw}
                      onChange={(e) => setAnchorEtfsRaw(e.target.value)}
                    />
                  </label>
                  <AnchorsPastLimit
                    noun="anchor ETFs"
                    list={typedEtfs}
                    draftMax={BLUEPRINT_LIMITS.draftEtfs}
                    saveMax={BLUEPRINT_LIMITS.saveEtfs}
                  />
                  <label style={{ display: "flex", flexDirection: "column", gap: 3 }}>
                    <span className="bs-metric-k">Initial seed terms (comma or newline separated)</span>
                    <textarea
                      className="bs-textarea"
                      aria-label="Initial seed terms"
                      maxLength={LIMITS.narrative}
                      rows={2}
                      placeholder="e.g. HALEU, small modular reactor, uranium enrichment"
                      value={seedTermsRaw}
                      onChange={(e) => setSeedTermsRaw(e.target.value)}
                    />
                  </label>
                </div>
              )}
              {/* outside the seeds panel, so hiding the panel never hides it */}
              {seedsPastLimit.length > 0 && (
                <div className="bs-tier-sub" role="alert">
                  The blueprint takes {BLUEPRINT_LIMITS.draftSeedTerms} seed terms. Not used: {seedsPastLimit.join(", ")}.
                </div>
              )}

              <label style={{ display: "inline-flex", alignItems: "center", gap: 8, fontSize: 12 }}>
                <input
                  type="checkbox"
                  checked={webSearch}
                  onChange={(e) => setWebSearch(e.target.checked)}
                />
                <span>
                  <b>Web-grounded Blueprint</b> — run bounded web research to surface hidden bottlenecks and active ETFs (~15–25s)
                </span>
              </label>
            </div>

            {generate.isError && (
              <ErrorToast>Couldn&apos;t generate blueprint — {errText(generate.error)}.</ErrorToast>
            )}
            {quickCreate.isError && (
              <ErrorToast>Couldn&apos;t create card — {errText(quickCreate.error)}.</ErrorToast>
            )}

            <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center" }}>
              <button
                type="button"
                className="bs-btn primary"
                disabled={!canGenerate}
                onClick={handleGenerate}
              >
                {generate.isPending ? "Generating Blueprint…" : "✦ Generate Blueprint"}
              </button>

              {mode === "create" && (
                <button
                  type="button"
                  className="bs-btn"
                  disabled={!name.trim() || !narrative.trim() || quickCreate.isPending || generate.isPending}
                  onClick={handleQuickCreate}
                >
                  {quickCreate.isPending ? "Creating…" : "Quick Create (skip Blueprint)"}
                </button>
              )}

              {onClose && (
                <button type="button" className="bs-btn ghost" onClick={onClose}>
                  Cancel
                </button>
              )}
            </div>
          </>
        )}

        {!savedWithout && step === 2 && blueprint && (
          <>
            {/* Neutral workspace overlap notice (Invariant 4: read-only, never blocking) */}
            {(blueprint.workspace_overlaps ?? []).length > 0 && (
              <div className="bs-bp-card" data-testid="bp-overlap-notice">
                <div className="bs-rail-h">
                  <span>Workspace overlap notice (informational)</span>
                </div>
                {(blueprint.workspace_overlaps ?? []).map((ov) => (
                  <div key={ov.thesis_id} style={{ fontSize: 11.5, color: "var(--txt-2)" }}>
                    <b>{ov.thesis_name}</b>
                    {ov.matched_tickers && ov.matched_tickers.length > 0 && (
                      <span> · tickers: {ov.matched_tickers.join(", ")}</span>
                    )}
                    {ov.matched_terms && ov.matched_terms.length > 0 && (
                      <span> · terms: {ov.matched_terms.join(", ")}</span>
                    )}
                  </div>
                ))}
              </div>
            )}

            {(!blueprint.llm_available || blueprint.web_research_status !== "ran") && (
              <div className="bs-tier-sub">
                Blueprint source:{" "}
                {blueprint.web_research_status === "ran"
                  ? "web-grounded"
                  : blueprint.web_research_status === "truncated"
                    ? "web research cut off at the token limit (the draft used what arrived)"
                    : `web research ${blueprint.web_research_status}`}
                {!blueprint.llm_available ? " (fallback mode — edit links and terms below)" : ""}.
              </div>
            )}

            {/* #9: a cut-off draft is kept but never passes as whole */}
            {blueprint.truncated && (
              <div className="bs-job-strip warn" data-testid="blueprint-truncated">
                <span className="bs-job-stage">⚠ Blueprint cut off</span>
                <span className="bs-job-detail">
                  The model's draft was cut off at the token limit; some links or terms may be missing. Add
                  them below or draft again.
                </span>
              </div>
            )}
            {/* #9: anything left out of the draft or left unprobed is named, never dropped silently */}
            {(blueprint.cut_notes ?? []).length > 0 && (
              <div className="bs-job-strip warn" data-testid="blueprint-cut-notes">
                <span className="bs-job-stage">⚠ Not all kept as drafted</span>
                <ul className="bs-job-detail">
                  {(blueprint.cut_notes ?? []).map((n) => (
                    <li key={n}>{n}</li>
                  ))}
                </ul>
              </div>
            )}

            {/* Value-Chain Links */}
            <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              <div className="bs-rail-h">
                <span>Proposed Value-Chain Links ({includedLinks.length} of {links.length} included)</span>
                <button
                  type="button"
                  className="bs-btn ghost sm"
                  onClick={() =>
                    setLinks((prev) => [
                      ...prev,
                      {
                        label: "New link",
                        descriptor: "",
                        role: "direct",
                        why_capital_rotates: "",
                        included: true,
                        terms: [],
                      },
                    ])
                  }
                >
                  + Add link
                </button>
              </div>

              {links.map((link, idx) => (
                <div key={idx} className={`bs-bp-card${link.included ? "" : " excluded"}`}>
                  <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 8 }}>
                    <input
                      type="checkbox"
                      checked={link.included}
                      aria-label={`Include link ${link.label}`}
                      onChange={() =>
                        setLinks((prev) =>
                          prev.map((x, j) => (j === idx ? { ...x, included: !x.included } : x)),
                        )
                      }
                    />
                    <input
                      className="bs-input"
                      aria-label={`Link label ${idx + 1}`}
                      maxLength={LIMITS.line}
                      style={{ flex: "1 1 180px", fontWeight: 700 }}
                      value={link.label}
                      onChange={(e) =>
                        setLinks((prev) =>
                          prev.map((x, j) => (j === idx ? { ...x, label: e.target.value } : x)),
                        )
                      }
                    />
                    <span className={`bs-chip ${link.role === "bottleneck" ? "warn" : "link"}`}>
                      {ROLE_LABEL[link.role]}
                    </span>
                  </div>
                  {issues[idx] && (
                    <div className="bs-tier-sub" role="alert">
                      {LINK_ISSUE_TEXT[issues[idx]]}
                    </div>
                  )}

                  <input
                    className="bs-input"
                    aria-label={`Link descriptor ${idx + 1}`}
                    maxLength={LIMITS.prose}
                    placeholder="What businesses sit in this link?"
                    value={link.descriptor}
                    onChange={(e) =>
                      setLinks((prev) =>
                        prev.map((x, j) => (j === idx ? { ...x, descriptor: e.target.value } : x)),
                      )
                    }
                  />

                  {link.why_capital_rotates && (
                    <div className="bs-tier-sub">
                      <b>Rotation thesis:</b> {link.why_capital_rotates}
                    </div>
                  )}

                  <div className="bs-term-list">
                    {link.terms.map((t, ti) =>
                      renderTermChip(
                        t,
                        () =>
                          setLinks((prev) =>
                            prev.map((x, j) =>
                              j === idx
                                ? {
                                    ...x,
                                    terms: x.terms.map((yt, k) =>
                                      k === ti ? { ...yt, included: !yt.included } : yt,
                                    ),
                                  }
                                : x,
                            ),
                          ),
                        () =>
                          setLinks((prev) =>
                            prev.map((x, j) =>
                              j === idx
                                ? {
                                    ...x,
                                    terms: x.terms.map((yt, k) =>
                                      k === ti
                                        ? { ...yt, tier: yt.tier === "signal" ? "broad" : "signal" }
                                        : yt,
                                    ),
                                  }
                                : x,
                            ),
                          ),
                        `${idx}-${ti}-${t.term}`,
                      ),
                    )}
                    <div style={{ display: "inline-flex", gap: 4, alignItems: "center" }}>
                      <input
                        className="bs-input"
                        style={{ width: 140, padding: "3px 6px", fontSize: 11 }}
                        placeholder="+ add term"
                        maxLength={LIMITS.term}
                        value={newTermByLink[idx] ?? ""}
                        onChange={(e) =>
                          setNewTermByLink((prev) => ({ ...prev, [idx]: e.target.value }))
                        }
                        onKeyDown={(e) => {
                          if (e.key === "Enter" && (newTermByLink[idx] ?? "").trim()) {
                            e.preventDefault();
                            const term = (newTermByLink[idx] ?? "").trim();
                            setLinks((prev) =>
                              prev.map((x, j) =>
                                j === idx
                                  ? {
                                      ...x,
                                      terms: [
                                        ...x.terms,
                                        { term, tier: "signal", source: "operator", included: true },
                                      ],
                                    }
                                  : x,
                              ),
                            );
                            setNewTermByLink((prev) => ({ ...prev, [idx]: "" }));
                          }
                        }}
                      />
                    </div>
                  </div>
                </div>
              ))}
            </div>

            {/* Card-Wide Umbrella Terms */}
            <div className="bs-bp-card">
              <div className="bs-rail-h">
                <span>Card-Wide Umbrella Terms</span>
              </div>
              <div className="bs-term-list">
                {umbrellaTerms.map((t, i) =>
                  renderTermChip(
                    t,
                    () =>
                      setUmbrellaTerms((prev) =>
                        prev.map((x, j) => (j === i ? { ...x, included: !x.included } : x)),
                      ),
                    () =>
                      setUmbrellaTerms((prev) =>
                        prev.map((x, j) =>
                          j === i ? { ...x, tier: x.tier === "signal" ? "broad" : "signal" } : x,
                        ),
                      ),
                    `u-${i}-${t.term}`,
                  ),
                )}
                <input
                  className="bs-input"
                  style={{ width: 160, padding: "3px 6px", fontSize: 11 }}
                  placeholder="+ umbrella term (Enter)"
                  maxLength={LIMITS.term}
                  value={newUmbrellaTerm}
                  onChange={(e) => setNewUmbrellaTerm(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && newUmbrellaTerm.trim()) {
                      e.preventDefault();
                      const term = newUmbrellaTerm.trim();
                      setUmbrellaTerms((prev) => [
                        ...prev,
                        { term, tier: "signal", source: "operator", included: true },
                      ]);
                      setNewUmbrellaTerm("");
                    }
                  }}
                />
              </div>
            </div>

            {/* Suggested ETFs, Draft Catalysts (non-counting), Draft Kill Criteria */}
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(240px, 1fr))", gap: 10 }}>
              <div className="bs-bp-card">
                <div className="bs-rail-h">
                  <span>Suggested ETFs (silent ETFs rail)</span>
                </div>
                {suggestedEtfs.length === 0 ? (
                  <div className="bs-tier-sub">No ETFs suggested.</div>
                ) : (
                  suggestedEtfs.map((etf, i) => (
                    <label
                      key={etf.ticker}
                      style={{
                        display: "flex",
                        alignItems: "flex-start",
                        gap: 6,
                        fontSize: 11.5,
                        opacity: etf.included ? 1 : 0.45,
                      }}
                    >
                      <input
                        type="checkbox"
                        checked={etf.included}
                        onChange={() =>
                          setSuggestedEtfs((prev) =>
                            prev.map((x, j) => (j === i ? { ...x, included: !x.included } : x)),
                          )
                        }
                      />
                      <span>
                        <b className="bs-tk">{etf.ticker}</b> {etf.reason}
                      </span>
                    </label>
                  ))
                )}
              </div>

              <div className="bs-bp-card">
                <div className="bs-rail-h">
                  <span>Draft Catalysts</span>
                  <span className="bs-chip">non-counting</span>
                </div>
                {catalysts.length === 0 ? (
                  <div className="bs-tier-sub">No draft catalysts.</div>
                ) : (
                  catalysts.map((cat, i) => (
                    <label
                      key={i}
                      style={{
                        display: "flex",
                        alignItems: "flex-start",
                        gap: 6,
                        fontSize: 11.5,
                        opacity: cat.included ? 1 : 0.45,
                      }}
                    >
                      <input
                        type="checkbox"
                        checked={cat.included}
                        onChange={() =>
                          setCatalysts((prev) =>
                            prev.map((x, j) => (j === i ? { ...x, included: !x.included } : x)),
                          )
                        }
                      />
                      <span>
                        {cat.description}
                        {cat.date_hint ? (
                          <span className="bs-tier-sub"> ({cat.date_hint})</span>
                        ) : null}
                      </span>
                    </label>
                  ))
                )}
              </div>

              <div className="bs-bp-card">
                <div className="bs-rail-h">
                  <span>Draft Kill Criteria</span>
                </div>
                {killCriteria.length === 0 ? (
                  <div className="bs-tier-sub">No draft kill criteria.</div>
                ) : (
                  killCriteria.map((k, i) => (
                    <label
                      key={i}
                      style={{
                        display: "flex",
                        alignItems: "flex-start",
                        gap: 6,
                        fontSize: 11.5,
                        opacity: k.included ? 1 : 0.45,
                      }}
                    >
                      <input
                        type="checkbox"
                        checked={k.included}
                        onChange={() =>
                          setKillCriteria((prev) =>
                            prev.map((x, j) => (j === i ? { ...x, included: !x.included } : x)),
                          )
                        }
                      />
                      <span>{k.text}</span>
                    </label>
                  ))
                )}
              </div>
            </div>

            {/* Single card vs Playbook of N sibling cards */}
            {mode === "create" && (
              <div className="bs-bp-card">
                <div className="bs-rail-h">
                  <span>Card structure</span>
                </div>
                <div style={{ display: "flex", flexWrap: "wrap", gap: 12 }}>
                  <label style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12 }}>
                    <input
                      type="radio"
                      name="bp-commit-mode"
                      value="single_card"
                      checked={effectiveMode === "single_card"}
                      onChange={() => setCommitMode("single_card")}
                    />
                    <span>
                      <b>Build as one card</b> ({includedLinks.length} value-chain links inside one card)
                    </span>
                  </label>
                  <label style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12 }}>
                    <input
                      type="radio"
                      name="bp-commit-mode"
                      value="playbook"
                      disabled={includedLinks.length < 2}
                      checked={effectiveMode === "playbook"}
                      onChange={() => setCommitMode("playbook")}
                    />
                    <span>
                      <b>Split into a Playbook of {includedLinks.length} sibling cards</b> (rotation sequence)
                    </span>
                  </label>
                </div>

                {effectiveMode === "playbook" && (
                  <label style={{ display: "flex", flexDirection: "column", gap: 3, maxWidth: 420 }}>
                    <span className="bs-metric-k">Playbook name</span>
                    <input
                      className="bs-input"
                      aria-label="Playbook name"
                      maxLength={LIMITS.line}
                      value={playbookName}
                      onChange={(e) => setPlaybookName(e.target.value)}
                    />
                  </label>
                )}
              </div>
            )}

            <label style={{ display: "inline-flex", alignItems: "center", gap: 8, fontSize: 12 }}>
              <input
                type="checkbox"
                checked={autoDiscover}
                onChange={(e) => setAutoDiscover(e.target.checked)}
              />
              <span>Start multi-net discovery right after saving (results land in Inbox for review)</span>
            </label>

            {/* the draft has run by now, so only the save's limits are left to say */}
            <AnchorsPastLimit
              noun="anchor tickers"
              list={typedTickers}
              draftMax={BLUEPRINT_LIMITS.saveTickers}
              saveMax={BLUEPRINT_LIMITS.saveTickers}
            />
            <AnchorsPastLimit
              noun="ETFs"
              list={etfsToSave}
              draftMax={BLUEPRINT_LIMITS.saveEtfs}
              saveMax={BLUEPRINT_LIMITS.saveEtfs}
            />

            {commit.isError && (
              <ErrorToast>Couldn&apos;t save blueprint — {errText(commit.error)}.</ErrorToast>
            )}

            <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center" }}>
              <button
                type="button"
                className="bs-btn"
                onClick={() => setStep(1)}
                disabled={commit.isPending || discoverStarting}
              >
                ← Back
              </button>
              <button
                type="button"
                className="bs-btn primary"
                disabled={commit.isPending || discoverStarting}
                onClick={handleCommit}
              >
                {commit.isPending || discoverStarting
                  ? "Saving & starting discovery…"
                  : mode === "upgrade"
                    ? "Upgrade & Start Discovery"
                    : "Create & Start Discovery"}
              </button>
              {onClose && (
                <button type="button" className="bs-btn ghost" onClick={onClose}>
                  Cancel
                </button>
              )}
            </div>
          </>
        )}
    </>
  );

  if (layout === "modal") {
    return (
      <div className="bs-modal-backdrop" role="dialog" aria-modal="true" aria-label="Thesis Blueprint Wizard">
        <div className="bs-modal">
          <div className="bs-modal-head">
            <div>
              <h2>{headingTitle}</h2>
              <div className="bs-tier-sub">{stepSubtitle}</div>
            </div>
            {onClose && (
              <button type="button" className="bs-btn ghost sm" onClick={onClose}>
                ✕ Close
              </button>
            )}
          </div>
          {wizardBody}
        </div>
      </div>
    );
  }

  return (
    <main className="bs-wizard-page" aria-label="Thesis Blueprint Wizard">
      <div className="bs-wizard-head">
        <div className="bs-wizard-head-row">
          {onClose && (
            <button type="button" className="bs-btn ghost sm" onClick={onClose}>
              ← Back
            </button>
          )}
          <div className="bs-wizard-steps" aria-label="Blueprint wizard steps">
            <span className={`bs-wizard-step${step === 1 ? " on" : " done"}`}>
              1. Narrative &amp; Seeds
            </span>
            <span className="bs-wizard-step-arrow" aria-hidden="true">
              →
            </span>
            <span className={`bs-wizard-step${step === 2 ? " on" : ""}`}>
              2. Blueprint &amp; SEC Probes
            </span>
          </div>
        </div>
        <div className="bs-wizard-title-row">
          <h1>{headingTitle}</h1>
          <div className="bs-tier-sub">{stepSubtitle}</div>
        </div>
      </div>
      <div className="bs-wizard-card">{wizardBody}</div>
    </main>
  );
}
