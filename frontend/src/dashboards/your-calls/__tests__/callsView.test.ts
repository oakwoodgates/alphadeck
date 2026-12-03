import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

import { buildView, notScored, phaseOf, sortRows, takeStance } from "../callsView";
import { ep, fullRecord, operator, response, span, thesis } from "./fixtures";

describe("the four-way partition", () => {
  it("puts each row in one section and counts every arm (sum test)", () => {
    const v = buildView(fullRecord());
    const t = (id: keyof typeof v.rows) => v.rows[id].map((r) => r.ticker);
    expect(t("needs")).toEqual(["SOON", "LATE"]);
    expect(t("holding")).toEqual(["HOLD", "SPAN"]);
    expect(t("passed")).toEqual(["PASS"]);
    expect(t("closed")).toEqual(["DONE"]);
    expect(v.undecidedClosed).toBe(1);
    const sum =
      v.rows.needs.length + v.rows.holding.length + v.rows.passed.length + v.rows.closed.length + v.undecidedClosed;
    expect(sum).toBe(v.total);
    expect(v.total).toBe(7); // 6 episodes + 1 span
    expect(v.voided).toBe(3);
    expect(v.anomalies).toEqual([{ thesisId: "t2", thesisName: "Other Thesis", text: "two takes overlap" }]);
  });

  it("sends a closed span to Closed out and a running take on a closed episode to Holding", () => {
    const v = buildView(
      response([
        thesis({
          episodes: [ep({ status: "closed", matured: true, operator: operator({ running: true }) })],
          operator_spans: [span({ running: false })],
        }),
      ]),
    );
    expect(v.rows.holding).toHaveLength(1);
    expect(v.rows.closed).toHaveLength(1);
  });

  it("an open episode with a pass is Passed, not Needs an answer", () => {
    const v = buildView(
      response([thesis({ episodes: [ep({ operator: operator({ action: "passed", running: false }) })] })]),
    );
    expect(v.rows.passed).toHaveLength(1);
    expect(v.rows.needs).toHaveLength(0);
  });
});

describe("order", () => {
  it("Needs an answer: soonest arm_until first, none last, ties by later arm then ticker", () => {
    const rows = buildView(
      response([
        thesis({
          episodes: [
            ep({ ticker: "NOUNTIL", security_id: "a", arm_until: null }),
            ep({ ticker: "BBB", security_id: "b", arm_until: "2026-11-25", arm_date: "2026-11-01" }),
            ep({ ticker: "AAA", security_id: "c", arm_until: "2026-11-25", arm_date: "2026-11-01" }),
            ep({ ticker: "NEWER", security_id: "d", arm_until: "2026-11-25", arm_date: "2026-11-10" }),
            ep({ ticker: "FIRST", security_id: "e", arm_until: "2026-11-22" }),
          ],
        }),
      ]),
    ).rows.needs.map((r) => r.ticker);
    expect(rows).toEqual(["FIRST", "NEWER", "AAA", "BBB", "NOUNTIL"]);
  });

  it("other sections: latest decision first", () => {
    const v = buildView(
      response([
        thesis({
          episodes: [
            ep({ ticker: "OLD", security_id: "a", operator: operator({ decision_date: "2026-11-01" }) }),
            ep({ ticker: "NEW", security_id: "b", operator: operator({ decision_date: "2026-11-09" }) }),
          ],
        }),
      ]),
    );
    expect(sortRows("holding", v.rows.holding).map((r) => r.ticker)).toEqual(["NEW", "OLD"]);
  });

  it("no order reads conviction, grade or setup strength", () => {
    const src = readFileSync(resolve("src/dashboards/your-calls/callsView.ts"), "utf8")
      .split(/\r?\n/)
      .filter((l) => !/^\s*(\/\/|\/\*|\*)/.test(l))
      .join("\n");
    expect(src).not.toMatch(/conviction|grade|confidence|strength/i);
  });
});

describe("the phase rule", () => {
  it("Live is open even if matured", () => {
    expect(phaseOf(ep({ status: "open", matured: true }))).toBe("live");
  });
  it("a live episode the user holds still reads live; a closed one with a running take is holding", () => {
    expect(phaseOf(ep({ status: "open", operator: operator() }))).toBe("live");
    expect(phaseOf(ep({ status: "closed", matured: true, operator: operator() }))).toBe("holding");
    expect(phaseOf(ep({ status: "closed", matured: false, operator: operator() }))).toBe("holding");
  });
  it("Cooling is closed and not matured; Final is matured and closed", () => {
    expect(phaseOf(ep({ status: "closed", matured: false }))).toBe("cooling");
    expect(phaseOf(ep({ status: "closed", matured: true }))).toBe("final");
  });
  it("not scored is a mark, not a phase", () => {
    expect(notScored(ep({ censored_start: true }))).toBe(true);
    expect(notScored(ep({ ingest_flagged: true }))).toBe(true);
    expect(notScored(ep())).toBe(false);
    expect(phaseOf(ep({ censored_start: true }))).toBe("live");
  });
});

describe("rows", () => {
  it("the episode take stance is an exact date rule", () => {
    expect(takeStance(ep({ dearm_date: null, operator: operator() }))).toBe("while armed");
    expect(takeStance(ep({ dearm_date: "2026-11-06", operator: operator({ decision_date: "2026-11-05" }) }))).toBe(
      "while armed",
    );
    expect(takeStance(ep({ dearm_date: "2026-11-05", operator: operator({ decision_date: "2026-11-05" }) }))).toBe(
      "after de-arm",
    );
    expect(takeStance(ep({ operator: operator({ action: "passed" }) }))).toBeNull();
  });

  it("a span carries its own return, reason, platform stance and override", () => {
    const r = buildView(response([thesis({ operator_spans: [span({ call_verdict_at_take: "Withhold" })] })])).rows
      .holding[0];
    expect(r.stance).toBe("platform said Withhold");
    expect(r.override).toBe(true);
    expect(r.yourReturn).toBe(0.1);
    expect(r.reason).toBe("span reason");
    expect(r.recordReturn).toBeNull();
  });

  it("marks inferred from either side, and blanks the record return with no forward bar", () => {
    const r = buildView(
      response([
        thesis({
          episodes: [
            ep({ exit_date: "2026-11-01", operator: operator({ entry_inferred: true }) }),
          ],
        }),
      ]),
    ).rows.holding[0];
    expect(r.inferred).toBe(true);
    expect(r.recordReturn).toBeNull();
  });
});
