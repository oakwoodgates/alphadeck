import { describe, expect, it } from "vitest";

import { addDays, buildWeek, emptyLine, inAhead, inBack, phaseOf, SECTION_TITLE } from "../recordWeekView";
import { ASOF, ep, payload, span, thesis } from "./fixtures";

const week = (eps: ReturnType<typeof ep>[], spans: ReturnType<typeof span>[] = [], days = 7) =>
  buildWeek(payload([thesis({ episodes: eps, operator_spans: spans })]), ASOF, days);

const op = (over: Record<string, unknown>) =>
  ({ action: "took", decision_date: "2026-12-02", running: true, operator_return: 0.1, ...over }) as never;

describe("window edges (calendar days)", () => {
  it("looks back over (asof - W, asof] and ahead over [asof, asof + W]", () => {
    expect(addDays(ASOF, -7)).toBe("2026-11-26");
    expect(inBack("2026-11-26", ASOF, 7)).toBe(false);
    expect(inBack("2026-11-27", ASOF, 7)).toBe(true);
    expect(inBack(ASOF, ASOF, 7)).toBe(true);
    expect(inBack("2026-12-04", ASOF, 7)).toBe(false);
    expect(inAhead(ASOF, ASOF, 7)).toBe(true);
    expect(inAhead("2026-12-10", ASOF, 7)).toBe(true);
    expect(inAhead("2026-12-11", ASOF, 7)).toBe(false);
    expect(inAhead("2026-12-02", ASOF, 7)).toBe(false);
  });
  it("a longer window shows more", () => {
    const e = ep({ arm_date: "2026-11-10" });
    expect(week([e], [], 7).armed).toHaveLength(0);
    expect(week([e], [], 14).armed).toHaveLength(0);
    expect(week([e], [], 30).armed).toHaveLength(1);
  });
});

describe("the six sections", () => {
  it("are always present, empty ones included, each with a quiet line", () => {
    const w = week([]);
    expect(Object.keys(w)).toEqual(["armed", "dearmed", "finished", "decisions", "closing", "ends"]);
    for (const k of Object.keys(w) as (keyof typeof w)[]) {
      expect(w[k]).toEqual([]);
      expect(emptyLine(k, 7)).toMatch(/\.$/);
      expect(SECTION_TITLE[k]).toBeTruthy();
    }
  });
  it("armed and de-armed use the arm and de-arm dates; the reason is plain English", () => {
    const e = ep({ arm_date: "2026-12-01", dearm_date: "2026-12-02", status: "closed", close_reason: "arm_until_lapsed" });
    const w = week([e]);
    expect(w.armed).toHaveLength(1);
    expect(w.dearmed[0].what).toBe("entry window lapsed");
  });
  it("finished needs matured and closed, with the exit-by in the window; the return reads realized", () => {
    const done = ep({ status: "closed", matured: true, exit_by: "2026-12-01", arm_date: "2026-09-01" });
    const stillOpen = ep({ status: "open", matured: true, exit_by: "2026-12-01", arm_date: "2026-09-01", ticker: "BBB" });
    const w = week([done, stillOpen]);
    expect(w.finished.map((r) => r.ticker)).toEqual(["AAA"]);
    expect(w.finished[0].ret?.label).toBe("realized");
  });
  it("entry windows closing are live arms only; scoring ends are cooling arms only", () => {
    const live = ep({ arm_until: "2026-12-05" });
    const lapsed = ep({ ticker: "BBB", status: "closed", arm_until: "2026-12-05" });
    const cooling = ep({ ticker: "CCC", status: "closed", matured: false, exit_by: "2026-12-09" });
    const final = ep({ ticker: "DDD", status: "closed", matured: true, exit_by: "2026-12-09" });
    const w = week([live, lapsed, cooling, final]);
    expect(w.closing.map((r) => r.ticker)).toEqual(["AAA"]);
    expect(w.ends.map((r) => r.ticker)).toEqual(["CCC"]);
    expect(w.closing[0].what).toBe("entry window closes in 2d");
  });
  it("a window closing today is kept", () => {
    expect(week([ep({ arm_until: ASOF })]).closing[0].what).toBe("entry window closes today");
  });
  it("never shows an event after the as-of on a looking-back section", () => {
    const e = ep({ arm_date: "2026-12-04", dearm_date: "2026-12-05", exit_by: "2026-12-06", matured: true, status: "closed" });
    const w = week([e]);
    expect([w.armed, w.dearmed, w.finished, w.decisions].flat()).toEqual([]);
  });
});

