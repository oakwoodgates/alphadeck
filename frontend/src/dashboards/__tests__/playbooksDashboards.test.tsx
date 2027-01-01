import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";

import type { PlaybookListItemOut } from "../../api/buildHooks";
import { PlaybookFilter } from "../PlaybookFilter";
import {
  companyOverlap,
  matchesCompanyScope,
  matchesPairScope,
  pairOverlap,
  playbooksByThesis,
} from "../playbookUtils";
import { buildTree, DEFAULT_OPTS } from "../market-map/mapView";
import { twoCards } from "../market-map/__tests__/fixture";

const pb = (id: string, name: string, thesisIds: string[]): PlaybookListItemOut => ({
  id,
  name,
  narrative: "",
  archived: false,
  created_at: "2026-06-01T00:00:00Z",
  updated_at: "2026-06-01T00:00:00Z",
  total_inbox_count: 0,
  total_unseen_inbox: 0,
  cards: thesisIds.map((thesis_id, position) => ({
    thesis_id,
    name: `Card ${thesis_id}`,
    state: "incubating",
    verdict: "not_yet",
    grade: null,
    position,
    role_note: null,
    voting_count: 3,
    silent_count: 0,
    etf_count: 0,
    unmatched_count: 0,
    inbox_count: 0,
    inbox_unseen_count: 0,
    return_1w: null,
    return_1m: null,
    unpriced_1w_count: 0,
    unpriced_1m_count: 0,
    armed_count: 0,
    archived: false,
  })),
});

describe("playbookUtils — intra-Playbook vs cross-Playbook overlap classification", () => {
  const playbooks = [pb("pb-ai", "AI Power", ["t1", "t2"]), pb("pb-bio", "Biotech", ["t3"])];
  const byThesis = playbooksByThesis(playbooks);

  it("classifies sibling pairs inside the same Playbook as intra and cross-Playbook pairs as cross", () => {
    const intra = pairOverlap("t1", "t2", byThesis);
    expect(intra.kind).toBe("intra");
    expect(intra.shared.map((p) => p.name)).toEqual(["AI Power"]);

    const cross = pairOverlap("t1", "t3", byThesis);
    expect(cross.kind).toBe("cross");
    expect(cross.shared).toEqual([]);

    const unassigned = pairOverlap("t1", "t-other", byThesis);
    expect(unassigned.kind).toBe("cross");
  });

  it("classifies companies across 2+ cards into intra, cross, or both", () => {
    expect(companyOverlap(["t1", "t2"], byThesis).kind).toBe("intra");
    expect(companyOverlap(["t1", "t3"], byThesis).kind).toBe("cross");
    expect(companyOverlap(["t1", "t2", "t3"], byThesis).kind).toBe("both");

    expect(matchesCompanyScope("intra", "intra")).toBe(true);
    expect(matchesCompanyScope("intra", "cross")).toBe(false);
    expect(matchesCompanyScope("intra", "both")).toBe(true);
    expect(matchesCompanyScope("cross", "cross")).toBe(true);
    expect(matchesCompanyScope("cross", "both")).toBe(true);
    expect(matchesCompanyScope("cross", "intra")).toBe(false);
    expect(matchesPairScope("cross", "intra")).toBe(false);
    expect(matchesPairScope("intra", "intra")).toBe(true);
  });
});

describe("PlaybookFilter — quiet shared dashboard filter (WB#1, WB#3)", () => {
  it("renders nothing when the workspace has no active Playbooks", () => {
    const { container } = render(
      <MemoryRouter>
        <PlaybookFilter playbooks={[]} value={null} onChange={() => {}} />
      </MemoryRouter>,
    );
    expect(container.firstChild).toBeNull();
  });

  it("selects a Playbook, shows clear and Open link, and clears reversibly", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    const list = [pb("pb-1", "Grid Stack", ["t1", "t2"])];
    const { rerender } = render(
      <MemoryRouter>
        <PlaybookFilter playbooks={list} value={null} onChange={onChange} asof="2026-06-01" />
      </MemoryRouter>,
    );
    const select = screen.getByLabelText("Filter by Playbook");
    await user.selectOptions(select, "pb-1");
    expect(onChange).toHaveBeenCalledWith("pb-1");

    rerender(
      <MemoryRouter>
        <PlaybookFilter playbooks={list} value="pb-1" onChange={onChange} asof="2026-06-01" />
      </MemoryRouter>,
    );
    expect(screen.getByRole("link", { name: "Open →" })).toHaveAttribute(
      "href",
      "/playbooks/pb-1?asof=2026-06-01",
    );
    await user.click(screen.getByRole("button", { name: "×" }));
    expect(onChange).toHaveBeenCalledWith(null);
  });
});

describe("Market Map — Playbook grouping in buildTree", () => {
  it("groups cards under Playbook › Card and puts unassigned cards under No Playbook", () => {
    const data = twoCards();
    const firstCardId = data.cards[0].thesis_id;
    const list = [pb("pb-grid", "Power Playbook", [firstCardId])];

    const nested = buildTree(data, { ...DEFAULT_OPTS, groupBy: "playbook_card" }, list);
    expect(nested.roots.map((r) => r.label).sort()).toEqual(["No Playbook", "Power Playbook"]);
    const pbNode = nested.roots.find((r) => r.label === "Power Playbook")!;
    expect(pbNode.children.map((c) => c.label)).toEqual([data.cards[0].name]);

    const flat = buildTree(data, { ...DEFAULT_OPTS, groupBy: "playbook" }, list);
    expect(flat.roots.map((r) => r.label).sort()).toEqual(["No Playbook", "Power Playbook"]);
  });
});
