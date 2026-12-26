import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { InsiderAmendments } from "../InsiderAmendments";

// The Insider amendments panel (R8-A / R8-B) over mocked hooks. The rows are the shapes GET
// /admin/insider-amendments returns for the REAL filings the backend suite ingests
// (backend/tests/form4a_fixtures.py): the SKYT ambiguous pair (OWED — its sales sit inside the review horizon),
// the FLS cancellation the SYSTEM applied as the filer's correction, the AVAV grant-only void it applied with
// no signal effect, an AZTA keep the operator stacked over the system's application, the ELTP ambiguous 2012
// sale (unresolved — historical), and the RPAY clerical one. The gates: no decision fires on mount, LOUD only
// where a decision is owed, never "owed your decision" for a system application, and every action has its
// inverse beside it.

const FLS_ID = "e8ff1562-99a2-4402-a06c-994667aa6006";
const SKYT_ID = "531613b9-fe18-4850-a795-d256e12fbef4";

const base = {
  recorded_at: "2026-10-21T02:31:00+00:00",
  accepted: null,
  date_of_original_submission: null,
  remarks: null,
  footnotes: [] as string[],
  derivative_count: 0,
  verdict: null as string | null,
  why: "",
  original_accessions: [] as string[],
  voided_accessions: [] as string[],
  candidate_accessions: [] as string[],
  suppressing: [] as string[],
  amendment_rows: [] as unknown[],
  originals: [] as unknown[],
  decisions: [] as unknown[],
  undo_id: null as string | null,
  touches_buy: false,
  filing_url: null as string | null,
  signal_effect: true,
  auto_resolved: false,
  in_window: [] as string[],
  review: "owed",
  system_basis: null as string | null,
  in_review: false,
  unresolved: false,
  kept_rows: [] as string[],
  held: false,
  reading: null as string | null,
  passage: null as string | null,
};

const SKYT = {
  ...base,
  security_id: SKYT_ID,
  ticker: "SKYT",
  accession: "0001856680-26-000016",
  filed: "2026-03-23",
  owners: ["Manko Steve"],
  disposition: "ambiguous",
  method: "orig_date_owner",
  status: "pending",
  review: "owed",
  in_review: true,
  why: "2 different Form 4s by the owner were filed 2026-03-18 — which one this amends is the operator's call",
  candidate_accessions: ["0001856680-26-000010", "0001856680-26-000013"],
};

const FLS = {
  ...base,
  security_id: FLS_ID,
  ticker: "FLS",
  accession: "0001628280-26-037326",
  filed: "2026-05-21",
  owners: ["McMurray Michael C."],
  footnotes: [
    "The Reporting Person's previously reported sale on May 18, 2026 was cancelled by the Reporting Person's broker within the settlement window.",
  ],
  disposition: "void",
  method: "orig_date_owner",
  status: "applied",
  verdict: "apply",
  review: "auto",
  auto_resolved: true,
  system_basis: "system:filer-correction",
  original_accessions: ["0001628280-26-035913"],
  candidate_accessions: ["0001628280-26-035913"],
  suppressing: ["0001628280-26-035913"],
  originals: [
    {
      accession: "0001628280-26-035913",
      role: "original",
      rows: [
        {
          seq: 0,
          insider_name: "McMurray Michael C.",
          txn_code: "P",
          txn_date: "2026-05-18",
          shares: 2500,
          price: 65.71,
          usd: 164275,
        },
      ],
    },
  ],
  touches_buy: true,
  in_window: ["P"],
  filing_url: "https://www.sec.gov/Archives/edgar/data/30625/000162828026037326/",
};

const AVAV_AUTO = {
  ...base,
  security_id: "6f1c3a52-7d0e-4c3b-9d7a-2b8e5f4a1c90",
  ticker: "AVAV",
  accession: "0001538012-26-000006",
  filed: "2026-07-15",
  owners: ["Nawabi Wahid"],
  disposition: "void",
  method: "orig_date_owner",
  status: "applied",
  verdict: "apply",
  review: "auto",
  signal_effect: false,
  auto_resolved: true,
  system_basis: "system:no-signal-effect",
  original_accessions: ["0001538012-26-000004"],
  suppressing: ["0001538012-26-000004"],
};

const AZTA_KEPT = {
  ...base,
  security_id: "d3fe8a2f-1cca-41af-a07b-fd7ae45fbaad",
  ticker: "AZTA",
  accession: "0001193125-25-282945",
  filed: "2025-11-14",
  owners: ["Lin"],
  disposition: "void",
  method: "orig_date_owner",
  status: "kept",
  verdict: "keep",
  review: "decided",
  undo_id: "9a1d2c3e-0000-4000-8000-000000000001",
  decisions: [
    {
      id: "9a1d2c3e-0000-4000-8000-000000000000",
      action: "apply",
      reason: "the filer's own amendment",
      basis: "system:filer-correction",
      recorded_at: "2026-10-21T02:31:00+00:00",
      standing: true,
    },
    {
      id: "9a1d2c3e-0000-4000-8000-000000000001",
      action: "keep",
      reason: "only attaches a power of attorney",
      basis: "operator:keep",
      recorded_at: "2026-10-21T14:00:00+00:00",
      standing: true,
    },
  ],
};

