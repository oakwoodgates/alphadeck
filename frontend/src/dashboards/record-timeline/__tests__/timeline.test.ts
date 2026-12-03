import { describe, expect, it } from "vitest";

import {
  buildAxis,
  buildGroups,
  dayNum,
  episodeTitle,
  effectiveRange,
  geometry,
  groupCounts,
  inRange,
  isHolding,
  monthTicks,
  notScored,
  phaseOf,
  rangeChips,
  sortRows,
  startsFolded,
  xOf,
} from "../timeline";
import type { TimelineEpisode, TimelineThesis } from "../useRecordTimeline";

const ASOF = "2026-12-01";

const ep = (over: Partial<TimelineEpisode>): TimelineEpisode =>
  ({
    thesis_id: "t1",
    security_id: "s1",
    ticker: "ZZA",
    company_name: "Zed Alpha Test",
    arm_date: "2026-11-01",
    dearm_date: null,
    close_reason: "window_end",
    status: "open",
    matured: false,
    censored_start: false,
    ingest_flagged: false,
    exit_by: "2026-12-20",
    arm_until: "2026-11-10",
    is_headline: false,
    theme_armed: false,
    freeze_era: false,
    triggers_at_arm: [],
    risk_events: [],
    transitions: [],
    path: [],
    truncated: false,
    tape_behind_market: false,
    insufficient_prices: false,
    ...over,
  }) as TimelineEpisode;

const thesis = (id: string, name: string, episodes: TimelineEpisode[]): TimelineThesis =>
  ({ thesis_id: id, name, archived: false, basket_size: 1, operator_spans: [], episodes }) as unknown as TimelineThesis;

describe("phase rule", () => {
  it("live is open, even when matured", () => {
    expect(phaseOf(ep({}))).toBe("live");
    expect(phaseOf(ep({ matured: true }))).toBe("live");
  });
  it("cooling is closed and not matured; final is closed and matured", () => {
    expect(phaseOf(ep({ status: "closed" }))).toBe("cooling");
    expect(phaseOf(ep({ status: "closed", matured: true }))).toBe("final");
  });
  it("holding is a running took, whatever the status; not scored is a mark", () => {
    const took = { action: "took", running: true } as TimelineEpisode["operator"];
    expect(isHolding(ep({ status: "closed", matured: true, operator: took }))).toBe(true);
    expect(isHolding(ep({ operator: { action: "took", running: false } as TimelineEpisode["operator"] }))).toBe(false);
    expect(isHolding(ep({ operator: { action: "passed", running: true } as TimelineEpisode["operator"] }))).toBe(false);
    expect(notScored(ep({ censored_start: true }))).toBe(true);
    expect(notScored(ep({ ingest_flagged: true }))).toBe(true);
    expect(phaseOf(ep({ censored_start: true }))).toBe("live");
  });
});

describe("range", () => {
  const old = ep({ arm_date: "2025-01-05", dearm_date: "2025-01-20", status: "closed", matured: true, exit_by: "2025-03-01" });
  it("keeps an episode whose window still reaches into the range", () => {
    expect(inRange(old, ASOF, "6")).toBe(false);
    expect(inRange(old, ASOF, "all")).toBe(true);
    const reaching = ep({ arm_date: "2026-04-01", dearm_date: "2026-04-05", status: "closed", exit_by: "2026-06-30" });
    expect(inRange(reaching, ASOF, "6")).toBe(true);
    expect(inRange(reaching, ASOF, "3")).toBe(false);
  });
  it("draws a chip only when it changes the shown set", () => {
    expect(rangeChips([ep({})], ASOF)).toEqual([]);
    expect(rangeChips([ep({}), old], ASOF)).toEqual(["12", "all"]);
  });
  it("omits the chips a wider one already equals", () => {
    const mid = ep({ arm_date: "2026-06-01", dearm_date: "2026-06-05", status: "closed", exit_by: "2026-07-01" });
    expect(rangeChips([ep({}), mid], ASOF)).toEqual(["3", "all"]);
  });
});

