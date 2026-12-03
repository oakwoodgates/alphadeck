import type { OperatorSpanOut, ScoreboardEpisodeOut, ScoreboardResponse, ScoreboardThesisOut } from "../useRecordWeek";

// Made-up names only (the repo is public). Partial rows cast to the wire type: only the fields the page reads.
export const ASOF = "2026-12-03";

export const ep = (over: Partial<ScoreboardEpisodeOut> = {}): ScoreboardEpisodeOut =>
  ({
    thesis_id: "t-one",
    security_id: "s-aaa",
    ticker: "AAA",
    arm_date: "2026-10-01",
    dearm_date: null,
    close_reason: "window_end",
    dearm_detail: null,
    status: "open",
    matured: false,
    censored_start: false,
    ingest_flagged: false,
    insufficient_prices: false,
    exit_by: null,
    arm_until: null,
    exit_date: "2026-12-03",
    forward_return: 0.05,
    operator: null,
    ...over,
  }) as ScoreboardEpisodeOut;

export const span = (over: Partial<OperatorSpanOut> = {}): OperatorSpanOut =>
  ({
    take_id: "tk-1",
    take_date: "2026-12-01",
    security_id: "s-zzz",
    ticker: "ZZZ",
    thesis_level: false,
    close_date: null,
    running: true,
    operator_return: 0.02,
    ...over,
  }) as OperatorSpanOut;

export const thesis = (
  over: Partial<ScoreboardThesisOut> & { episodes?: ScoreboardEpisodeOut[]; operator_spans?: OperatorSpanOut[] } = {},
): ScoreboardThesisOut =>
  ({ thesis_id: "t-one", name: "Test Card", archived: false, episodes: [], operator_spans: [], ...over }) as ScoreboardThesisOut;

export const payload = (theses: ScoreboardThesisOut[]): ScoreboardResponse =>
  ({ asof: ASOF, theses, edition: { number: 0, label: "record" } }) as unknown as ScoreboardResponse;
