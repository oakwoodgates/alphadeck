import type {
  OperatorSpanOut,
  ScoreboardEpisodeOut,
  ScoreboardResponse,
  ScoreboardThesisOut,
} from "../../../api/hooks";

// Made-up names only (the repo is public).
export const ASOF = "2026-11-20";

export function operator(over: Record<string, unknown> = {}): ScoreboardEpisodeOut["operator"] {
  return {
    action: "took",
    decision_id: "d1",
    decision_date: "2026-11-05",
    reason: null,
    thesis_level: false,
    entry_price: 10,
    entry_inferred: false,
    exit_price: null,
    exit_inferred: false,
    exit_date: null,
    running: true,
    operator_return: 0.05,
    ...over,
  } as ScoreboardEpisodeOut["operator"];
}

export function ep(over: Partial<ScoreboardEpisodeOut> = {}): ScoreboardEpisodeOut {
  return {
    thesis_id: "t1",
    security_id: "s1",
    ticker: "ACME",
    arm_date: "2026-11-01",
    dearm_date: null,
    arm_until: "2026-11-30",
    exit_date: "2026-11-19",
    status: "open",
    matured: false,
    censored_start: false,
    ingest_flagged: false,
    insufficient_prices: false,
    forward_return: 0.02,
    operator: null,
    ...over,
  } as ScoreboardEpisodeOut;
}

export function span(over: Partial<OperatorSpanOut> = {}): OperatorSpanOut {
  return {
    take_id: "sp1",
    take_date: "2026-10-20",
    ticker: "SPAN",
    thesis_level: false,
    call_state_at_take: "Warming",
    call_verdict_at_take: null,
    override: true,
    running: true,
    entry_inferred: false,
    exit_inferred: false,
    operator_return: 0.1,
    reason: "span reason",
    ...over,
  } as OperatorSpanOut;
}

export function thesis(
  over: Partial<ScoreboardThesisOut> & { episodes?: ScoreboardEpisodeOut[]; operator_spans?: OperatorSpanOut[] } = {},
): ScoreboardThesisOut {
  return { thesis_id: "t1", name: "Test Thesis", episodes: [], operator_spans: [], ...over } as ScoreboardThesisOut;
}

export function response(theses: ScoreboardThesisOut[], n_voided = 0): ScoreboardResponse {
  return {
    asof: ASOF,
    summary: { n_voided },
    theses,
    edition: { number: 0 },
  } as unknown as ScoreboardResponse;
}

/** One of every kind of row. */
export function fullRecord(): ScoreboardResponse {
  return response(
    [
      thesis({
        thesis_id: "t1",
        name: "Test Thesis",
        episodes: [
          ep({ security_id: "n1", ticker: "LATE", arm_until: "2026-12-10" }),
          ep({ security_id: "n2", ticker: "SOON", arm_until: "2026-11-25" }),
          ep({
            security_id: "h1",
            ticker: "HOLD",
            operator: operator({ reason: "held reason" }),
          }),
          ep({
            security_id: "p1",
            ticker: "PASS",
            status: "closed",
            matured: true,
            operator: operator({ action: "passed", running: false, operator_return: null }),
          }),
          ep({
            security_id: "c1",
            ticker: "DONE",
            status: "closed",
            matured: true,
            dearm_date: "2026-11-03",
            operator: operator({ running: false, exit_price: 11, exit_inferred: true, operator_return: 0.1 }),
          }),
          ep({ security_id: "u1", ticker: "NONE", status: "closed", matured: true }),
        ],
        operator_spans: [span()],
      }),
      thesis({
        thesis_id: "t2",
        name: "Other Thesis",
        decision_anomaly: "two takes overlap",
      }),
    ],
    3,
  );
}