describe("groups and rows", () => {
  it("sorts rows by arm date, newest first, with a stable tiebreak", () => {
    const rows = sortRows([
      ep({ ticker: "ZZB", arm_date: "2026-10-01" }),
      ep({ ticker: "ZZC", arm_date: "2026-11-01" }),
      ep({ ticker: "ZZA", arm_date: "2026-11-01" }),
    ]);
    expect(rows.map((r) => r.ticker)).toEqual(["ZZA", "ZZC", "ZZB"]);
  });
  it("orders groups live first, then latest arm date, then name, ignoring grade", () => {
    const closed = (d: string) => ep({ status: "closed", matured: true, arm_date: d, dearm_date: d, exit_by: "2026-11-30" });
    const theses = [
      thesis("a", "Beta Test", [closed("2026-11-20")]),
      thesis("b", "Alpha Test", [closed("2026-11-20")]),
      thesis("c", "Gamma Test", [ep({ arm_date: "2026-10-15", exit_by: "2026-12-15", entry_grade: "core" as never })]),
      thesis("d", "Delta Test", [closed("2026-11-25")]),
    ];
    expect(buildGroups(theses, ASOF, "6").map((g) => g.thesis.name)).toEqual([
      "Gamma Test",
      "Delta Test",
      "Alpha Test",
      "Beta Test",
    ]);
  });
  it("starts a group folded only when nothing is live, cooling or held", () => {
    const fin = ep({ status: "closed", matured: true, exit_by: "2026-11-30" });
    const [over] = buildGroups([thesis("a", "A", [fin])], ASOF, "6");
    expect(startsFolded(over)).toBe(true);
    const [cool] = buildGroups([thesis("a", "A", [ep({ status: "closed", dearm_date: "2026-11-10" })])], ASOF, "6");
    expect(startsFolded(cool)).toBe(false);
    const held = { action: "took", running: true } as TimelineEpisode["operator"];
    const [hold] = buildGroups([thesis("a", "A", [{ ...fin, operator: held }])], ASOF, "6");
    expect(startsFolded(hold)).toBe(false);
  });
  it("states the counts on a group", () => {
    const [g] = buildGroups(
      [thesis("a", "A", [ep({}), ep({ status: "closed", matured: true, arm_date: "2026-10-01", exit_by: "2026-11-01" })])],
      ASOF,
      "6",
    );
    expect(groupCounts(g)).toBe("2 episodes · 1 live · 1 final");
  });
  it("leaves a thesis with nothing in range out of the groups", () => {
    const old = ep({ arm_date: "2025-01-05", dearm_date: "2025-01-20", status: "closed", matured: true, exit_by: "2025-03-01" });
    expect(buildGroups([thesis("a", "A", [old])], ASOF, "6")).toEqual([]);
  });
});

