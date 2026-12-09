import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { AdminPriceRepairsOut } from "../../api/hooks";
import { predecessorEvidence, predecessorOwed, quietWords, validCik } from "../PredecessorLinks";
import { priceRepairsOwed } from "../repairsOwed";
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
  noLink: {} as Record<string, unknown>,
  revokeAck: {} as Record<string, unknown>,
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
  useNoPredecessor: () => h.noLink,
  useRevokeNoPredecessor: () => h.revokeAck,
}));

const m = () => ({ mutate: vi.fn(), isPending: false, isError: false, error: null });

beforeEach(() => {
  h.linkPred = m();
  h.undoPred = m();
  h.noLink = m();
  h.revokeAck = m();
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
      "2 successor issuer(s) whose earlier filings may sit under a predecessor's CIK",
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
    expect(within(row).queryByRole("textbox", { name: "predecessor CIK for XOM" })).toBeNull();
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

describe("Predecessor links — relevance: the quiet fold, the wrong direction, No link needed", () => {
  // direct-input relevance fields on the recorded rows (the pass computes them; placeholders where named)
  const STALE = { ...UROY, relevant: false, relevance_days: 1461, quiet_reason: "stale_report", owed: false };
  const OWN = {
    ...XOM,
    quiet_reason: "own_history",
    owed: false,
    own_history: { form: "10-K", filed: "2026-02-20", accession: "0000000001-26-000001", items: [] },
  };
  const ACK = {
    id: "20000000-0000-4000-8000-000000000001",
    security_id: UROY_ID,
    ticker: "UROY",
    action: "acknowledge",
    member_cik: "0002143673",
    succession_accession: "0001493152-26-034947",
    reason: "kept its own CIK",
    actor: "steward@test.invalid",
    created_at: "2026-12-03T15:00:00+00:00",
    revokes: null,
  };

  it("a row the rules quiet is NOT removed: it sits grayed in the quiet fold with its reason, still linkable", async () => {
    show({ predecessor: [STALE, OWN] });
    expect(screen.queryByTestId("adm-repairs-owed-count")).toBeNull();
    const fold = screen.getByTestId("adm-predecessor-quiet");
    expect(fold.tagName).toBe("DETAILS");
    expect(fold).toHaveTextContent("2 successor issuer(s) need no predecessor link now");
    const uroy = rowOf("UROY");
    expect(uroy).toHaveClass("adm-grayed");
    expect(within(uroy).getByTestId("adm-predecessor-quiet-reason")).toHaveTextContent("report older than 4 years");
    expect(within(uroy).queryByTestId("adm-predecessor-unknown")).toBeNull(); // quiet: no loud badge
    expect(within(uroy).getByRole("button", { name: "Link typed CIK" })).toBeInTheDocument();
    const xom = rowOf("XOM");
    expect(within(xom).getByTestId("adm-predecessor-quiet-reason")).toHaveTextContent(
      "history already on this company's own SEC number",
    );
    expect(within(xom).getByTestId("adm-predecessor-own-history")).toHaveTextContent(
      "This CIK filed 10-K on 2026-02-20, before its succession report",
    );
    await userEvent.click(within(xom).getByRole("button", { name: "Confirm link: predecessor CIK 0000034088" }));
    expect(h.linkPred.mutate).toHaveBeenCalledWith({ securityId: XOM_ID, cik: "0000034088" });
  });

  it("a WRONG-DIRECTION row stays loud with its own label and no Link", () => {
    const wrong = {
      ...XOM,
      recommended: null,
      wrong_direction: true,
      exit_filing: { form: "15-12B", filed: "2026-07-15", accession: "0000000001-26-000002", items: [] },
    };
    show({ predecessor: [wrong] });
    expect(screen.getByTestId("adm-repairs-owed-count")).toHaveTextContent("1 owed");
    const row = rowOf("XOM");
    expect(within(row).getByTestId("adm-predecessor-wrong-direction")).toHaveTextContent(
      "Looks like the predecessor",
    );
    expect(row).toHaveTextContent("Its own CIK filed 15-12B 2026-07-15, after its succession report");
    expect(within(row).queryByRole("button", { name: /Confirm link|Link typed CIK/ })).toBeNull();
    expect(screen.queryByTestId("adm-predecessor-quiet")).toBeNull();
  });

  it("an exit form the company outlived is shown quietly with why it does not count, and the row keeps its Link", async () => {
    // direct input: placeholder exit forms and a later 10-Q (the pass sets reporting_after_exit)
    const outlived = {
      ...OWN,
      wrong_direction: false,
      exit_filing: { form: "25", filed: "2023-02-10", accession: "0000000001-23-000002", items: [] },
      latest_exit_filing: { form: "25", filed: "2026-06-17", accession: "0000000001-26-000004", items: [] },
      reporting_after_exit: { form: "10-Q", filed: "2026-08-07", accession: "0000000001-26-000005", items: [] },
    };
    show({ predecessor: [outlived] });
    const row = rowOf("XOM");
    expect(within(row).queryByTestId("adm-predecessor-wrong-direction")).toBeNull();
    expect(within(row).getByTestId("adm-predecessor-quiet-reason")).toHaveTextContent(
      "history already on this company's own SEC number",
    );
    expect(row).toHaveTextContent("its own Form 15 or 25 (does not count)");
    expect(row).toHaveTextContent("Exit: 25 filed 2023-02-10");
    expect(row).toHaveTextContent("Newest exit: 25 filed 2026-06-17");
    expect(within(row).getByTestId("adm-predecessor-exit-not-counted")).toHaveTextContent(
      "Does not count: this CIK filed 10-Q on 2026-08-07, after its newest exit form, and still lists a ticker",
    );
    await userEvent.click(within(row).getByRole("button", { name: "Confirm link: predecessor CIK 0000034088" }));
    expect(h.linkPred.mutate).toHaveBeenCalledWith({ securityId: XOM_ID, cik: "0000034088" });
  });

  it("No link needed takes a required reason; an acknowledged row grays into the fold with its Revoke", async () => {
    show({ predecessor: [UROY] });
    const row = rowOf("UROY");
    const btn = within(row).getByTestId("adm-predecessor-no-link");
    expect(btn).toBeDisabled();
    await userEvent.type(
      within(row).getByRole("textbox", { name: "reason no predecessor link is needed for UROY" }),
      " kept its own CIK ",
    );
    await userEvent.click(btn);
    expect(h.noLink.mutate).toHaveBeenCalledWith({ securityId: UROY_ID, reason: "kept its own CIK" });
  });

  it("an acknowledged row is quiet, says who and why, and Revoke undoes it", async () => {
    show({ predecessor: [{ ...UROY, acknowledgment: ACK, owed: false }] });
    expect(screen.queryByTestId("adm-repairs-owed-count")).toBeNull();
    const row = rowOf("UROY");
    expect(within(row).getByTestId("adm-predecessor-quiet-reason")).toHaveTextContent("marked no link needed");
    expect(within(row).getByTestId("adm-predecessor-acked")).toHaveTextContent(
      'No link needed: "kept its own CIK" · steward@test.invalid · 2026-12-03',
    );
    expect(within(row).queryByTestId("adm-predecessor-no-link")).toBeNull();
    await userEvent.click(within(row).getByRole("button", { name: "Revoke" }));
    expect(h.revokeAck.mutate).toHaveBeenCalledWith({ ackId: ACK.id });
  });

  it("quietWords names each reason, and nothing for an owed or linked row", () => {
    expect(quietWords(STALE as never)).toBe("report older than 4 years");
    expect(quietWords(OWN as never)).toBe("history already on this company's own SEC number");
    expect(quietWords(XOM as never)).toBeNull();
    expect(quietWords({ ...STALE, linked: REAX_LINK } as never)).toBeNull();
  });
});

describe("Price feed repairs — the owed count is DISTINCT names", () => {
  it("a security in two loud lists counts once, in the panel header and the shared count", () => {
    const renamedXom = {
      security_id: XOM_ID,
      ticker: "XOM",
      edge: "2026-11-20",
      theses: [],
      edgar_tickers: ["XOM"],
      former_names: [],
      name_change_filings: [],
      candidates: [],
      probed: false,
    };
    const repairs = { ...EMPTY, renamed: [renamedXom], predecessor: [XOM, UROY] };
    expect(priceRepairsOwed(repairs as never)).toBe(2);
    show({ renamed: [renamedXom], predecessor: [XOM, UROY] });
    expect(screen.getByTestId("adm-repairs-owed-count")).toHaveTextContent("2 owed");
    // a quiet predecessor row adds nothing
    expect(priceRepairsOwed({ ...repairs, predecessor: [XOM, { ...UROY, owed: false }] } as never)).toBe(1);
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

  it("predecessorOwed counts the rows with no standing link (an older backend) and the pass's owed flag", () => {
    const linked = { ...UROY, linked: REAX_LINK };
    expect(predecessorOwed([XOM, linked] as never)).toBe(1);
    expect(predecessorOwed([{ ...XOM, owed: false }, { ...UROY, owed: true }] as never)).toBe(1);
    expect(predecessorOwed(undefined)).toBe(0);
  });

  it("predecessorEvidence names more than one qualifying row as no recommendation", () => {
    const two = { ...UROY, candidates: [XOM.candidates[0], { ...XOM.candidates[0], cik: "0000000001" }] };
    expect(predecessorEvidence(two as never)).toBe(
      "Evidence · the succession report · 2 rows qualify, so none is recommended",
    );
  });
});
