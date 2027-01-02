import { describe, expect, it } from "vitest";

import {
  armedWhy,
  beforeChips,
  armedBefore,
  riskWords,
  chipOf,
  gapWords,
  cardNotes,
  changeWords,
  clocksUnchecked,
  headline,
  leadWords,
  leavings,
  leftSubline,
  longWhy,
  moveWords,
  newsHeadline,
  newsSource,
  nightSentence,
  shortWhy,
  sumWords,
  whyWords,
} from "../words";
import type { CompanyOut, EventOut, GapOut, LeadOut } from "../useFrontPage";
import { card, company, event, figures, left, night, onCard, routine, signal, telling } from "./night";

const gap = (code: GapOut["code"], over: Partial<GapOut> = {}): GapOut => ({ code, on: null, closes: null, ...over });

const lost = (thesis_id: string, over: Parameters<typeof left>[0] = {}) =>
  onCard({ thesis_id, tier: "left_armed", side: "lost", changes: ["no_longer_armed"], armed: false, left: left(over) });
const gone = (over: Parameters<typeof left>[0] = {}, told = telling("left_armed", { level: 10, level_kind: "recent_high" })): CompanyOut =>
  company("BBB", { tier: "left_armed", cards: [lost("t-grid", over)], told: [told] });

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
    // the number is the chart's own level; with none drawn the headline quotes none
    expect(headline(gone({}, telling("left_armed", { level: 5, level_kind: "recent_high", level_adjusted: true })))).toBe("BBB Works falls back below 5.00");
    expect(headline(gone({}, telling("left_armed", { level_kind: "recent_high" })))).toBe("BBB Works closes below its level");
    for (const code of ["below_level", "blocked", "off_card", "risk_stands", "stopped", "unknown"] as const)
      expect(headline(gone({ code }))).not.toMatch(/\b(sell|exit|buy)\b/i);
  });

  it("a name that armed on one card and left another is told from the side asked for", () => {
    const both = company("BOTH", { cards: [onCard(), lost("t-coal")], told: [telling("newly_armed", { event: 0 }), telling("left_armed", { level: 10 })] });
    expect(headline(both)).toBe("BOTH Works arms on 2.4× volume");
    expect(headline(both, "left_armed")).toBe("BOTH Works falls back below 10.00");
  });

  it("a name new on watch with an old fall on it is new on watch", () => {
    const e = event({ kind: "breakdown", change: "risk_new", entry: false, continuing: true });
    const c = company("WTCH", { ...routine("other_new"), events: [e], told: [telling("other_new")] });
    expect(headline(c)).toBe("WTCH Works is new on watch");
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
    expect(leftSubline(left())).toEqual({ run: "Armed 5 sessions", since: { ret: -0.06, gap: null } });
    expect(leftSubline(left({ sessions: 19, over: true, since: { ret: null, gap: gap("before_record") } }))).toEqual({
      run: "Armed over 19 sessions",
      since: null,
    });
    expect(leftSubline(left({ sessions: null })).run).toBe("How long it was armed is not on record");
  });
});

describe("why a name left", () => {
  it("states the facts beside the reason and blames neither", () => {
    const stop = left({ code: "stopped", off_since: true, reasons: [{ ...left().reasons[0], kind: "technical_breakout", effect: null }] });
    expect(shortWhy(stop)).toBe("Breakout signal stopped, since taken off the card's voting names");
    expect(longWhy(stop)).toBe("A signal it armed on stopped firing. It has since come off the card's voting names.");
    const off = left({ code: "off_card", window_ended: "2026-10-27" });
    expect(longWhy(off)).toBe("It is no longer among the card's voting names. A risk signal stands on it too: 10% under its base. Its entry window ran to Oct 27.");
    expect(shortWhy(left({ code: "unknown", reasons: [] }))).toBe("Reason not on record");
  });

  it("two cards left for different reasons are two lines; the same reason and run are one", () => {
    const two = [lost("t-grid"), lost("t-coal", { code: "stopped" })];
    expect(leavings(two).map((g) => g.left.code)).toEqual(["below_level", "stopped"]);
    expect(leavings([lost("t-grid"), lost("t-coal")])).toHaveLength(1);
    expect(leavings([lost("t-grid"), lost("t-coal", { sessions: 9 })])).toHaveLength(2);
    expect(headline(company("BBB", { tier: "left_armed", cards: two, told: [telling("left_armed")] }))).toBe("BBB Works leaves Armed on two cards");
  });
});

