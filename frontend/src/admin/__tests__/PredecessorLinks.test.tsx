import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { AdminPriceRepairsOut } from "../../api/hooks";
import { predecessorEvidence, predecessorOwed, validCik } from "../PredecessorLinks";
import { PriceFeedRepairs } from "../PriceFeedRepairs";

// S31 — the predecessor links inside "Price feed repairs" (the Successor CIK section), rendered through the panel
// over mocked mutation hooks. The rows are the public pairs: XOM (successor 0002115436, its 8-K12B 2026-07-01
// 0001193125-26-291990; predecessor 0000034088, EDGAR name "EXXON MOBIL CORP", formerly "EXXON CORP", from
// tests/fixtures/edgar/successor_xom_2026_12.json), UROY (successor 0002143673, 8-K12B 2026-07-28
// 0001493152-26-034947, no sibling row) and REAX (predecessor 0001862461 linked to 0002136387). The cards a row
// is held by are placeholders, and so are the link timestamps and the security ids. The gates: nothing fires on
// mount (invariant #10), every action has its inverse beside it (WB#1), a linked row stays listed (WB#2), and
// loudness marks only what is owed (WB#3).

const h = vi.hoisted(() => ({
  linkPred: {} as Record<string, unknown>,
  undoPred: {} as Record<string, unknown>,
  other: {} as Record<string, unknown>,
}));

vi.mock("../../api/hooks", () => ({
  useAdoptPriceSymbol: () => h.other,
  useSetPriceSymbol: () => h.other,
  useUndoPriceSymbolChange: () => h.other,
  useAcknowledgeUnpriceable: () => h.other,
  useRevokeAcknowledgment: () => h.other,
  useAdoptSuccessorCik: () => h.other,
  useUndoCikChange: () => h.other,
  useMarkLimitedHistory: () => h.other,
  useUndoLimitedHistory: () => h.other,
  useLinkPredecessor: () => h.linkPred,
  useUndoPredecessorLink: () => h.undoPred,
}));

const m = () => ({ mutate: vi.fn(), isPending: false, isError: false, error: null });

beforeEach(() => {
  h.linkPred = m();
  h.undoPred = m();
  h.other = m();
});

const XOM_ID = "00000000-0000-4000-8000-000000000001"; // placeholder ids
const XOM_OLD_ID = "00000000-0000-4000-8000-000000000002";
const UROY_ID = "00000000-0000-4000-8000-000000000003";
const REAX_ID = "00000000-0000-4000-8000-000000000004";

const XOM = {
  security_id: XOM_ID,
  ticker: "XOM",
  theses: [{ id: "c1", name: "Card A" }],
  member_cik: "0002115436",
  master_name: "ExxonMobil Holdings Corp",
  succession_filings: [{ form: "8-K12B", filed: "2026-07-01", accession: "0001193125-26-291990", items: [] }],
  candidates: [
    {
      cik: "0000034088",
      security_id: XOM_OLD_ID,
      ticker: "XOM",
      master_name: "Exxon Mobil Corp",
      listed: [],
      qualifies: true,
      entity_name: "EXXON MOBIL CORP",
      former_names: [{ name: "EXXON CORP", since: "", until: "" }],
      deregistrations: [],
      error: null,
    },
  ],
  recommended: "0000034088",
  current_cik: "0002115436",
  linked: null,
};

const UROY = {
  security_id: UROY_ID,
  ticker: "UROY",
  theses: [{ id: "c2", name: "Card B" }],
  member_cik: "0002143673",
  master_name: null,
  succession_filings: [{ form: "8-K12B", filed: "2026-07-28", accession: "0001493152-26-034947", items: [] }],
  candidates: [],
  recommended: null,
  current_cik: "0002143673",
  linked: null,
};

const REAX_LINK = {
  id: "10000000-0000-4000-8000-000000000001",
  security_id: REAX_ID,
  ticker: "REAX",
  action: "link",
  predecessor_cik: "0001862461",
  successor_cik: "0002136387",
  basis: "operator:link-predecessor",
  created_at: "2026-12-01T15:00:00+00:00",
  current_cik: "0002136387",
};