const ELTP = {
  ...base,
  security_id: "0b8e7a51-3e1d-4c6f-9a2b-5d7c8e9f0a1b",
  ticker: "ELTP",
  accession: "0001465825-12-000008",
  filed: "2012-02-08",
  owners: ["POTTI RAM"],
  disposition: "ambiguous",
  method: "orig_date_owner",
  status: "pending",
  review: "historical",
  candidate_accessions: ["0001465825-12-000004", "0001465825-12-000005"],
};

const RPAY = {
  ...base,
  security_id: "28d0e407-b6b3-4630-997c-64d2c734c243",
  ticker: "RPAY",
  accession: "0001104659-26-041960",
  filed: "2026-04-10",
  owners: ["Forager Fund, L.P."],
  disposition: "clerical",
  method: "orig_date_owner",
  status: "inert",
  review: "inert",
  signal_effect: false,
};

const h = vi.hoisted(() => ({
  q: {} as Record<string, unknown>,
  apply: {} as Record<string, unknown>,
  keep: {} as Record<string, unknown>,
  add: {} as Record<string, unknown>,
  link: {} as Record<string, unknown>,
  revoke: {} as Record<string, unknown>,
  undoPick: {} as Record<string, unknown>,
}));

vi.mock("../../api/hooks", () => ({
  useInsiderAmendments: () => h.q,
  useApplyAmendment: () => h.apply,
  useKeepOriginal: () => h.keep,
  useAddToOriginal: () => h.add,
  useLinkAmendment: () => h.link,
  useRevokeAmendmentDecision: () => h.revoke,
  useUndoSystemPick: () => h.undoPick,
}));

const m = () => ({ mutate: vi.fn(), isPending: false, isError: false, error: null });
const mutate = (x: Record<string, unknown>) => x.mutate as ReturnType<typeof vi.fn>;

const EMPTY = { owed: [], auto: [], decided: [], historical: [], queued: [], inert: [], total: 0 };

// the review line prod holds (backend/tests/app/test_admin_insider_amendments_api.py, the 2026-06-10 edition)
const LINE = { review_horizon_days: null, review_edges: { P: "2025-11-12", S: "2026-02-10" }, review_anchor: "2026-06-10" };

function serve(data: Record<string, unknown>) {
  h.q = { data: { ...EMPTY, ...LINE, ...data }, isError: false, error: null };
}

beforeEach(() => {
  h.apply = m();
  h.keep = m();
  h.add = m();
  h.link = m();
  h.revoke = m();
  h.undoPick = m();
  serve({
    owed: [SKYT],
    auto: [FLS, AVAV_AUTO],
    decided: [AZTA_KEPT],
    historical: [ELTP],
    inert: [RPAY],
    total: 6,
  });
});