describe("a risk standing on a name that left", () => {
  const reason = (kind: EventOut["kind"], over: Parameters<typeof figures>[0] = {}) => ({ ...left().reasons[0], kind, label: `${kind} ${JSON.stringify(over)}`, figures: figures(over), effect: null });
  const base = reason("breakdown", { level: 10, level_kind: "recent_high", close: 9.78 });
  const average = reason("breakdown", { level: 10, level_kind: "average", average_days: 200 });
  const sale = reason("insider_sell", { usd: 2_400_000, people: 3 });
  const stands = (...reasons: (typeof base)[]) => left({ code: "risk_stands", reasons });

  it("is named by its kind and its figure, as its pill is", () => {
    expect(riskWords(base)).toBe("2.2% under its base");
    expect(riskWords(average)).toBe("below its 200-day average");
    expect(riskWords({ ...average, figures: figures({ level: 10, level_kind: "average", average_days: 200, close: 8 }) })).toBe("20% under its 200-day average");
    expect(riskWords(sale)).toBe("insiders selling $2.4M");
    expect(riskWords(reason("corporate_risk", { item: "3.02", item_words: "unregistered equity sales (dilution)" }))).toBe("8-K item 3.02 (unregistered equity sales)");
    expect(riskWords(reason("dilution_risk", { share_growth_pct: 12.4 }))).toBe("share count up 12.4%");
    expect(riskWords(reason("dilution_risk"))).toBe("dilution flagged");
    expect(riskWords(reason("technical_breakout"))).toBeNull();
  });

  it("is stated beside the leaving in the headline, the row and the record, never as the cause", () => {
    expect(headline(gone(stands(base)))).toBe("BBB Works leaves Armed, 2.2% under its base");
    expect(headline(gone(stands(base, sale)))).toBe("BBB Works leaves Armed, 2.2% under its base and insiders selling $2.4M");
    expect(headline(gone(stands(base, average, sale)))).toBe("BBB Works leaves Armed, 2.2% under its base, below its 200-day average and 1 more risk");
    expect(shortWhy(stands(base, sale))).toBe("2.2% under its base and insiders selling $2.4M");
    expect(longWhy(stands(base))).toBe("A risk signal stands on it: 2.2% under its base. The record does not call that the cause.");
  });

  it("keeps the plain sentence when the record names no risk", () => {
    expect(headline(gone(stands()))).toBe("BBB Works leaves Armed with a risk signal standing");
    expect(shortWhy(stands())).toBe("A risk signal stands");
    expect(longWhy(stands())).toBe("It has a risk signal standing.");
  });

  it("groups a lead's leavers by what the risks are", () => {
    const all = (...lefts: ReturnType<typeof stands>[]) => whyWords({ risk_stands: lefts.length }, lefts);
    expect(all(stands(base), stands(base), stands(average))).toBe("Three left with a risk signal standing: 2 under their base, 1 below its 200-day average.");
    expect(all(stands(base), stands(base))).toBe("Two left with a risk signal standing, all under their base.");
    expect(all(stands(base), stands(base, sale))).toBe("Two left with a risk signal standing: 2 under their base, 1 with insiders selling. A name can have more than one.");
    const names = ["AA", "BB"].map((t) => company(t, { tier: "left_armed", cards: [{ ...lost("t-grid"), left: stands(base) }], told: [telling("left_armed")] }));
    const lead: LeadOut = { kind: "left_armed", thesis_id: "t-grid", company_ids: names.map((c) => c.security_id), broke_out: 0, why: { risk_stands: 2 } };
    expect(leadWords(night({ lead, companies: names })).deck).toContain("Two left with a risk signal standing, all under their base.");
  });
});

describe("a name that armed with no signal of the night", () => {
  const fall = signal({ kind: "breakdown", figures: figures({ level: 10, level_kind: "recent_high", close: 9 }), on: "2026-10-27", label: "fell" });
  const armed = (over: Parameters<typeof onCard>[0]) => company("OLD", { cards: [onCard(over)], events: [] });

  it("says what it is armed on, as an earlier signal with its date", () => {
    const c = armed({ earlier: [signal({ kind: "insider", on: "2026-09-02", label: "bought" }), signal()] });
    expect(headline(c)).toBe("OLD Works arms on its Oct 14 breakout");
    expect(armedWhy(night(), c)).toBe("Armed on earlier signals: breakout Oct 14, insider buying Sep 2.");
    expect(beforeChips(armedBefore(c)!)).toEqual([
      { glyph: "clock", word: "Earlier breakout", figure: "Oct 14" },
      { glyph: "clock", word: "Earlier insider buying", figure: "Sep 2" },
    ]);
  });

  it("says a risk that lifted, and when it stood", () => {
    const c = armed({ earlier: [signal()], lifted: [fall] });
    expect(armedWhy(night(), c)).toBe("Armed on an earlier signal: breakout Oct 14. A risk on it on Oct 27 has lifted: 10% under its base.");
  });

  it("with neither, says the record does not say", () => {
    expect(headline(armed({}))).toBe("OLD Works arms");
    expect(armedWhy(night(), armed({}))).toBe("The record does not say what it armed on.");
    expect(beforeChips(armedBefore(armed({}))!)).toMatchObject([{ word: "Reason not on record" }]);
  });

  it("is silent when a signal of the night is on the card it armed on", () => {
    expect(armedWhy(night(), company("NEW", { cards: [onCard({ lifted: [fall] })] }))).toBeNull();
    // one on another card does not speak for this one
    expect(armedWhy(night(), company("ELSE", { events: [event({ thesis_ids: ["t-coal"] })] }))).not.toBeNull();
  });
});