const EMPTY = {
  asof: "2026-12-01",
  ran_at: "2026-12-02T02:30:01+00:00",
  probe_evaluated: true,
  probe_error: null,
  renamed: [],
  unpriceable: [],
  acknowledged: [],
  closed: [],
  applied: [],
  expected_misses: 0,
  successor_asof: "2026-12-01",
};

const show = (r: Record<string, unknown>) =>
  render(<PriceFeedRepairs repairs={{ ...EMPTY, ...r } as unknown as AdminPriceRepairsOut} />);

const rowOf = (ticker: string) =>
  screen.getAllByTestId("adm-predecessor-row").find((r) => r.textContent?.startsWith(ticker))!;

describe("Predecessor links — the owed rows", () => {
  it("fires NOTHING on mount, and counts each unlinked row as owed", () => {
    show({ predecessor: [XOM, UROY] });
    expect(h.linkPred.mutate).not.toHaveBeenCalled();
    expect(h.undoPred.mutate).not.toHaveBeenCalled();
    expect(screen.getByTestId("adm-repairs-owed-count")).toHaveTextContent("2 owed");
    expect(screen.getByTestId("adm-predecessor-links").firstElementChild).toHaveTextContent(
      "2 successor issuer(s) whose earlier filings sit under a predecessor's CIK",
    );
  });

  it("a RECOMMENDED row shows its succession filing and the predecessor's row as evidence, and Confirm links that CIK", async () => {
    show({ predecessor: [XOM] });
    const row = rowOf("XOM");
    expect(row).toHaveTextContent("XOM — CIK 0002115436 filed 8-K12B 2026-07-01 (successor issuer) · held by Card A");
    expect(row).toHaveTextContent("Evidence · the succession report · the predecessor's row and its filings");
    expect(within(row).getByTestId("adm-predecessor-succession")).toHaveTextContent(
      "Succession: 8-K12B filed 2026-07-01 · accession 0001193125-26-291990 (this company's own filing)",
    );
    expect(within(row).getByTestId("adm-predecessor-candidate")).toHaveTextContent(
      "Our master also holds XOM on CIK 0000034088 (Exxon Mobil Corp) · SEC's ticker map lists no symbol for that CIK tonight",
    );
    expect(row).toHaveTextContent('EDGAR name "EXXON MOBIL CORP" (formerly EXXON CORP)');
    // no typed input where the pass recommended one: the server accepts only that CIK
    expect(within(row).queryByRole("textbox")).toBeNull();
    await userEvent.click(within(row).getByRole("button", { name: "Confirm link: predecessor CIK 0000034088" }));
    expect(h.linkPred.mutate).toHaveBeenCalledWith({ securityId: XOM_ID, cik: "0000034088" });
  });

  it("a PREDECESSOR UNKNOWN row takes a typed CIK, its Link disabled until the CIK is digits", async () => {
    show({ predecessor: [UROY] });
    const row = rowOf("UROY");
    expect(within(row).getByTestId("adm-predecessor-unknown")).toHaveTextContent("Predecessor unknown");
    expect(row).toHaveTextContent("Evidence · the succession report · no predecessor row found");
    expect(row).toHaveTextContent("No other row on our master holds UROY on another CIK, so nothing is recommended");
    expect(within(row).queryByRole("button", { name: /Confirm link/ })).toBeNull();
    const input = within(row).getByRole("textbox", { name: "predecessor CIK for UROY" });
    const btn = within(row).getByRole("button", { name: "Link typed CIK" });
    expect(btn).toBeDisabled();
    await userEvent.type(input, "17x");
    expect(btn).toBeDisabled();
    await userEvent.clear(input);
    await userEvent.type(input, "0000");
    expect(btn).toBeDisabled();
    await userEvent.clear(input);
    await userEvent.type(input, " 1711570 ");
    expect(btn).toBeEnabled();
    await userEvent.click(btn);
    expect(h.linkPred.mutate).toHaveBeenCalledWith({ securityId: UROY_ID, cik: "1711570" });
  });

  it("a sibling SEC still lists is shown as evidence and never recommended", () => {
    // a direct-input shape (placeholder CIK): the sibling row's CIK is still on SEC's map under the ticker
    const listed = {
      ...UROY,
      candidates: [
        {
          ...XOM.candidates[0],
          cik: "0009990002",
          ticker: "UROY",
          master_name: null,
          listed: ["UROY"],
          qualifies: false,
          entity_name: null,
          former_names: [],
        },
      ],
    };
    show({ predecessor: [listed] });
    const row = rowOf("UROY");
    expect(row).toHaveTextContent("Evidence · the succession report · no other row qualifies");
    expect(within(row).getByTestId("adm-predecessor-candidate")).toHaveTextContent(
      "SEC's ticker map still lists UROY for that CIK, so it is not a predecessor",
    );
    expect(within(row).getByTestId("adm-predecessor-unknown")).toBeInTheDocument();
  });

  it("a LINKED row stays listed with its Undo (WB#1, WB#2) and owes nothing", async () => {
    const linked = {
      ...XOM,
      linked: { ...REAX_LINK, security_id: XOM_ID, ticker: "XOM", predecessor_cik: "0000034088", successor_cik: "0002115436", current_cik: "0002115436" },
    };
    show({ predecessor: [linked], predecessor_linked: [linked.linked] });
    const row = rowOf("XOM");
    expect(within(row).getByTestId("adm-predecessor-linked")).toHaveTextContent(
      "linked predecessor CIK 0000034088 — the next nightly pass reads its filings too",
    );
    expect(within(row).queryByRole("button", { name: /Confirm link/ })).toBeNull();
    expect(screen.queryByTestId("adm-repairs-owed-count")).toBeNull();
    // shown once: on its row, not again in the quiet list
    expect(screen.queryByTestId("adm-predecessor-in-force")).toBeNull();
    await userEvent.click(within(row).getByRole("button", { name: "Undo link" }));
    expect(h.undoPred.mutate).toHaveBeenCalledWith({ linkId: REAX_LINK.id });
  });

  it("a write that failed says why", () => {
    h.linkPred = { ...m(), isError: true, error: { detail: "the pass recommended 0000034088; only that CIK links" } };
    show({ predecessor: [XOM] });
    expect(screen.getByTestId("adm-predecessor-links")).toHaveTextContent("only that CIK links");
  });
});