describe("InsiderAmendments", () => {
  it("renders nothing when no amendment is stored", () => {
    serve(EMPTY);
    const { container } = render(<InsiderAmendments />);
    expect(container).toBeEmptyDOMElement();
  });

  it("is LOUD only for what is owed a decision, and fires nothing on mount", () => {
    render(<InsiderAmendments />);
    const owed = screen.getByTestId("adm-amend-owed");
    // the count is loud in the card title only; no loud line repeats it over the list
    expect(screen.getByTestId("adm-amend-owed-count")).toHaveTextContent("1 owed");
    expect(screen.getByTestId("adm-amend-owed-count")).toHaveClass("adm-loud");
    expect(owed).not.toHaveTextContent("owed your decision");
    expect(within(owed).getAllByTestId("adm-amend-row")).toHaveLength(1);
    // the quiet buckets are collapsed lists, still present (#9)
    for (const id of ["adm-amend-auto", "adm-amend-decided", "adm-amend-historical", "adm-amend-inert"]) {
      expect(screen.getByTestId(id)).not.toHaveAttribute("open");
    }
    expect(screen.getByTestId("adm-amend-auto")).toHaveTextContent(
      "2 resolved automatically — the filer's own correction applied",
    );
    expect(screen.getByTestId("adm-amend-inert")).toHaveTextContent("1 with nothing to apply");
    for (const mm of [h.apply, h.keep, h.add, h.link, h.revoke]) {
      expect(mutate(mm)).not.toHaveBeenCalled();
    }
  });

  it("never says 'owed your decision' about a system application", () => {
    render(<InsiderAmendments />);
    const auto = screen.getByTestId("adm-amend-auto");
    expect(auto).not.toHaveTextContent(/owed/i);
    expect(within(screen.getByTestId("adm-amend-owed")).queryByText(/FLS|AVAV/)).toBeNull();
  });

  it("asks the operator to pick the original of an ambiguous amendment — and changes nothing until then", async () => {
    render(<InsiderAmendments />);
    const row = screen.getAllByTestId("adm-amend-row")[0];
    expect(row).toHaveTextContent("Several Form 4s could be the one this amends");
    expect(row).toHaveTextContent("Nothing changes until you do.");
    expect(within(row).queryByRole("button", { name: "Use the correction" })).toBeNull();
    await userEvent.click(within(row).getByRole("button", { name: "Link to 0001856680-26-000013" }));
    expect(mutate(h.link)).toHaveBeenCalledWith({
      securityId: SKYT_ID,
      accession: SKYT.accession,
      target: "0001856680-26-000013",
    });
  });

  it("lists each system application with its basis, its evidence and Keep original as its Undo", async () => {
    render(<InsiderAmendments />);
    const [fls, avav] = within(screen.getByTestId("adm-amend-auto")).getAllByTestId("adm-amend-auto-row");
    expect(fls).toHaveTextContent("applied by the system — the filer's own amendment, resolved to the Form 4 it amends");
    expect(fls).toHaveTextContent("suppressing 0001628280-26-035913");
    // the evidence beside it: the filer's footnote and the original's rows
    expect(fls).toHaveTextContent("cancelled by the Reporting Person's broker");
    expect(fls).toHaveTextContent("P 2026-05-18 · 2,500 @ $65.71 = $164,275");
    expect(within(fls).getByRole("link", { name: "0001628280-26-037326" })).toHaveAttribute("href", FLS.filing_url);
    // a settled item in today's window is not loud (honest loudness)
    expect(within(fls).queryByTestId("adm-amend-in-window")).toBeNull();
    expect(avav).toHaveTextContent("applied by the system — it changes no buy or sale a call signal reads");
    await userEvent.click(within(fls).getByRole("button", { name: "Keep the original" }));
    expect(mutate(h.keep)).toHaveBeenCalledWith({ securityId: FLS_ID, accession: FLS.accession });
    expect(mutate(h.revoke)).not.toHaveBeenCalled(); // the system's record is never revoked as "the Undo"
  });

  it("says when an earlier amendment still counts, names it, and offers the correction there", async () => {
    render(<InsiderAmendments />);
    expect(screen.queryByTestId("adm-amend-earlier-stands")).toBeNull();
    const earlier = "0000000000-26-000002";
    const flagged = {
      ...AVAV_AUTO,
      ticker: "DEVCO",
      disposition: "restatement",
      earlier_still_counting: [earlier],
      actions: [{ action: "apply" }, { action: "keep" }],
    };
    // a trade-for-trade correction already applies, so its card offers no "Use the correction"
    const correction = { ...flagged, accession: "0000000000-26-000009", actions: [{ action: "keep" }] };
    serve({ auto: [FLS, flagged, correction], total: 3 });
    render(<InsiderAmendments />);
    const auto = screen.getAllByTestId("adm-amend-auto").at(-1)!;
    expect(auto).toHaveTextContent("2 with an earlier amendment still counting");
    const [fls, row, applied] = within(auto).getAllByTestId("adm-amend-auto-row");
    expect(within(fls).queryByTestId("adm-amend-earlier-stands")).toBeNull();
    expect(within(fls).queryByRole("button", { name: "Use the correction" })).toBeNull();
    expect(within(applied).queryByRole("button", { name: "Use the correction" })).toBeNull();
    expect(within(row).getByTestId("adm-amend-earlier-stands")).toHaveTextContent(
      `The trades left in ${earlier} still count beside this one's.`,
    );
    expect(within(row).getByTestId("adm-amend-earlier-stands")).toHaveTextContent(
      "To settle it: choose one: Use the correction here replaces",
    );
    // the text names only what the card offers
    const only = within(applied).getByTestId("adm-amend-earlier-stands");
    expect(only).toHaveTextContent(
      "To settle it: Keep the original on the earlier amendment sets that one aside",
    );
    expect(only).not.toHaveTextContent("Use the correction");
    expect(only).not.toHaveTextContent("choose one");
    await userEvent.click(within(row).getByRole("button", { name: "Use the correction" }));
    expect(mutate(h.apply)).toHaveBeenCalledWith({ securityId: flagged.security_id, accession: flagged.accession });
  });

  it("keeps the inverse beside a decision: Undo of a keep restores the filer's amendment", async () => {
    render(<InsiderAmendments />);
    const decided = screen.getByTestId("adm-amend-decided");
    expect(decided).toHaveTextContent("original kept by you — Undo restores the system's resolution");
    await userEvent.click(within(decided).getByRole("button", { name: "Undo" }));
    expect(mutate(h.revoke)).toHaveBeenCalledWith({ decisionId: AZTA_KEPT.undo_id });
  });

  it("lists an old ambiguous amendment as unresolved — historical, grayed, and still linkable", async () => {
    render(<InsiderAmendments />);
    const hist = screen.getByTestId("adm-amend-historical");
    expect(hist).toHaveClass("adm-grayed");
    expect(hist).toHaveTextContent("1 unresolved — historical (no call reads these rows)");
    expect(hist).toHaveTextContent(
      "older than any live call or edition page reads (buys before 2025-11-12, sales before 2026-02-10: the earliest edition night, 2026-06-10, less each signal's read window)",
    );
    const row = within(hist).getByTestId("adm-amend-historical-row");
    await userEvent.click(within(row).getByRole("button", { name: "Link to 0001465825-12-000005" }));
    expect(mutate(h.link)).toHaveBeenCalledWith({
      securityId: ELTP.security_id,
      accession: ELTP.accession,
      target: "0001465825-12-000005",
    });
  });

  it("tags an owed item inside today's window, and offers Apply / Keep on one the operator took back", async () => {
    const takenBack = {
      ...FLS,
      status: "pending",
      verdict: null,
      review: "owed",
      auto_resolved: false,
      system_basis: null,
    };
    serve({ owed: [takenBack, SKYT], total: 2 });
    render(<InsiderAmendments />);
    const [fls, skyt] = screen.getAllByTestId("adm-amend-row");
    expect(within(fls).getByTestId("adm-amend-in-window")).toHaveTextContent(
      "in today's P signal window — can move tonight's call",
    );
    expect(within(skyt).queryByTestId("adm-amend-in-window")).toBeNull();
    expect(fls).toHaveTextContent("Suppressing 0001628280-26-035913 from every call until you decide.");
    await userEvent.click(within(fls).getByRole("button", { name: "Use the correction" }));
    expect(mutate(h.apply)).toHaveBeenCalledWith({ securityId: FLS_ID, accession: FLS.accession });
    // a zero-row 4/A has nothing to add
    expect(within(fls).queryByRole("button", { name: "Add to the original" })).toBeNull();
  });

  it("marks the original rows an applied 4/A does not account for as standing (MRCY's sales)", () => {
    const MRCY = {
      ...AVAV_AUTO,
      ticker: "MRCY",
      accession: "0001049521-26-000071",
      disposition: "partial",
      original_accessions: ["0001049521-26-000054"],
      suppressing: [],
      kept_rows: ["0001049521-26-000054#0", "0001049521-26-000054#1"],
      amendment_rows: [{ seq: 0, txn_code: "A", txn_date: "2026-08-17", shares: 2882, price: 0, usd: 0 }],
      originals: [
        {
          accession: "0001049521-26-000054",
          role: "original",
          rows: [
            { seq: 0, txn_code: "S", txn_date: "2026-08-17", shares: 404, price: 109.95, usd: 44420 },
            { seq: 1, txn_code: "S", txn_date: "2026-08-18", shares: 494, price: 111.36, usd: 55010 },
          ],
        },
      ],
    };
    serve({ auto: [MRCY], total: 1 });
    render(<InsiderAmendments />);
    const row = within(screen.getByTestId("adm-amend-auto")).getByTestId("adm-amend-auto-row");
    expect(within(row).getAllByTestId("adm-amend-row-stands")).toHaveLength(2);
    expect(row).toHaveTextContent("stands (this 4/A does not account for it)");
  });

  it("lists a zero-row 4/A kept as filed with Use the correction as its inverse", async () => {
    const SMR = {
      ...AVAV_AUTO,
      ticker: "SMR",
      accession: "0001922054-26-000007",
      status: "kept",
      verdict: "keep",
      system_basis: "system:no-retraction",
      reading: "no_retraction",
      suppressing: [],
    };
    serve({ auto: [SMR], total: 1 });
    render(<InsiderAmendments />);
    const row = within(screen.getByTestId("adm-amend-auto")).getByTestId("adm-amend-auto-row");
    expect(row).toHaveTextContent("kept as filed by the system — this zero-row 4/A retracts nothing");
    expect(within(row).queryByRole("button", { name: "Keep the original" })).toBeNull();
    await userEvent.click(within(row).getByRole("button", { name: "Use the correction" }));
    expect(mutate(h.apply)).toHaveBeenCalledWith({ securityId: SMR.security_id, accession: SMR.accession });
  });

  it("shows the filer's words that settled an applied correction", () => {
    const IBKR = {
      ...AVAV_AUTO,
      ticker: "IBKR",
      accession: "0001381197-25-000139",
      disposition: "partial",
      reading: "add",
      passage: "filed to include shares sold on September 19, 2025, inadvertently excluded",
      suppressing: [],
    };
    serve({ auto: [IBKR], total: 1 });
    render(<InsiderAmendments />);
    expect(screen.getByTestId("adm-amend-passage")).toHaveTextContent(
      "Read as: the filer's words ADD a trade it left out — “filed to include shares sold",
    );
  });

  it("asks about a held void: the original stands, Use the correction or Keep the original", () => {
    const FIGR = {
      ...base,
      security_id: "c49dd57b-a0b2-4ebe-a035-5c854cc7024a",
      ticker: "FIGR",
      accession: "0001493152-25-024508",
      filed: "2025-11-20",
      owners: ["Tannenbaum Michael Benjamin"],
      disposition: "void",
      method: "orig_date_owner",
      status: "kept",
      verdict: "keep",
      review: "owed",
      held: true,
      system_basis: "system:held",
    };
    serve({ owed: [FIGR], total: 1 });
    render(<InsiderAmendments />);
    const row = screen.getAllByTestId("adm-amend-row")[0];
    expect(row).toHaveTextContent("retract a trade, but the original holds several");
    expect(within(row).getByRole("button", { name: "Use the correction" })).toBeEnabled();
    expect(within(row).getByRole("button", { name: "Keep the original" })).toBeEnabled();
    expect(within(row).queryByRole("button", { name: "Add to the original" })).toBeNull();
  });

  it("offers the three verdicts on an unresolved row match", async () => {
    const MRAM = {
      ...base,
      security_id: "1a2b3c4d-0000-4000-8000-00000000aaaa",
      ticker: "MRAM",
      accession: "0001628280-26-047722",
      filed: "2026-07-08",
      owners: ["Aggarwal Sanjeev"],
      disposition: "restatement",
      method: "orig_date_owner",
      status: "pending",
      review: "owed",
      unresolved: true,
      in_review: true,
      original_accessions: ["0001628280-26-047404"],
      candidate_accessions: ["0001628280-26-047404"],
      kept_rows: ["0001628280-26-047404#0"],
    };
    serve({ owed: [MRAM], historical: [{ ...MRAM, accession: "0001628280-26-047720", review: "historical" }], total: 2 });
    render(<InsiderAmendments />);
    const row = screen.getAllByTestId("adm-amend-row")[0];
    expect(row).toHaveTextContent("the filer's words neither fix nor add");
    expect(row).toHaveTextContent("The original stands until you decide.");
    expect(within(row).queryByRole("button", { name: /Link to/ })).toBeNull();
    await userEvent.click(within(row).getByRole("button", { name: "Use the correction" }));
    expect(mutate(h.apply)).toHaveBeenCalledWith({ securityId: MRAM.security_id, accession: MRAM.accession });
    await userEvent.click(within(row).getByRole("button", { name: "Add to the original" }));
    expect(mutate(h.add)).toHaveBeenCalledWith({ securityId: MRAM.security_id, accession: MRAM.accession });
    // a historical unresolved one offers Apply / Keep, never a Link to its own original
    const hist = within(screen.getByTestId("adm-amend-historical")).getByTestId("adm-amend-historical-row");
    expect(within(hist).queryByRole("button", { name: /Link to/ })).toBeNull();
    await userEvent.click(within(hist).getByRole("button", { name: "Keep the original" }));
    expect(mutate(h.keep)).toHaveBeenCalledWith({ securityId: MRAM.security_id, accession: "0001628280-26-047720" });
  });

  // --- the plain-English card (2026-10-24) — the shapes the backend returns for the REAL filings
  // (backend/tests/app/test_admin_insider_amendments_api.py: HROW's pick, YYAI's three verdicts)

  const HROW_ID = "7c0e3a31-2b5e-4f5c-9d61-0f3f6d0e1a77";
  const HROW_PICKED = {
    ...base,
    security_id: HROW_ID,
    ticker: "HROW",
    accession: "0001641172-25-010338",
    filed: "2025-05-14",
    owners: ["Opaleye Management Inc."],
    owner_name: "Opaleye Management Inc.",
    owner_role: "10% owner",
    disposition: "clerical",
    method: "system",
    status: "inert",
    review: "auto",
    candidate_accessions: ["0001493152-25-011028", "0001641172-25-000741"],
    trades: [
      {
        txn_code: "S",
        trades: 1,
        shares: 5000,
        price_low: 29.64,
        price_high: 29.64,
        first_date: "2025-03-18",
        last_date: "2025-03-18",
        usd: 148200,
      },
    ],
    usd_total: 148200,
    changes_no_call: true,
    pick: {
      target: "0001493152-25-011028",
      filed: "2025-03-20",
      disposition: "clerical",
      rows: 1,
      matched_rows: 1,
      standing: true,
    },
    actions: [{ action: "undo_pick", target: null, disposition: null, removes: [], adds: [], changes_call: false }],
  };

  it("says what the filer did, with 'This changes no call.' first, and the system's pick with its Undo", async () => {
    serve({ auto: [HROW_PICKED], total: 1 });
    render(<InsiderAmendments />);
    const row = within(screen.getByTestId("adm-amend-auto")).getByTestId("adm-amend-auto-row");
    const plain = within(row).getByTestId("adm-amend-plain");
    expect(plain.firstElementChild).toHaveAttribute("data-testid", "adm-amend-no-call"); // FIRST
    expect(plain).toHaveTextContent(
      "This changes no call. Opaleye Management Inc. (10% owner) sold 5,000 shares at $29.64 on 2025-03-18 ($148,200), per this correction filed 2025-05-14.",
    );
    expect(within(row).getByTestId("adm-amend-pick")).toHaveTextContent(
      "The system picked the Form 4 filed 2025-03-20: every one of this 4/A's 1 trade(s) matches it by shares and price, and no other filing's do.",
    );
    // nothing applies against an identical filing: no Keep the original, only the pick's own Undo
    expect(within(row).queryByRole("button", { name: "Keep the original" })).toBeNull();
    expect(within(row).getByTestId("adm-amend-effect")).toHaveTextContent(
      "Back to undecided: no filing is picked, and every candidate's trades stand as filed. No buy or sale the calls read changes.",
    );
    // the accession numbers stay on the card, secondary
    expect(within(row).getByTestId("adm-amend-ref")).toHaveTextContent("Form 4/A 0001641172-25-010338");
    await userEvent.click(within(row).getByRole("button", { name: "Undo the system's pick" }));
    expect(mutate(h.undoPick)).toHaveBeenCalledWith({ securityId: HROW_ID, accession: HROW_PICKED.accession });
  });

  it("says, per button, what each verdict does to the calls (YYAI)", () => {
    const P_ORIG = [
      { seq: 0, insider_name: "Belfiore Michael Anthony", txn_code: "P", txn_date: "2025-10-08", shares: 3192905, price: 0.3205, usd: 1023326 },
      { seq: 1, insider_name: "Belfiore Michael Anthony", txn_code: "P", txn_date: "2025-10-10", shares: 20190, price: 0.188, usd: 3796 },
    ];
    const P_NEW = { seq: 1, insider_name: "Belfiore Michael Anthony", txn_code: "P", txn_date: "2025-10-27", shares: 6133, price: 2.91, usd: 17847 };
    const YYAI = {
      ...base,
      security_id: "f0a5b2c1-0000-4000-8000-00000000yyai",
      ticker: "YYAI",
      accession: "0002091629-25-000011",
      filed: "2025-10-30",
      owners: ["Belfiore Michael Anthony"],
      owner_name: "Belfiore Michael Anthony",
      owner_role: "10% owner",
      disposition: "addition",
      method: "orig_date_owner",
      status: "pending",
      review: "owed",
      unresolved: true,
      in_review: true,
      changes_no_call: false,
      trades: [
        { txn_code: "P", trades: 1, shares: 6133, price_low: 2.91, price_high: 2.91, first_date: "2025-10-27", last_date: "2025-10-27", usd: 17847.03 },
        { txn_code: "A", trades: 1, shares: 64642, price_low: 0, price_high: 0, first_date: "2025-10-27", last_date: "2025-10-27", usd: 0 },
      ],
      usd_total: 17847.03,
      actions: [
        { action: "apply", removes: P_ORIG, adds: [P_NEW], changes_call: true },
        { action: "keep", removes: [], adds: [], changes_call: false },
        { action: "add", removes: [], adds: [P_NEW], changes_call: true },
      ],
    };
    serve({ owed: [YYAI], total: 1 });
    render(<InsiderAmendments />);
    const row = screen.getAllByTestId("adm-amend-row")[0];
    expect(within(row).queryByTestId("adm-amend-no-call")).toBeNull(); // an answer here can change a call
    expect(within(row).getByTestId("adm-amend-sentence")).toHaveTextContent(
      "Belfiore Michael Anthony (10% owner) bought 6,133 shares at $2.91 on 2025-10-27 ($17,847); received 64,642 shares as a grant or award on 2025-10-27, per this correction filed 2025-10-30.",
    );
    const [use, keepLine, addLine] = within(row).getAllByTestId("adm-amend-effect");
    expect(use).toHaveTextContent(
      "Use the 4/A's trades in place of the whole original. The calls stop reading 2 buys (3,213,095 shares, 2025-10-08 to 2025-10-10) and read a buy of 6,133 shares at $2.91 on 2025-10-27 instead. This can change a call.",
    );
    expect(keepLine).toHaveTextContent("Ignore the 4/A; the original stands as filed. No buy or sale the calls read changes.");
    expect(addLine).toHaveTextContent(
      "Keep every original trade and add the 4/A's trades beside them. The calls read a buy of 6,133 shares at $2.91 on 2025-10-27. This can change a call.",
    );
  });

  it("words each candidate of an ambiguous amendment by its filing date and how many trades match it", () => {
    const CVNA_ID = "a1b2c3d4-0000-4000-8000-00000000cvna";
    const CVNA = {
      ...base,
      security_id: CVNA_ID,
      ticker: "CVNA",
      accession: "0001690820-25-000275",
      filed: "2025-07-10",
      owners: ["GARCIA ERNEST C. III"],
      owner_name: "GARCIA ERNEST C. III",
      disposition: "ambiguous",
      method: "orig_date_owner",
      status: "pending",
      review: "owed",
      in_review: true,
      changes_no_call: false,
      candidate_accessions: ["0001690820-25-000271", "0001690820-25-000273"],
      // the real 4/A's 28 sales, summed (backend domain.insider_amendment_cards.trade_groups on the fixture)
      trades: [
        { txn_code: "S", trades: 28, shares: 9904, price_low: 343.43, price_high: 359.73, first_date: "2025-07-08", last_date: "2025-07-08", usd: 3453874.42 },
      ],
      usd_total: 3453874.42,
      originals: [
        { accession: "0001690820-25-000271", role: "candidate", filed: "2025-07-10", rows: [], trades: [], matched_rows: 28 },
        { accession: "0001690820-25-000273", role: "candidate", filed: "2025-07-10", rows: [], trades: [], matched_rows: 0 },
      ],
      actions: [
        { action: "link", target: "0001690820-25-000271", disposition: "correction", removes: [], adds: [], changes_call: false },
        { action: "link", target: "0001690820-25-000273", disposition: "addition", removes: [], adds: [], changes_call: false },
      ],
    };
    serve({ owed: [CVNA], total: 1 });
    render(<InsiderAmendments />);
    const row = screen.getAllByTestId("adm-amend-row")[0];
    expect(within(row).getByTestId("adm-amend-sentence")).toHaveTextContent(
      "GARCIA ERNEST C. III sold 9,904 shares in 28 trades at $343.43–$359.73 on 2025-07-08 ($3,453,874), per this correction filed 2025-07-10.",
    );
    const [first, second] = within(row).getAllByTestId("adm-amend-effect");
    expect(first).toHaveTextContent(
      "The Form 4 filed 2025-07-10. 28 of the 4/A's 28 trade(s) match it by shares and price. Picking it changes nothing until you then choose what to do with it.",
    );
    expect(second).toHaveTextContent("0 of the 4/A's 28 trade(s) match it by shares and price.");
  });

  it("shows a queued backlog quietly until the nightly sweep applies it", () => {
    serve({ queued: [{ ...FLS, status: "pending", verdict: null, review: "queued", auto_resolved: false }], total: 1 });
    render(<InsiderAmendments />);
    expect(screen.queryByTestId("adm-amend-owed")).toBeNull();
    expect(screen.getByTestId("adm-amend-queued")).toHaveTextContent(
      "1 awaiting the system's application at the next nightly pass",
    );
  });
});