describe("a card's own changes", () => {
  it("are all worded, a closing entry window included", () => {
    const c = card("t-grid", "Grid", { entry_window: { on: "2026-10-30", days: 1 }, exit_by: { on: "2026-10-28", days: null }, keys: [{ label: "Conviction", turned: true }] });
    expect(cardNotes(c)).toEqual(["Conviction key turned on", "Entry window: 1 day left, closes Oct 30", "Exit-by reached Oct 28"]);
    expect(cardNotes(card("t-grid", "Grid", { entry_window: { on: "2026-10-29", days: 0 } }))).toEqual(["Entry window: closes on Thursday"]);
  });

  it("names the cards whose clocks were not looked at", () => {
    const d = night({ cards: [card("t-new", "Fresh", { new: true }), card("t-grid", "Grid")], unreadable: [{ thesis_id: "t-x", thesis_name: "Lost" }] });
    expect(clocksUnchecked(d)).toEqual(["Fresh", "Lost"]);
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

  it("a span longer than the record is not a first night, and not a quiet one", () => {
    const d = night({
      baseline: "2026-09-20",
      since: "7d",
      counts: { ...night().counts, armed_before: null },
      cards: [card("t-grid", "Grid", { new: true, state_before: null, armed_before: null })],
    });
    expect(nightSentence(d, false).rest).toBe(". No card could be compared with Sep 20.");
    expect(leadWords(d)).toEqual({ title: "Nothing to compare with", deck: "No card could be compared with Sep 20: 1 card had no recorded call by then." });
  });

  it("with no lead the words follow the counts", () => {
    const still = { ...night().counts, newly_armed: 0, left_armed: 0, cards_into_armed: 0, cards_out_of_armed: 0 };
    const words = (over: Parameters<typeof night>[0]) => leadWords(night({ counts: still, ...over }));
    expect(words({ lines: 0 })).toEqual({ title: "A quiet night", deck: "No card that was compared changed." });
    expect(words({ lines: 1, cards: [card("t-new", "Fresh", { new: true })], counts: { ...still, entered: 2, entered_on_new_cards: 2 } })).toEqual({
      title: "One new card",
      deck: "One new card came in, bringing 2 companies into Armed. No name armed or left Armed on a card that was compared.",
    });
    expect(words({ lines: 1, counts: { ...still, cards_out_of_armed: 1 } }).deck).toBe(
      "No name armed or left Armed on any card. No cards moved into Armed and one moved out.",
    );
    expect(words({ lines: 1, companies: [company("F", routine("news"))] })).toEqual({
      title: "No name arms or leaves",
      deck: "No name armed or left Armed on any card. 1 company changed in other ways.",
    });
  });

  it("one company leading as a leaver is told from that side, and as one company", () => {
    const both = company("BOTH", { cards: [onCard({ thesis_id: "t-coal" }), lost("t-grid")], told: [telling("newly_armed", { event: 0 }), telling("left_armed", { level: 10 })] });
    const lead: LeadOut = { kind: "left_armed", thesis_id: null, company_ids: ["s-BOTH"], broke_out: 0, why: { below_level: 1 } };
    expect(leadWords(night({ lead, companies: [both] }))).toEqual({
      title: "BOTH Works falls back below 10.00",
      deck: "No longer armed on Grid parts. It closed below the level its entry depends on.",
    });
    const two = company("TWO", { tier: "left_armed", cards: [lost("t-grid"), lost("t-coal", { code: "stopped" })], told: [telling("left_armed")] });
    expect(leadWords(night({ lead: { ...lead, company_ids: ["s-TWO"] }, companies: [two] })).deck).toBe(
      "No longer armed on Grid parts, Coal tar. Grid parts: It closed below the level its entry depends on. Coal tar: A signal it armed on stopped firing.",
    );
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
  });

  it("a routine name has a headline of its own", () => {
    const e = event({ kind: "breakdown", change: "risk_new", entry: false, continuing: true, figures: figures({ level: 10, level_kind: "recent_high", close: 9 }) });
    expect(headline(company("DDD", { ...routine("still_below", { side: "lost" }), events: [e], told: [telling("still_below", { event: 0, level: 10, level_kind: "recent_high" })] }))).toBe("DDD Works stays below 10.00");
    expect(changeWords(e, "2026-10-21")).toBe("on the card on Oct 21 too");
    expect(chipOf(e)).toMatchObject({ word: "Still below", figure: "10% under" });
  });
});
