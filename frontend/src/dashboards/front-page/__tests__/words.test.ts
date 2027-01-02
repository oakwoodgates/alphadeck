import { describe, expect, it } from "vitest";

import {
  chipOf,
  gapWords,
  headline,
  leadWords,
  leftSubline,
  moveWords,
  newsHeadline,
  newsSource,
  nightSentence,
  sumWords,
  whyWords,
} from "../words";
import type { CompanyOut, EventOut, GapOut, LeadOut } from "../useFrontPage";
import { card, company, event, figures, left, night, onCard, routine } from "./night";

const gap = (code: GapOut["code"], over: Partial<GapOut> = {}): GapOut => ({ code, on: null, closes: null, ...over });

const gone = (over: Parameters<typeof left>[0] = {}): CompanyOut =>
  company("BBB", { tier: "left_armed", cards: [onCard({ tier: "left_armed", side: "lost", changes: ["no_longer_armed"], armed: false, left: left(over) })] });

describe("what stands in for a reading that is not shown", () => {
  it("is words a trader reads, never the flag's own name", () => {
    const said: [GapOut, string][] = [
      [gap("no_price_since", { on: "2026-12-12" }), "no price since Dec 12"],
      [gap("split_unconfirmed"), "split not adjusted yet"],
      [gap("split_unsettled"), "split under review"],
      [gap("few_closes", { closes: 1 }), "only 1 close so far"],
      [gap("read_failed"), "prices could not be read"],
    ];
    for (const [g, words] of said) expect(gapWords(g)).toBe(words);
    expect(moveWords({ ret: null, gap: gap("split_unconfirmed") })).toBe("split not adjusted yet");
    expect(moveWords({ ret: -0.042, gap: null })).toBe("−4.2%");
  });
});

describe("headlines", () => {
  it("a newly armed name says what it armed on, and only what the record shows", () => {
    const on = (over: Parameters<typeof figures>[0]) => headline(company("AAA", { events: [event({ figures: figures(over) })] }));
    expect(on({ level_kind: "high_52w" })).toBe("AAA Works arms at a 52-week high");
    expect(on({ level_kind: "recent_high", volume: 5.2, volume_backed: true })).toBe("AAA Works arms on 5.2× volume");
    expect(on({ level_kind: "recent_high", volume: 1.1, volume_backed: false })).toBe("AAA Works arms on price, volume light");
    expect(on({ level_kind: "recent_high" })).toBe("AAA Works arms on a breakout");
    expect(headline(company("AAA", { events: [] }))).toBe("AAA Works arms");
  });

  it("a name that left says why, in neutral words, and says nothing when the record does not", () => {
    expect(headline(gone())).toBe("BBB Works falls back below 10.00");
    expect(headline(gone({ code: "stopped", reasons: [] }))).toBe("BBB Works' signal stops firing");
    expect(headline(gone({ code: "unknown", reasons: [] }))).toBe("BBB Works leaves Armed");
    for (const code of ["below_level", "blocked", "off_card", "risk_stands", "stopped", "unknown"] as const)
      expect(headline(gone({ code }))).not.toMatch(/\b(sell|exit|buy)\b/i);
  });

  it("a company with no name or ticker on file still gets its story", () => {
    expect(headline(company(null, { events: [] }))).toBe("A company with no name on file arms");
    expect(headline(company("CCC", { name: null, events: [] }))).toBe("CCC arms");
  });
});

describe("filings", () => {
  const news = (kind: EventOut["kind"], over: Parameters<typeof figures>[0], label = "the record's sentence") =>
    event({ kind, label, news: true, figures: figures(over) });

  it("carry the parsed figures", () => {
    const buy = news("insider", { usd: 2_400_000, people: 2, senior: true });
    expect(newsHeadline("Acme", buy)).toBe("Two insiders buy $2.4M of Acme");
    expect(newsSource(buy)).toBe("Form 4, senior officer among them");
    expect(chipOf(buy)).toMatchObject({ word: "Insider buy", figure: "$2.4M, 2 people" });
    expect(newsHeadline("Acme", news("activist_stake", { filer: "North Fund", pct_of_class: 6.1 }))).toBe("North Fund discloses 6.1% of Acme");
    expect(newsHeadline("Acme", news("insider_sell", { usd: 900_000, people: 1 }))).toBe("An insider sells $900K of Acme");
  });

  it("fall back to the record's sentence when no figure was kept", () => {
    const bare = news("insider", {});
    expect(newsHeadline("Acme", bare)).toBe("Insider buying reported in Acme");
    expect(newsSource(bare)).toBe("the record's sentence");
    expect(chipOf(bare).figure).toBeNull();
  });
});

describe("the run a name had", () => {
  it("is a floor when it reaches the start of the record, and then gives no return", () => {
    expect(leftSubline(left())).toEqual({ run: "After 5 sessions armed", since: { ret: -0.06, gap: null } });
    expect(leftSubline(left({ sessions: 19, over: true, since: { ret: null, gap: gap("before_record") } }))).toEqual({
      run: "Armed for over 19 sessions",
      since: null,
    });
    expect(leftSubline(left({ sessions: null })).run).toBe("How long it was armed is not on the record");
  });
});

describe("the night in words", () => {
  it("says the change, the cards and how the counts add up", () => {
    const d = night();
    expect(nightSentence(d, true)).toEqual({ armed: "7 companies are armed", rest: ", up from 6. One card moved into Armed and none moved out." });
    expect(nightSentence(d, false).rest).toContain("up from 6 on Oct 27");
    expect(sumWords(d)).toBe("6 armed before, 2 came in, 1 went out, 7 now. Newly armed on a card: 2. Left Armed on a card: 1.");
  });

  it("a first night has nothing to compare", () => {
    const first = night({ baseline: null, counts: { ...night().counts, armed_before: null } });
    expect(nightSentence(first, true).rest).toBe(". There is no earlier recorded night to compare with.");
    expect(sumWords(first)).toBeNull();
    expect(leadWords(first).title).toBe("The first recorded night");
  });

  it("the lead names its card, and every reason the leavers had", () => {
    const lead: LeadOut = { kind: "newly_armed", thesis_id: "t-grid", company_ids: ["s-AAA", "s-CCC"], broke_out: 2, why: {} };
    const d = night({ lead, companies: [company("AAA"), company("CCC")], cards: [card("t-grid", "Grid parts: small", { armed: 3, armed_before: 1 })] });
    expect(leadWords(d)).toEqual({
      title: "Two names arm in Grid parts",
      deck: "Every one closed above a recent high. The card now has 3 armed names, from 1.",
    });
    expect(whyWords({ below_level: 2, unknown: 1 })).toBe(
      "Two closed below the level their entries depend on. For one the record does not say why.",
    );
    expect(leadWords(night())).toEqual({ title: "A quiet night", deck: "Nothing entered or left Armed." });
  });

  it("a routine name has a headline of its own", () => {
    const e = event({ kind: "breakdown", change: "risk_new", entry: false, continuing: true, figures: figures({ level: 10, level_kind: "recent_high", close: 9 }) });
    expect(headline(company("DDD", { ...routine("still_below", { side: "lost" }), events: [e] }))).toBe("DDD Works stays below 10.00");
    expect(chipOf(e)).toMatchObject({ word: "Still below", figure: "10% under" });
  });
});