describe("Predecessor links — the links in force", () => {
  it("a standing link with no row is a QUIET list with its Undo; the panel owes nothing for it", async () => {
    show({ predecessor_linked: [REAX_LINK] });
    expect(screen.getByTestId("adm-price-repairs")).toBeInTheDocument();
    expect(screen.queryByTestId("adm-repairs-owed-count")).toBeNull();
    expect(screen.queryByTestId("adm-predecessor-links")).toBeNull();
    const list = screen.getByTestId("adm-predecessor-in-force");
    expect(list.tagName).toBe("DETAILS");
    expect(list).toHaveTextContent("Predecessor links in force (1)");
    expect(list).toHaveTextContent(
      "REAX — predecessor CIK 0001862461 linked to CIK 0002136387 · operator:link-predecessor · 2026-12-01",
    );
    expect(list).toHaveTextContent("A successor-CIK Adopt in force already counts its prior CIK; it needs no link.");
    expect(h.undoPred.mutate).not.toHaveBeenCalled();
    await userEvent.click(within(list).getByRole("button", { name: "Undo" }));
    expect(h.undoPred.mutate).toHaveBeenCalledWith({ linkId: REAX_LINK.id });
  });
});

describe("Predecessor links — the helpers", () => {
  it("validCik takes digits with or without the padding, never letters or all zeros", () => {
    expect(validCik("34088")).toBe(true);
    expect(validCik("0000034088")).toBe(true);
    expect(validCik(" 1711570 ")).toBe(true);
    expect(validCik("")).toBe(false);
    expect(validCik("0000")).toBe(false);
    expect(validCik("CIK34088")).toBe(false);
    expect(validCik("12345678901")).toBe(false);
  });

  it("predecessorOwed counts the rows with no standing link", () => {
    const linked = { ...UROY, linked: REAX_LINK };
    expect(predecessorOwed([XOM, linked] as never)).toBe(1);
    expect(predecessorOwed(undefined)).toBe(0);
  });

  it("predecessorEvidence names more than one qualifying row as no recommendation", () => {
    const two = { ...UROY, candidates: [XOM.candidates[0], { ...XOM.candidates[0], cik: "0000000001" }] };
    expect(predecessorEvidence(two as never)).toBe(
      "Evidence · the succession report · 2 rows qualify, so none is recommended",
    );
  });
});
