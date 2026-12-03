import { describe, expect, it } from "vitest";

import { CAP, FLOOR, axisHalf, buildGroups, clipOf, notHere, pathPct, tilePath, tileReturn } from "../wall";
import { ep, thesis } from "./fixtures";

describe("pathPct: percent from entry", () => {
  it("uses entry_close when present", () => {
    const r = pathPct(ep({ entry_close: 100, path: [100, 110, 90] }));
    expect(r.basis).toBe("entry_close");
    expect(r.conflict).toBe(false);
    expect(r.pct[1]).toBeCloseTo(0.1);
    expect(r.pct[2]).toBeCloseTo(-0.1);
  });

  it("falls back to path[0] when entry_close is absent", () => {
    const r = pathPct(ep({ entry_close: null, path: [50, 55, 40] }));
    expect(r.basis).toBe("path_start");
    expect(r.pct).toEqual([0, 0.1, -0.2].map((v) => expect.closeTo(v, 9)));
  });

  it("refuses to pick when entry_close and path[0] disagree", () => {
    const r = pathPct(ep({ entry_close: 100, path: [101, 110] }));
    expect(r.conflict).toBe(true);
    expect(r.pct).toEqual([]);
  });

  it("has no basis with neither", () => {
    expect(pathPct(ep({ entry_close: null, path: [] })).basis).toBe("none");
  });
});

describe("buildGroups", () => {
  const theses = [
    thesis("a", "Alpha", [
      ep({ ticker: "OLD", security_id: "s1", exit_date: "2026-02-01", forward_return: 0.5 }),
      ep({ ticker: "NEW", security_id: "s2", exit_date: "2026-03-01", forward_return: -0.02 }),
      ep({ ticker: "CEN", security_id: "s3", exit_date: "2026-04-01", censored_start: true }),
      ep({ ticker: "RUN", security_id: "s4", status: "open", matured: false, exit_date: "2026-05-01" }),
      ep({ ticker: "COOL", security_id: "s5", status: "closed", matured: false }),
    ]),
    thesis("b", "Beta", [ep({ ticker: "BBB", security_id: "s6", exit_date: "2026-06-01" })]),
    thesis("c", "Gamma", [ep({ ticker: "LIVE", status: "open", matured: false })]),
  ];

  it("keeps only finished arms; groups by most recent exit, newest first", () => {
    const g = buildGroups(theses, "recent");
    expect(g.map((x) => x.name)).toEqual(["Beta", "Alpha"]);
  });

  it("orders tiles by exit date newest first, not-scored at the end, and counts them", () => {
    const [, alpha] = buildGroups(theses, "recent");
    expect(alpha.tiles.map((t) => t.ep.ticker)).toEqual(["NEW", "OLD", "CEN"]);
    expect(alpha.nScored).toBe(2);
    expect(alpha.nNotScored).toBe(1);
  });

  it("sorts by absolute realized return on the chip, dropping nothing", () => {
    const [, alpha] = buildGroups(theses, "move");
    expect(alpha.tiles.map((t) => t.ep.ticker)).toEqual(["OLD", "NEW", "CEN"]);
  });

  it("marks ingest-flagged as not scored too, and keeps archived groups", () => {
    const g = buildGroups([thesis("z", "Zed", [ep({ ingest_flagged: true })], true)], "recent");
    expect(g[0].archived).toBe(true);
    expect(g[0].tiles[0].notScored).toBe(true);
  });

  it("counts what is not on the wall", () => {
    expect(notHere(theses)).toEqual({ live: 2, cooling: 1, noFinished: 1 });
  });
});

describe("no usable bars say so in words", () => {
  it("insufficient prices", () => {
    const [g] = buildGroups([thesis("a", "A", [ep({ insufficient_prices: true, path: [], forward_return: null, entry_close: null })])], "recent");
    expect(g.tiles[0].noPath).toBe("no bars in the scored window");
    expect(tileReturn(g.tiles[0]).text).toBe("no bars in the scored window");
  });

  it("a single bar", () => {
    const [g] = buildGroups([thesis("a", "A", [ep({ path: [100], exit_date: "2026-03-02", arm_date: "2026-03-02", forward_return: 0 })])], "recent");
    expect(g.tiles[0].noPath).toMatch(/one bar/);
    expect(tileReturn(g.tiles[0]).text).toBe("no forward bar");
  });
});

describe("the shared scale", () => {
  const groupsOf = (...paths: number[][]) =>
    buildGroups([thesis("a", "A", paths.map((p, i) => ep({ security_id: `s${i}`, entry_close: 100, path: p })))], "recent");

  it("holds the floor on a calm wall", () => {
    expect(axisHalf(groupsOf([100, 102, 99]))).toBe(FLOOR);
  });

  it("widens to the largest move in between", () => {
    expect(axisHalf(groupsOf([100, 130], [100, 90]))).toBeCloseTo(0.3);
  });

  it("stops at the cap, and a path beyond it is clipped", () => {
    const g = groupsOf([100, 200, 40]);
    const half = axisHalf(g);
    expect(half).toBe(CAP);
    expect(clipOf(g[0].tiles[0], half)).toBe("both");
  });

  it("a path exactly at the cap is not clipped", () => {
    const g = groupsOf([100, 150]);
    expect(clipOf(g[0].tiles[0], axisHalf(g))).toBeNull();
  });

  it("not-scored tiles never move the axis", () => {
    const g = buildGroups([thesis("a", "A", [ep({ security_id: "x", censored_start: true, path: [100, 190] }), ep({ security_id: "y", path: [100, 105] })])], "recent");
    expect(axisHalf(g)).toBe(FLOOR);
  });

  it("maps the same percent to the same y on every tile", () => {
    const a = tilePath([0, 0.1], 0.2);
    const b = tilePath([0, 0, 0.1], 0.2);
    expect(a.d.split("L")[1].split(" ")[1]).toBe(b.d.split("L")[2].split(" ")[1]);
  });
});