describe("decisions", () => {
  it("a took episode shows your return, a pass shows the record's, labeled apart", () => {
    const took = ep({ operator: op({}) });
    const passed = ep({ ticker: "BBB", operator: op({ action: "passed", operator_return: null }), forward_return: -0.03 });
    const rows = week([took, passed]).decisions;
    const t = rows.find((r) => r.ticker === "AAA")!;
    const p = rows.find((r) => r.ticker === "BBB")!;
    expect(t.ret).toMatchObject({ text: "+10.0%", label: "your return · running" });
    expect(p.ret).toMatchObject({ text: "-3.0%" });
    expect(p.ret?.label).toMatch(/^record/);
  });
  it("off-record spans count their take and close dates separately", () => {
    const s = span({ take_date: "2026-11-20", close_date: "2026-12-01", running: false });
    const rows = week([], [s]).decisions;
    expect(rows).toHaveLength(1);
    expect(rows[0]).toMatchObject({ offRecord: true, what: "you closed it (off record)", ep: null });
    expect(rows[0].ret?.label).toBe("your return · realized");
    expect(week([], [s], 30).decisions).toHaveLength(2);
  });
});

describe("the phase rule", () => {
  it("live wins over holding, then cooling, then final; live and held adds the separate mark", () => {
    const held = op({});
    expect(phaseOf(ep({ status: "open", matured: true }))).toEqual({ phase: "armed", held: false });
    expect(phaseOf(ep({ status: "open", operator: held }))).toEqual({ phase: "armed", held: true });
    expect(phaseOf(ep({ status: "closed", operator: held }))).toEqual({ phase: "holding", held: false });
    expect(phaseOf(ep({ status: "closed", matured: false }))).toEqual({ phase: "cooling", held: false });
    expect(phaseOf(ep({ status: "closed", matured: true }))).toEqual({ phase: "final", held: false });
  });
  it("not scored is a mark on the row, and the row stays", () => {
    const w = week([ep({ arm_date: "2026-12-01", censored_start: true }), ep({ ticker: "BBB", arm_date: "2026-12-01", ingest_flagged: true })]);
    expect(w.armed.map((r) => r.notScored)).toEqual([true, true]);
  });
});

describe("ordering", () => {
  it("is by date (newest first looking back, soonest first ahead), never by grade", () => {
    const a = ep({ ticker: "AAA", arm_date: "2026-12-01", entry_grade: "A" } as never);
    const b = ep({ ticker: "BBB", arm_date: "2026-12-02", entry_grade: "C" } as never);
    const c = ep({ ticker: "CCC", arm_date: "2026-12-02", arm_until: "2026-12-09" });
    const d = ep({ ticker: "DDD", arm_date: "2026-11-30", arm_until: "2026-12-05" });
    const w = week([a, b, c, d]);
    expect(w.armed.map((r) => r.ticker)).toEqual(["BBB", "CCC", "AAA", "DDD"]);
    expect(w.closing.map((r) => r.ticker)).toEqual(["DDD", "CCC"]);
  });
});

describe("no forward bar", () => {
  it("a just-armed episode with only its arm-day bar shows a dash, not +0.0%", () => {
    const e = ep({ arm_date: ASOF, exit_date: ASOF, forward_return: 0 });
    const row = week([e]).armed[0];
    expect(row.ret).toMatchObject({ text: "—", label: "awaiting forward bar" });
  });
  it("the same guard covers a pass row's record return", () => {
    const e = ep({ arm_date: ASOF, exit_date: ASOF, forward_return: 0, operator: op({ action: "passed", operator_return: null }) });
    expect(week([e]).decisions[0].ret?.text).toBe("—");
  });
});
