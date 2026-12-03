import type { Episode, Thesis } from "../lanes";

// Made-up names only (the repo is public): theses "Alpha Set" and "Beta Set", tickers AAA to HHH.
export const ASOF = "2026-12-01";

export function ep(over: Partial<Episode> = {}): Episode {
  return {
    thesis_id: "t-alpha",
    security_id: "sec-aaa",
    ticker: "AAA",
    is_headline: true,
    theme_armed: true,
    arm_date: "2026-11-20",
    dearm_date: null,
    close_reason: "window_end",
    status: "open",
    matured: false,
    censored_start: false,
    freeze_era: false,
    ingest_flagged: false,
    arm_until: "2026-12-10",
    exit_by: "2027-01-15",
    forward_return: 0.034,
    insufficient_prices: false,
    tape_behind_market: false,
    triggers_at_arm: [],
    risk_events: [],
    transitions: [],
    operator: null,
    ...over,
  } as unknown as Episode;
}

export function thesis(id: string, name: string, episodes: Episode[], archived = false): Thesis {
  return { thesis_id: id, name, basket_size: 3, archived, episodes, operator_spans: [] } as unknown as Thesis;
}

export const took = (running: boolean) =>
  ({ action: "took", decision_id: "d1", decision_date: "2026-11-21", running, entry_inferred: false, exit_inferred: false, thesis_level: false, operator_return: 0.02 }) as Episode["operator"];

/** One episode per lane and edge case, made up. */
export function sample(): Thesis[] {
  return [
    thesis("t-alpha", "Alpha Set", [
      ep({ ticker: "LATE", security_id: "s1", arm_until: "2026-12-20" }),
      ep({ ticker: "SOON", security_id: "s2", arm_until: "2026-12-03" }),
      ep({ ticker: "OVER", security_id: "s3", arm_until: "2026-11-28", matured: true }),
      ep({ ticker: "HELD", security_id: "s4", status: "closed", matured: true, operator: took(true), arm_until: "2026-11-25", dearm_date: "2026-11-26", close_reason: "arm_until_lapsed" }),
      ep({ ticker: "COOL", security_id: "s5", status: "closed", close_reason: "arm_until_lapsed", arm_until: "2026-11-25", exit_by: "2026-12-20" }),
      ep({ ticker: "DONE", security_id: "s6", status: "closed", matured: true, close_reason: "conviction_aged_out", exit_by: "2026-11-10" }),
      ep({ ticker: "CENS", security_id: "s7", status: "closed", matured: true, censored_start: true, exit_by: "2026-11-05" }),
    ]),
    thesis(
      "t-beta",
      "Beta Set",
      [
        ep({ thesis_id: "t-beta", ticker: "BETA", security_id: "s8", status: "closed", matured: true, exit_by: "2026-11-12" }),
        ep({ thesis_id: "t-beta", ticker: "INGE", security_id: "s9", status: "closed", ingest_flagged: true, exit_by: "2026-12-30" }),
      ],
      true,
    ),
  ];
}
