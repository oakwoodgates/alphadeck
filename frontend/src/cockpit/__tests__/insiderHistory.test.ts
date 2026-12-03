import { describe, expect, it } from "vitest";

import type {
  DataFlagOut,
  DataFlagsResponse,
  InsiderBuyOut,
  InsiderSellOut,
  MemberDataFlagsOut,
  TriggerRefOut,
} from "../../api/hooks";
import {
  buildMemberOverlayEvents,
  eventSetAside,
  mixedHistoryLine,
  overlayTooltip,
  withInsiderHistory,
} from "../../scoreboard/overlay";
import {
  beforeCutoff,
  insiderHistoryByTicker,
  insiderHistoryCutoff,
  MIXED_HISTORY_TAG,
  mixedHistoryTitle,
  triggerReadsMixedHistory,
} from "../dataFlags";

// The steward's insider history flag on the FE: the data flag's `until` is the cutoff; every insider buy and sale
// and every Form 4-sourced trigger dated before it is labeled (and the chips grayed), and nothing on or after it
// changes (WB#2, WB#3). A generic fixture: ticker ZZTRA, cutoff 2025-06-01.

const CUTOFF = "2025-06-01";

function flag(over: Partial<DataFlagOut> = {}): DataFlagOut {
  return {
    kind: "insider_history_mixed",
    label: "insider history mixes other securities",
    level: "in_doubt",
    affects: ["insider"],
    columns: [],
    dates: [],
    since: null,
    until: CUTOFF,
    reason: "Insider rows dated before 2025-06-01 may include trades in other securities of the same issuer.",
    clears: "The steward's Undo on Admin clears it.",
    ...over,
  } as unknown as DataFlagOut;
}

function member(flags: DataFlagOut[], ticker = "ZZTRA"): MemberDataFlagsOut {
  return { security_id: "s1", ticker, flags, marked: false, splits: [] } as unknown as MemberDataFlagsOut;
}

const form4 = { source: "form4", ref: "0001990001-25-000001", url: null, detail: [] };

function trig(event_date: string, sources: unknown[] = [form4]): TriggerRefOut {
  return {
    label: "Director bought",
    kind: "insider",
    grade: "core",
    ticker: "ZZTRA",
    event_date,
    sources,
  } as unknown as TriggerRefOut;
}

function buy(d: string): InsiderBuyOut {
  return {
    d,
    insider_name: "Jane Roe",
    insider_role: "Director",
    shares: 1000,
    usd: 10000,
    aff_10b5_1: false,
    disclosed: d,
    ingested: d,
    character: "open_market",
  } as InsiderBuyOut;
}

function sell(d: string): InsiderSellOut {
  return {
    d,
    insider_name: "Jane Roe",
    insider_role: "Director",
    shares: 500,
    usd: 6000,
    aff_10b5_1: null,
    disclosed: d,
    ingested: d,
    character: "kept",
  } as InsiderSellOut;
}

const BARS = ["2025-03-03", "2025-03-10", "2025-05-12", "2025-06-02", "2025-09-10", "2025-10-01"].map((d) => ({
  d,
  close: 10,
}));

describe("the dataFlags helpers", () => {
  it("reads the cutoff from the kind's until, and null without the flag", () => {
    expect(insiderHistoryCutoff(member([flag()]))).toBe(CUTOFF);
    expect(insiderHistoryCutoff(member([flag({ kind: "price_feed_stopped" })]))).toBeNull();
    expect(insiderHistoryCutoff(null)).toBeNull();
  });

  it("maps each flagged member's ticker to its cutoff", () => {
    const resp = { members: [member([flag()]), member([], "PLAIN")] } as unknown as DataFlagsResponse;
    expect([...insiderHistoryByTicker(resp)]).toEqual([["ZZTRA", CUTOFF]]);
    expect(insiderHistoryByTicker(undefined).size).toBe(0);
  });

  it("is before the cutoff only strictly before it, and never for an undated row", () => {
    expect(beforeCutoff("2025-05-31", CUTOFF)).toBe(true);
    expect(beforeCutoff(CUTOFF, CUTOFF)).toBe(false);
    expect(beforeCutoff(null, CUTOFF)).toBe(false);
    expect(beforeCutoff("2025-05-31", null)).toBe(false);
  });

  it("marks a trigger only when it is Form 4-sourced and fired before the cutoff", () => {
    expect(triggerReadsMixedHistory(trig("2025-03-11"), CUTOFF)).toBe(true);
    expect(triggerReadsMixedHistory(trig("2025-09-11"), CUTOFF)).toBe(false);
    expect(triggerReadsMixedHistory(trig("2025-03-11", [{ source: "8k" }]), CUTOFF)).toBe(false);
    expect(mixedHistoryTitle(CUTOFF)).toContain(`before ${CUTOFF}`);
  });
});

describe("the overlay chips", () => {
  const events = () =>
    buildMemberOverlayEvents({
      bars: BARS,
      triggers: [trig("2025-03-10"), trig("2025-09-10")],
      insiderBuys: [buy("2025-03-10"), buy("2025-09-10")],
      sells: [sell("2025-05-12"), sell("2025-10-01")],
    });

  it("returns the list unchanged without a cutoff", () => {
    const evs = events();
    expect(withInsiderHistory(evs, null)).toBe(evs);
  });

  it("marks and grays the insider rows before the cutoff, labels the Form 4 trigger, and leaves the rest as they were", () => {
    const plain = events();
    const marked = withInsiderHistory(plain, CUTOFF);
    // nothing removed or renumbered
    expect(marked.map((e) => [e.n, e.family, e.date])).toEqual(plain.map((e) => [e.n, e.family, e.date]));
    for (const [i, e] of marked.entries()) {
      const before = e.date < CUTOFF;
      expect(e.mixedBefore ?? null).toBe(before ? CUTOFF : null);
      const tip = overlayTooltip(e).lines;
      expect(tip.includes(mixedHistoryLine(CUTOFF))).toBe(before);
      if (!before) {
        expect(eventSetAside(e)).toBe(eventSetAside(plain[i]));
        expect(overlayTooltip(e)).toEqual(overlayTooltip(plain[i]));
      } else if (e.family === "insider" || e.family === "sell") {
        expect(eventSetAside(e)).toBe(true);
      }
    }
    expect(marked.filter((e) => e.mixedBefore).map((e) => e.family).sort()).toEqual(["insider", "sell", "trigger"]);
    expect(mixedHistoryLine(CUTOFF)).toContain(MIXED_HISTORY_TAG);
  });
});
