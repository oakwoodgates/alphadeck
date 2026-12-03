import type {
  OperatorSpanOut,
  ScoreboardEpisodeOut,
  ScoreboardResponse,
} from "../../api/hooks";
import { episodeMatches, spanMatches } from "../../scoreboard/filters";
import { returnLabel } from "../../scoreboard/rows";
import { noForwardBar } from "../../scoreboard/scorecard";

// Pure view logic for Your Calls (docs/dashboards/your-calls.md). The meanings are the Scoreboard's own
// (`needs_answer` and `in_position` come from scoreboard/filters.ts); this file only arranges them into four
// sections, side by side with the record. Nothing here computes a delta, a hit rate or any aggregate, and no
// order reads conviction, grade or setup strength (invariant 4).

export type SectionId = "needs" | "holding" | "passed" | "closed";

export const SECTIONS: readonly { id: SectionId; label: string; fold: boolean }[] = [
  { id: "needs", label: "Needs an answer", fold: false },
  { id: "holding", label: "Holding", fold: false },
  { id: "passed", label: "Passed", fold: true },
  { id: "closed", label: "Closed out", fold: true },
];

export type Phase = "live" | "holding" | "cooling" | "final";

/** The phase rule, in the shared precedence: Live = armed at the record edge (even if matured), then Holding =
 *  a running take on a closed episode, then Cooling = closed and not matured, then Final = matured and closed.
 *  A live episode the user holds reads "live" here (its row sits in the Holding section anyway). Not scored is
 *  a mark, not a phase. */
export function phaseOf(e: ScoreboardEpisodeOut): Phase {
  if (e.status === "open") return "live";
  if (e.operator?.action === "took" && e.operator.running) return "holding";
  return e.matured ? "final" : "cooling";
}

export function notScored(e: ScoreboardEpisodeOut): boolean {
  return e.censored_start || e.ingest_flagged;
}

export type CallRow = {
  key: string;
  section: SectionId;
  kind: "episode" | "span";
  thesisId: string;
  thesisName: string;
  ticker: string | null;
  thesisLevel: boolean;
  /** the arm date (episodes) or the take date (spans) */
  armDate: string;
  armUntil: string | null;
  decisionDate: string | null;
  action: "took" | "passed" | null;
  /** the record's return over its window; null with no forward bar, and for a span */
  recordReturn: number | null;
  recordNote: string;
  phase: Phase | null;
  notScored: boolean;
  yourReturn: number | null;
  inferred: boolean;
  stance: string | null;
  override: boolean;
  reason: string | null;
  episode: ScoreboardEpisodeOut | null;
};

/** Where an episode take sits against the arm: an exact date rule, not a reading of the call. */
export function takeStance(e: ScoreboardEpisodeOut): string | null {
  const op = e.operator;
  if (!op || op.action !== "took") return null;
  return e.dearm_date == null || op.decision_date < e.dearm_date ? "while armed" : "after de-arm";
}

function episodeRow(
  thesisId: string,
  thesisName: string,
  e: ScoreboardEpisodeOut,
  section: SectionId,
): CallRow {
  const op = e.operator;
  return {
    key: `e|${thesisId}|${e.security_id}|${e.arm_date}`,
    section,
    kind: "episode",
    thesisId,
    thesisName,
    ticker: e.ticker ?? null,
    thesisLevel: Boolean(op?.thesis_level),
    armDate: e.arm_date,
    armUntil: e.arm_until ?? null,
    decisionDate: op?.decision_date ?? null,
    action: op?.action ?? null,
    recordReturn: noForwardBar(e) ? null : (e.forward_return ?? null),
    recordNote: returnLabel(e),
    phase: phaseOf(e),
    notScored: notScored(e),
    yourReturn: op?.action === "took" ? (op.operator_return ?? null) : null,
    inferred: Boolean(op && (op.entry_inferred || op.exit_inferred)),
    stance: takeStance(e),
    override: false,
    reason: op?.reason ?? null,
    episode: e,
  };
}

function spanRow(thesisId: string, thesisName: string, s: OperatorSpanOut, section: SectionId): CallRow {
  return {
    key: `s|${s.take_id}`,
    section,
    kind: "span",
    thesisId,
    thesisName,
    ticker: s.ticker ?? null,
    thesisLevel: s.thesis_level,
    armDate: s.take_date,
    armUntil: null,
    decisionDate: s.take_date,
    action: "took",
    recordReturn: null,
    recordNote: "off the record",
    phase: null,
    notScored: false,
    yourReturn: s.operator_return ?? null,
    inferred: s.entry_inferred || s.exit_inferred,
    stance: `platform said ${s.call_verdict_at_take ?? s.call_state_at_take ?? "—"}`,
    override: s.override,
    reason: s.reason ?? null,
    episode: null,
  };
}

export type Anomaly = { thesisId: string; thesisName: string; text: string };

export type YourCallsView = {
  rows: Record<SectionId, CallRow[]>;
  /** closed arms with no decision logged: not a row on this page, counted so none vanishes */
  undecidedClosed: number;
  total: number;
  voided: number;
  anomalies: Anomaly[];
};

const cmp = (a: string, b: string) => (a < b ? -1 : a > b ? 1 : 0);

/** Needs an answer: soonest-closing entry window first (arm_until ascending, none last), then the later arm
 *  first, then the ticker. Every other section: the later decision first. A neutral order, never a ranking. */
export function sortRows(section: SectionId, rows: readonly CallRow[]): CallRow[] {
  const out = [...rows];
  if (section === "needs") {
    out.sort((a, b) => {
      if (a.armUntil !== b.armUntil) {
        if (a.armUntil == null) return 1;
        if (b.armUntil == null) return -1;
        return cmp(a.armUntil, b.armUntil);
      }
      return cmp(b.armDate, a.armDate) || cmp(a.ticker ?? "", b.ticker ?? "");
    });
  } else {
    out.sort(
      (a, b) => cmp(b.decisionDate ?? "", a.decisionDate ?? "") || cmp(a.ticker ?? "", b.ticker ?? ""),
    );
  }
  return out;
}

export function buildView(data: ScoreboardResponse): YourCallsView {
  const rows: Record<SectionId, CallRow[]> = { needs: [], holding: [], passed: [], closed: [] };
  let undecidedClosed = 0;
  const anomalies: Anomaly[] = [];
  for (const t of data.theses) {
    if (t.decision_anomaly) {
      anomalies.push({ thesisId: t.thesis_id, thesisName: t.name, text: t.decision_anomaly });
    }
    for (const e of t.episodes) {
      let section: SectionId | null = null;
      if (episodeMatches("in_position", e)) section = "holding";
      else if (episodeMatches("needs_answer", e)) section = "needs";
      else if (e.operator?.action === "passed") section = "passed";
      else if (e.operator?.action === "took") section = "closed";
      if (section === null) undecidedClosed += 1;
      else rows[section].push(episodeRow(t.thesis_id, t.name, e, section));
    }
    for (const s of t.operator_spans) {
      const section: SectionId = spanMatches("in_position", s) ? "holding" : "closed";
      rows[section].push(spanRow(t.thesis_id, t.name, s, section));
    }
  }
  for (const s of SECTIONS) rows[s.id] = sortRows(s.id, rows[s.id]);
  const total =
    rows.needs.length + rows.holding.length + rows.passed.length + rows.closed.length + undecidedClosed;
  return { rows, undecidedClosed, total, voided: data.summary.n_voided, anomalies };
}
