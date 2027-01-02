import type { CardOut, CompanyOut, EventOut, FiguresOut, FrontPageOut, LeftOut, OnCardOut, SignalOut, TellingOut, Tier } from "../useFrontPage";

// Builders for a Front Page payload, every company and card invented.

const NO_FIGURES: FiguresOut = {
  level: null,
  level_kind: null,
  average_days: null,
  close: null,
  median: null,
  form: null,
  ret: null,
  volume: null,
  volume_backed: null,
  usd: null,
  people: null,
  senior: null,
  pct_of_class: null,
  filer: null,
  item: null,
  item_words: null,
  growth: null,
  prior_growth: null,
  share_growth_pct: null,
  quarters: null,
  principal_usd: null,
};

export const figures = (over: Partial<FiguresOut> = {}): FiguresOut => ({ ...NO_FIGURES, ...over });

export const event = (over: Partial<EventOut> = {}): EventOut => ({
  change: "trigger_new",
  kind: "technical_breakout",
  on: "2026-10-28",
  previous_on: null,
  label: "8-day breakout: closed 12 above the 8-day high 11",
  entry: true,
  news: false,
  continuing: false,
  figures: figures({ level: 11, level_kind: "recent_high", close: 12, volume: 2.4, volume_backed: true }),
  sources: [{ source: "price bars", ref: "", url: null }],
  thesis_ids: ["t-grid"],
  ...over,
});

export const left = (over: Partial<LeftOut> = {}): LeftOut => ({
  code: "below_level",
  left_on: "2026-10-28",
  off_since: false,
  window_ended: null,
  reasons: [
    { kind: "breakdown", label: "Closed 9 below its base 10", figures: figures({ level: 10, level_kind: "recent_high", close: 9 }), sources: [], effect: "de_armed", on: "2026-10-28" },
  ],
  armed_on: "2026-10-21",
  sessions: 5,
  over: false,
  since: { ret: -0.06, gap: null },
  ...over,
});

export const onCard = (over: Partial<OnCardOut> = {}): OnCardOut => ({
  thesis_id: "t-grid",
  changes: ["armed"],
  armed: true,
  tier: "newly_armed",
  side: "gained",
  left: null,
  earlier: [],
  lifted: [],
  ...over,
});

/** A signal the card holds that is not a line of the night. */
export const signal = (over: Partial<SignalOut> = {}): SignalOut => ({
  kind: "technical_breakout",
  label: "8-day breakout: closed 11.2 above the 8-day high 11",
  figures: figures({ level: 11, level_kind: "recent_high", close: 11.2 }),
  sources: [{ source: "price bars", ref: "", url: null }],
  on: "2026-10-14",
  ...over,
});

export const telling = (tier: Tier, over: Partial<TellingOut> = {}): TellingOut => ({
  tier,
  event: null,
  level: null,
  level_kind: null,
  average_days: null,
  level_adjusted: false,
  level_gap: null,
  ...over,
});

// one telling per tier on any card, as the server sends them; a test that reads one passes its own
const tellings = (cards: OnCardOut[], events: EventOut[], own: Tier): TellingOut[] =>
  [...new Set([own, ...cards.map((k) => k.tier)])].map((t) => telling(t, { event: t === "left_armed" || events.length === 0 ? null : 0 }));

export const company = (ticker: string | null, over: Partial<CompanyOut> = {}): CompanyOut => ({
  security_id: `s-${ticker ?? "none"}`,
  ticker,
  name: ticker ? `${ticker} Works` : null,
  registered_name: ticker ? `${ticker} WORKS, INC.` : null,
  tier: "newly_armed",
  move: { ret: 0.091, gap: null },
  chart: { closes: [10, 10.5, 11, 12], first: "2026-10-23", last: "2026-10-28", ends_early: false, gap: null },
  cards: [onCard()],
  also_armed_on: [],
  events: [event()],
  told: tellings(over.cards ?? [onCard()], over.events ?? [event()], over.tier ?? "newly_armed"),
  ...over,
});

export const card = (id: string, name: string, over: Partial<CardOut> = {}): CardOut => ({
  thesis_id: id,
  name,
  short_name: name.split(":")[0],
  state: "armed",
  state_before: "armed",
  armed: 2,
  armed_before: 1,
  new: false,
  not_compared: false,
  reconstructed: false,
  keys: [],
  entry_window: null,
  exit_by: null,
  lines: 1,
  ...over,
});

/** A card's place in a tier that is not about arming. */
export const routine = (tier: CompanyOut["tier"], over: Partial<OnCardOut> = {}): Partial<CompanyOut> => ({
  tier,
  cards: [onCard({ tier, changes: [], armed: false, side: "gained", ...over })],
});

export const night = (over: Partial<FrontPageOut> = {}): FrontPageOut => ({
  asof: "2026-10-28",
  since: "last_night",
  since_date: null,
  first_recorded: "2026-10-01",
  not_yet_created: 0,
  latest: "2026-10-28",
  baseline: "2026-10-27",
  session: "2026-10-28",
  opens_on: "2026-10-29",
  live_cards: 3,
  cards_with_change: 1,
  lines: 2,
  unrecorded: [],
  unreadable: [],
  baseline_unreadable: [],
  counts: {
    armed: 7,
    armed_before: 6,
    entered: 2,
    entered_on_new_cards: 0,
    left: 1,
    newly_armed: 2,
    newly_armed_already: 0,
    left_armed: 1,
    left_still_armed: 0,
    cards_into_armed: 1,
    cards_out_of_armed: 0,
    tiers: {},
  },
  nights: [
    { night: "2026-10-27", armed: 6, cards: 2 },
    { night: "2026-10-28", armed: 7, cards: 3 },
  ],
  lead: null,
  news: [],
  cards: [card("t-grid", "Grid parts: small"), card("t-coal", "Coal tar", { lines: 0 })],
  companies: [],
  cache: "hit",
  compute_ms: 1,
  ...over,
});
