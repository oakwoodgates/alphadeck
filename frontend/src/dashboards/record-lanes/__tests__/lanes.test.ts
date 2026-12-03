import { describe, expect, it } from "vitest";

import { buildLanes, daysBetween, flatten, groupByThesis, laneOf, phaseOf, trackOf } from "../lanes";
import { ASOF, ep, sample, took } from "./fixtures";

describe("laneOf: the phase rule", () => {
  it("open is Now, even when matured (still armed past exit-by)", () => {
    expect(laneOf(ep({ status: "open" }))).toBe("now");
    expect(laneOf(ep({ status: "open", matured: true }))).toBe("now");
  });
  it("a running position rides Now whatever the status; a finished one does not", () => {
    expect(laneOf(ep({ status: "closed", matured: true, operator: took(true) }))).toBe("now");
    expect(laneOf(ep({ status: "closed", matured: true, operator: took(false) }))).toBe("final");
  });
  it("a passed decision never holds", () => {
    expect(laneOf(ep({ status: "closed", operator: { action: "passed", running: true } as never }))).toBe("cooling");
  });
  it("closed and not matured is Cooling; closed and matured is Final", () => {
    expect(laneOf(ep({ status: "closed" }))).toBe("cooling");
    expect(laneOf(ep({ status: "closed", matured: true }))).toBe("final");
  });
  it("not scored decides the fold for closed rows only", () => {
    expect(laneOf(ep({ status: "closed", censored_start: true }))).toBe("notScored");
    expect(laneOf(ep({ status: "closed", matured: true, ingest_flagged: true }))).toBe("notScored");
    expect(laneOf(ep({ status: "open", censored_start: true }))).toBe("now");
    expect(laneOf(ep({ status: "closed", censored_start: true, operator: took(true) }))).toBe("now");
  });
  it("every combination lands in exactly one lane", () => {
    const rows = flatten(sample());
    const lanes = buildLanes(rows, ASOF);
    const n = lanes.now.length + lanes.cooling.length + lanes.final.length + lanes.notScored.length;
    expect(n).toBe(rows.length);
    expect(new Set([...lanes.now, ...lanes.cooling, ...lanes.final, ...lanes.notScored].map((r) => r.key)).size).toBe(rows.length);
  });
});

describe("ordering", () => {
  const lanes = buildLanes(flatten(sample()), ASOF);
  const tickers = (rs: { ep: { ticker?: string | null } }[]) => rs.map((r) => r.ep.ticker);

  it("Now: soonest-closing window first, closed windows next, held-only last", () => {
    expect(tickers(lanes.now)).toEqual(["SOON", "LATE", "OVER", "HELD"]);
  });
  it("Cooling: soonest scoring end first", () => {
    expect(tickers(lanes.cooling)).toEqual(["COOL"]);
  });
  it("Final and Not scored: most recently finished first", () => {
    expect(tickers(lanes.final)).toEqual(["BETA", "DONE"]);
    expect(tickers(lanes.notScored)).toEqual(["INGE", "CENS"]);
  });
  it("ties break by ticker and a missing arm_until sorts after dated windows", () => {
    const rows = flatten([
      { thesis_id: "t", name: "T", archived: false, basket_size: 1, operator_spans: [], episodes: [
        ep({ ticker: "ZZZ", security_id: "z", arm_until: "2026-12-05" }),
        ep({ ticker: "AAA", security_id: "a", arm_until: "2026-12-05" }),
        ep({ ticker: "NON", security_id: "n", arm_until: null }),
      ] } as never,
    ]);
    expect(buildLanes(rows, ASOF).now.map((r) => r.ep.ticker)).toEqual(["AAA", "ZZZ", "NON"]);
  });
  it("Final groups by thesis name", () => {
    const g = groupByThesis(lanes.final);
    expect(g.map((x) => [x.name, x.rows.length, x.archived])).toEqual([["Alpha Set", 1, false], ["Beta Set", 1, true]]);
  });
});

describe("phaseOf", () => {
  it("counts calendar days to the entry window's end", () => {
    expect(daysBetween("2026-12-01", "2026-12-03")).toBe(2);
    expect(phaseOf(ep({ arm_until: "2026-12-03" }), ASOF)).toMatchObject({ word: "armed", live: true, clock: "entry window 2 days left" });
    expect(phaseOf(ep({ arm_until: "2026-12-02" }), ASOF).clock).toBe("entry window 1 day left");
    expect(phaseOf(ep({ arm_until: ASOF }), ASOF).clock).toBe("entry window closes today");
  });
  it("says so when the window closed, and notes a live row past exit-by", () => {
    expect(phaseOf(ep({ arm_until: "2026-11-28" }), ASOF).clock).toBe("entry window closed Nov 28");
    expect(phaseOf(ep({ arm_until: "2026-11-28", matured: true }), ASOF).clock).toContain("still armed past exit-by");
  });
  it("cooling counts down to the scoring end; final and not scored say final", () => {
    expect(phaseOf(ep({ status: "closed", exit_by: "2026-12-20" }), ASOF)).toMatchObject({ word: "cooling", live: false, clock: "scoring ends Dec 20 (19 days)" });
    expect(phaseOf(ep({ status: "closed", matured: true, exit_by: "2026-11-10" }), ASOF)).toMatchObject({ word: "final", clock: "Nov 10" });
    expect(phaseOf(ep({ status: "closed", matured: true, censored_start: true, exit_by: "2026-11-10" }), ASOF).word).toBe("not scored");
  });
  it("a held closed row reads holding, not live", () => {
    expect(phaseOf(ep({ status: "closed", operator: took(true), exit_by: "2026-12-20" }), ASOF)).toMatchObject({ word: "holding", live: false });
  });
});

describe("trackOf", () => {
  it("places arm, window end, exit-by and the as-of in [0, 1]", () => {
    const t = trackOf(ep({ arm_date: "2026-11-20", arm_until: "2026-12-10", exit_by: "2026-12-30" }), "2026-11-30");
    expect(t.arm).toBe(0);
    expect(t.exit).toBe(1);
    expect(t.until).toBeCloseTo(20 / 40);
    expect(t.asof).toBeCloseTo(10 / 40);
  });
  it("gives a missing date no tick, and extends the span when the as-of is past exit-by", () => {
    const t = trackOf(ep({ arm_date: "2026-11-20", arm_until: null, exit_by: null }), "2026-12-01");
    expect(t.until).toBeNull();
    expect(t.exit).toBeNull();
    expect(t.asof).toBe(1);
    const late = trackOf(ep({ arm_date: "2026-11-20", arm_until: "2026-11-25", exit_by: "2026-11-30" }), "2026-12-10");
    expect(late.asof).toBe(1);
    expect(late.exit).toBeLessThan(1);
  });
});