describe("geometry", () => {
  const axisFor = (rows: TimelineEpisode[], range: "6" | "all" = "6") => buildAxis(rows, ASOF, range);

  it("draws an open episode armed to the as-of, then a dashed horizon to exit-by", () => {
    const e = ep({});
    const g = geometry(e, axisFor([e]));
    expect(g.segs.map((s) => s.kind)).toEqual(["armed", "horizon"]);
    expect(g.segs[0].to).toBe(dayNum(ASOF));
    expect(g.segs[1]).toMatchObject({ from: dayNum(ASOF), to: dayNum("2026-12-20") });
    expect(g.armUntil).toBe(dayNum("2026-11-10"));
  });
  it("splits a closed episode's window at the as-of", () => {
    const e = ep({ status: "closed", dearm_date: "2026-11-10", close_reason: "dearmed_other" });
    const g = geometry(e, axisFor([e]));
    expect(g.segs.map((s) => s.kind)).toEqual(["armed", "window", "horizon"]);
    expect(g.segs[1]).toMatchObject({ from: dayNum("2026-11-10"), to: dayNum(ASOF) });
  });
  it("draws a finished episode with a window only, nothing past the as-of", () => {
    const e = ep({ status: "closed", matured: true, dearm_date: "2026-10-10", exit_by: "2026-11-10" });
    const g = geometry(e, axisFor([e]));
    expect(g.segs.map((s) => s.kind)).toEqual(["armed", "window"]);
    expect(Math.max(...g.segs.map((s) => s.to))).toBeLessThanOrEqual(dayNum(ASOF));
  });
  it("draws no window when exit-by is missing and no tick without arm-until", () => {
    const e = ep({ status: "closed", dearm_date: "2026-11-10", exit_by: null, arm_until: null });
    const g = geometry(e, axisFor([e]));
    expect(g.segs).toHaveLength(1);
    expect(g.armUntil).toBeNull();
  });
  it("opens the left edge for a censored start, and for a bar clipped by the range", () => {
    const c = ep({ censored_start: true });
    expect(geometry(c, axisFor([c])).openReason).toBe("censored");
    const early = ep({ arm_date: "2026-03-01", dearm_date: "2026-11-15", status: "closed", exit_by: "2026-12-10" });
    const g = geometry(early, axisFor([early]));
    expect(g.openReason).toBe("range");
    expect(g.segs[0].from).toBe(axisFor([early]).startDay);
    expect(geometry(early, axisFor([early], "all")).openLeft).toBe(false);
  });
  it("maps days to pixels from the axis start, and the axis reaches the furthest exit-by", () => {
    const e = ep({});
    const axis = axisFor([e]);
    expect(xOf(axis, axis.startDay)).toBe(0);
    expect(axis.endDay).toBeGreaterThan(dayNum("2026-12-20"));
    expect(axis.width).toBeGreaterThan(xOf(axis, dayNum("2026-12-20")));
  });
  it("lays month ticks on first days, with the year on the first and on January", () => {
    const axis = buildAxis([ep({ arm_date: "2026-11-15" })], "2027-01-20", "3");
    const labels = monthTicks(axis).map((t) => t.label);
    expect(labels[0]).toMatch(/\d{4}$/);
    expect(labels).toContain("Jan 2027");
  });
});

describe("the effective range", () => {
  // 3 shows one, 6 and 12 show the same two, all shows three
  const eps = [
    ep({}),
    ep({ arm_date: "2026-06-10", dearm_date: "2026-06-12", status: "closed", exit_by: "2026-07-10", security_id: "s2" }),
    ep({ arm_date: "2025-01-05", dearm_date: "2025-01-20", status: "closed", matured: true, exit_by: "2025-03-01", security_id: "s3" }),
  ];
  it("drops 6 from the chips when 12 shows the same set", () => {
    expect(rangeChips(eps, ASOF)).toEqual(["3", "12", "all"]);
  });
  it("presses the narrowest chip showing the same set when the chosen range was dropped", () => {
    const chips = rangeChips(eps, ASOF);
    expect(effectiveRange("6", chips, eps, ASOF)).toBe("12");
    expect(effectiveRange("3", chips, eps, ASOF)).toBe("3");
    expect(effectiveRange("all", chips, eps, ASOF)).toBe("all");
    expect(effectiveRange("6", [], eps, ASOF)).toBe("6");
  });
});

describe("the return of a single-bar episode", () => {
  it("prints a dash, not a degenerate 0.0%, while only the arm-day bar exists", () => {
    const e = ep({ exit_date: "2026-11-01", forward_return: 0 });
    expect(episodeTitle(e)).toContain("awaiting forward bar: —");
    expect(episodeTitle(e)).not.toContain("+0.0%");
    expect(episodeTitle(ep({ exit_date: "2026-11-20", forward_return: 0.042 }))).toContain("running: +4.2%");
  });
});
