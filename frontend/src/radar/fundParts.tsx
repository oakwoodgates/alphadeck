import type { ReactNode } from "react";
import type { FundMatchOut, FundOut } from "../api/hooks";

// The fund launch radar's shared bits (docs/FUND_RADAR.md): the stage chips, Signal/Broad term badges,
// and one card's match line. Quiet by design (inverse loudness): no red, no badge on every row.

const STAGES = ["filed", "effective", "ticker", "listed"] as const;

const STAGE_TITLE: Record<(typeof STAGES)[number], string> = {
  filed: "a filing listed this fund as new",
  effective: "a later 485BPOS listed the fund (it went effective)",
  ticker: "SEC's fund ticker file showed a symbol (the night we first saw it)",
  listed: "Nasdaq Trader's directory lists the symbol as an ETF (the night we first saw it)",
};

/** Visually separate Signal-tier vs. Broad-tier matched terms across Radar tapes (SPAC, Funds, IPOs). */
export function TermBadges({
  signalTerms = [],
  broadTerms = [],
  truncated = false,
}: {
  signalTerms?: string[];
  broadTerms?: string[];
  truncated?: boolean;
}) {
  const hasSig = signalTerms.length > 0;
  const hasBrd = broadTerms.length > 0;
  if (!hasSig && !hasBrd && !truncated) return null;
  return (
    <span className="rm-terms rm-terms-split">
      {hasSig && (
        <span
          className="rm-group rm-sig"
          title="SIGNAL-tier terms matched (high specificity for this thesis)"
        >
          <span className="rm-lbl">signal</span>
          <span className="rm-vals">{signalTerms.join(" · ")}</span>
        </span>
      )}
      {hasBrd && (
        <span
          className="rm-group rm-brd"
          title="BROAD-tier terms matched (wider context — verify before acting)"
        >
          <span className="rm-lbl">broad</span>
          <span className="rm-vals">{broadTerms.join(" · ")}</span>
        </span>
      )}
      {truncated && <span className="rm-trunc">(doc capped before matching)</span>}
    </span>
  );
}

/** The stages a fund has reached, as quiet chips (an unreached stage renders nothing); the current one is a
 *  touch stronger. Each chip's hover carries its date. */
export function StageChips({ stage }: { stage: FundOut["stage"] }) {
  return (
    <span className="fl-stages">
      {STAGES.map((s) => {
        const d = stage[s];
        if (!d) return null;
        return (
          <span
            key={s}
            className={`fl-stage${stage.current === s ? " cur" : ""}`}
            title={`${STAGE_TITLE[s]} — ${d}`}
          >
            {s}
          </span>
        );
      })}
    </span>
  );
}

/** One card's reads of one fund: the terms that hit (Signal vs. Broad separated, plus the tier tag)
 *  and the name hits (the company ticker, its link, and the token that matched). A recommendation (#10):
 *  it changes nothing until the operator clicks an action. */
export function MatchLine({
  m,
  showCard = true,
  actions,
}: {
  m: FundMatchOut;
  showCard?: boolean;
  actions?: ReactNode;
}) {
  const sig = m.signal_terms ?? [];
  const brd = m.broad_terms ?? [];
  return (
    <div className="radar-match fl-match">
      {showCard && <span className="rm-th">{m.thesis_name}</span>}
      {m.tier && <TermBadges signalTerms={sig} broadTerms={brd} />}
      {(m.name_hits ?? []).map((h) => (
        <span
          className="fl-namehit"
          key={`${h.ticker}-${h.token}`}
          title={`the fund's name holds "${h.token}" (${h.via === "ticker" ? "the ticker" : "the company name"})`}
        >
          {h.ticker}
          {h.link ? ` · ${h.link}` : ""}
        </span>
      ))}
      {actions}
    </div>
  );
}