describe("InsiderAmendments — an owed item's evidence folds (docs/ADMIN.md, Layout)", () => {
  // the FLS cancellation, held for the steward instead of applied: a footnote, remarks, rows on both sides
  const OWED = {
    ...FLS,
    review: "owed",
    status: "pending",
    verdict: null,
    auto_resolved: false,
    system_basis: null,
    unresolved: true,
    disposition: "restatement",
    remarks: "Corrects the price in row 2.",
    amendment_rows: [{ seq: 0, txn_code: "P", txn_date: "2026-05-18", shares: 2500, price: 65.9, usd: 164750 }],
  };
  const folds = () => screen.getAllByTestId("adm-evidence") as HTMLDetailsElement[];

  it("keeps the header, the sentence and the choices in view and folds the rest behind a summary with counts", () => {
    serve({ owed: [OWED], total: 1 });
    render(<InsiderAmendments />);
    const row = screen.getByTestId("adm-amend-row");
    const [fold] = folds();
    expect(fold.tagName).toBe("DETAILS");
    expect(fold.open).toBe(false);
    expect(fold.querySelector("summary")).toHaveTextContent(
      "Evidence · remarks · 1 footnote · 1 row in this 4/A · 1 in the original · accession and filer",
    );
    // folded, never removed (#6): the filing line, the remarks, the footnote and both sides' rows are inside
    expect(fold).toContainElement(within(row).getByTestId("adm-amend-ref"));
    expect(fold).toContainElement(within(row).getByTestId("adm-amend-evidence"));
    expect(fold).toHaveTextContent("Remarks: “Corrects the price in row 2.”");
    expect(fold).toHaveTextContent("cancelled by the Reporting Person's broker");
    expect(fold).toHaveTextContent("P 2026-05-18 · 2,500 @ $65.71 = $164,275");
    // in view: what the filer did, and each choice with what it does
    expect(fold).not.toContainElement(within(row).getByTestId("adm-amend-plain"));
    const effects = within(row).getAllByTestId("adm-amend-effect");
    expect(effects).toHaveLength(3);
    for (const e of effects) expect(fold).not.toContainElement(e);
    expect(fold).not.toContainElement(within(row).getByRole("button", { name: "Use the correction" }));
  });

  it("the header carries the owed count and opens or closes every fold, and each fold stays its own toggle", async () => {
    serve({ owed: [OWED, { ...OWED, accession: "0001628280-26-037327" }], total: 2 });
    render(<InsiderAmendments />);
    expect(screen.getByTestId("adm-amend-owed-count")).toHaveTextContent("2 owed");
    const all = screen.getByTestId("adm-evidence-all");
    expect(all).toHaveTextContent("expand all evidence");
    expect(folds().map((f) => f.open)).toEqual([false, false]);

    await userEvent.click(all);
    expect(folds().map((f) => f.open)).toEqual([true, true]);
    expect(all).toHaveTextContent("collapse all evidence");
    // after an expand-all, one item still closes on its own
    await userEvent.click(folds()[0].querySelector("summary")!);
    expect(folds().map((f) => f.open)).toEqual([false, true]);

    await userEvent.click(all);
    expect(folds().map((f) => f.open)).toEqual([false, false]);
    expect(all).toHaveTextContent("expand all evidence");
  });

  it("a row list over 10 shows its first 10 and a toggle to all of them, and back", async () => {
    const rows = Array.from({ length: 12 }, (_, i) => ({
      seq: i,
      txn_code: "S",
      txn_date: "2026-05-18",
      shares: 100 + i,
      price: 10,
      usd: 1000 + 10 * i,
    }));
    serve({ owed: [{ ...OWED, originals: [{ accession: "0001628280-26-035913", role: "original", rows }] }], total: 1 });
    render(<InsiderAmendments />);
    const [fold] = folds();
    expect(fold.querySelector("summary")).toHaveTextContent("12 in the original");
    const sales = () => within(fold).getAllByRole("listitem").filter((li) => li.textContent?.startsWith("S "));
    expect(sales()).toHaveLength(10);
    const toggle = within(fold).getByTestId("adm-amend-rows-all");
    expect(toggle).toHaveTextContent("show all 12");
    await userEvent.click(toggle);
    expect(sales()).toHaveLength(12);
    expect(toggle).toHaveTextContent("show fewer");
    await userEvent.click(toggle);
    expect(sales()).toHaveLength(10);
    // a list that fits has no toggle: this 4/A's one row
    expect(within(fold).getAllByTestId("adm-amend-rows-all")).toHaveLength(1);
  });

  it("names several originals by their sum, and offers no toggle or count when nothing is owed", () => {
    const { unmount } = render(<InsiderAmendments />); // the default: SKYT owed, two candidates with no rows
    expect(folds()[0].querySelector("summary")).toHaveTextContent("Evidence · 0 rows in this 4/A · accession and filer");
    unmount();

    serve({
      owed: [
        {
          ...OWED,
          originals: [
            { accession: "0001628280-26-035913", role: "candidate", rows: OWED.originals[0].rows },
            { accession: "0001628280-26-035914", role: "candidate", rows: OWED.originals[0].rows },
          ],
        },
      ],
      total: 1,
    });
    const r = render(<InsiderAmendments />);
    expect(folds()[0].querySelector("summary")).toHaveTextContent("2 in 2 candidates");
    r.unmount();

    serve({ auto: [FLS], total: 1 });
    render(<InsiderAmendments />);
    expect(screen.queryByTestId("adm-evidence-all")).toBeNull();
    expect(screen.queryByTestId("adm-amend-owed-count")).toBeNull();
  });
});

describe("InsiderAmendments — filing dates that could not be read", () => {
  it("says so in the evidence, and only then", () => {
    serve({ owed: [{ ...SKYT, filing_dates_unread: true }], total: 1 });
    const r = render(<InsiderAmendments />);
    expect(screen.getByTestId("adm-amend-dates-unread")).toHaveTextContent("filing list on file could not be read");
    r.unmount();
    serve({ owed: [SKYT], total: 1 });
    render(<InsiderAmendments />);
    expect(screen.queryByTestId("adm-amend-dates-unread")).toBeNull();
  });
});
