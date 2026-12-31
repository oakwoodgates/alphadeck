import { fireEvent, render } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { CallCardResponse } from "../../api/hooks";
import { bucketDef } from "../../cockpit/buckets";
import { CompanyDrawer } from "../../dashboards/CompanyDrawer";
import { MemberMenu } from "../MemberMenu";

vi.mock("../../api/hooks", () => ({
  useDecisions: () => ({ data: [], isLoading: false, error: null }),
  useMemberPanel: () => ({ data: undefined, isLoading: false, isPending: false, isError: false, isPlaceholderData: false }),
  useEpisodePriceWindow: () => ({ data: undefined, isLoading: false, isError: false }),
}));
vi.mock("../../scoreboard/PriceSparkline", () => ({ PriceSparkline: () => null }));

const FAST =
  "Fast breakdown: close 10.50 fell back below the 8-day breakout base 12.89 — the flip entry signal is no " +
  "longer valid (a de-arm, not a sell)";
const BLOCK =
  "8-K Item 4.02 — Non-reliance (filed 2026-03-02, 8-K); severe — withholds the Armed call on timing";

const withheld = [
  {
    security_id: "s-a",
    ticker: "QZAA",
    reasons: [{ effect: "de_armed", label: FAST, kind: "breakdown", event_date: "2026-03-05" }],
  },
  {
    security_id: "s-b",
    ticker: "QZBB",
    reasons: [
      { effect: "blocked", label: BLOCK, kind: "corporate_risk", event_date: "2026-03-02" },
      { effect: "de_armed", label: FAST, kind: "breakdown", event_date: "2026-03-05" },
    ],
  },
];

const card = (over: object = {}) =>
  ({
    asof: "2026-03-06",
    state: "warming",
    missing: [],
    triggers_fired: [],
    risk_signals: [],
    armed_members: [],
    watch_members: [],
    risk_withheld_members: withheld,
    ...over,
  }) as unknown as CallCardResponse;

describe("MemberMenu: the members a risk withholds", () => {
  it("shows the group on a card with nothing else to list, one line per reason", () => {
    const { container } = render(<MemberMenu card={card()} />);
    expect(container.querySelector(".mm-withheld .mm-sub")?.textContent).toBe(
      "Both keys in · withheld by a risk",
    );
    const rows = [...container.querySelectorAll(".mm-row.withheld")];
    expect(rows.map((r) => r.querySelector(".mm-tk")?.textContent)).toEqual(["QZAA", "QZBB"]);
    const reasons = rows.map((r) => [...r.querySelectorAll(".mm-reason")].map((x) => x.textContent));
    expect(reasons[0]).toEqual([
      "de-armed · Fast breakdown: close 10.50 fell back below the 8-day breakout base 12.89",
    ]);
    expect(reasons[1]).toEqual([`blocked · ${BLOCK}`, reasons[0][0]]);
    expect(container.textContent).not.toMatch(/sell/i);
  });

  it("sits under the armed and watch rows", () => {
    const m = (id: string) => ({ security_id: id, ticker: id, verdict: "core_entry", triggers: [] });
    const { container } = render(
      <MemberMenu card={card({ armed_members: [m("QZCC")], watch_members: [m("QZDD")] })} />,
    );
    expect([...container.querySelectorAll(".mm-tk")].map((x) => x.textContent)).toEqual([
      "QZCC",
      "QZDD",
      "QZAA",
      "QZBB",
    ]);
  });

  it("opens the company on click", () => {
    const onSelect = vi.fn();
    const { container } = render(<MemberMenu card={card()} onSelectMember={onSelect} />);
    fireEvent.click(container.querySelector(".mm-row.withheld") as HTMLElement);
    expect(onSelect).toHaveBeenCalledWith("QZAA");
  });

  it("renders nothing for one armed name and no group, or a payload without the field", () => {
    const one = [{ security_id: "s-c", ticker: "QZCC", triggers: [] }];
    for (const group of [[], undefined]) {
      const { container } = render(
        <MemberMenu card={card({ armed_members: one, risk_withheld_members: group })} />,
      );
      expect(container.innerHTML).toBe("");
    }
  });
});

describe("CompanyDrawer: a withheld company", () => {
  it("says both keys are in, never that it awaits confirmation", () => {
    const { container } = render(
      <CompanyDrawer
        selection={{ thesisId: "t", nameKey: "s-a" }}
        asof="2026-03-06"
        nonModal
        onClose={() => {}}
        onSwitchCard={() => {}}
        preload={{
          thesisName: "A card",
          row: {
            member: { ticker: "QZAA", role: "core", security_id: "s-a" } as never,
            ordinal: 0,
            call: null,
            scored: null,
            bucket: "risk_withheld",
          },
          def: bucketDef("risk_withheld"),
          card: card(),
        }}
      />,
    );
    expect(container.querySelector(".np-stateline")?.textContent).toBe(
      "Both keys in — a risk keeps it from arming.",
    );
    expect(container.textContent).not.toMatch(/awaiting/i);
  });
});
