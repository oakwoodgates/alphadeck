import type { ScoreboardEpisodeOut, ScoreboardThesisOut } from "../../../api/hooks";

// Made-up names only: the repo is public.

export function ep(over: Partial<ScoreboardEpisodeOut> = {}): ScoreboardEpisodeOut {
  return {
    thesis_id: "t1",
    security_id: "s-aaa",
    ticker: "AAA",
    arm_date: "2026-03-02",
    exit_date: "2026-04-10",
    status: "closed",
    matured: true,
    censored_start: false,
    ingest_flagged: false,
    insufficient_prices: false,
    entry_close: 100,
    forward_return: 0.1,
    path: [100, 104, 108, 110],
    ...over,
  } as ScoreboardEpisodeOut;
}

export function thesis(id: string, name: string, episodes: ScoreboardEpisodeOut[], archived = false): ScoreboardThesisOut {
  return {
    thesis_id: id,
    name,
    archived,
    basket_size: episodes.length,
    episodes: episodes.map((e) => ({ ...e, thesis_id: id })),
    operator_spans: [],
  } as unknown as ScoreboardThesisOut;
}
