import { cleanup, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

// The company drawer's sections, rendered straight from a `preload` as the Cockpit does: the scoring snapshot, the
// quiet lines under it, the identity block, the data-health notes, the setup bar and the two clocks.
// (The drawer through its hosts: CompanyDrawer.test.tsx, cockpit/__tests__/Cockpit.panel.test.tsx.)
vi.mock("../../api/hooks", () => ({
  useMemberPanel: () => ({ data: undefined, isLoading: false, isPending: false, isError: false, isPlaceholderData: false }),
  useDecisions: () => ({ data: [], isLoading: false, error: null }),
  useEpisodePriceWindow: () => ({ data: undefined, isLoading: false, isError: false }),
}));
vi.mock("../../scoreboard/PriceSparkline", () => ({ PriceSparkline: () => null }));

import type { MemberCallOut, MemberDisplaySignalsOut, ScoredMemberOut, UserCompanyValuesOut } from "../../api/hooks";
import { type AppClock, ClockProvider } from "../../clock";
import { bucketDef, type BucketKey } from "../../cockpit/buckets";
import { SETUP_STRENGTH_TOOLTIP } from "../../util/format";
import { cashAwaiting, company, noValue, sharesFromFiling } from "../../workbench/__tests__/userValues.fixtures";
import { CompanyDrawer } from "../CompanyDrawer";

const NIGHT = "2026-07-30";
const fig = (pips: number | null = null, value: number | null = null) => ({ pips, value, provenance: [] });

/** A scored company with every figure it can have; a test blanks or adds what it is about. */
const scored = (over: Record<string, unknown> = {}): ScoredMemberOut =>
  ({
    security_id: "s-acme",
    ticker: "ACME",
    name: "Acme Corp",
    sector: "Uranium",
    exchange: "NYSE",
    category: null,
    origin: "US",
    foreign_filer_form: null,
    instrument_kind: "equity",
    segment: "reactors",
    purity: fig(2, 38),
    runway: fig(3, 20),
    catalysts: fig(0, 0),
    dilution: fig(),
    market_cap: fig(null, 8e9),
    fit: "",
    unconfirmed_estimates: 0,
    ...over,
  }) as unknown as ScoredMemberOut;

interface Opts {
  scored?: ScoredMemberOut | null;
  call?: Record<string, unknown>;
  bucket?: BucketKey;
  values?: unknown;
  display?: MemberDisplaySignalsOut;
  asof?: string;
  clock?: AppClock;
}

function renderDrawer({ scored: sc = scored(), call, bucket = "quiet", values, display, asof = NIGHT, clock }: Opts = {}) {
  render(
    <ClockProvider value={clock ?? { currentNight: NIGHT, marketToday: NIGHT, actionDay: null, failed: false }}>
      <CompanyDrawer
        selection={{ thesisId: "t1", nameKey: "s-acme" }}
        asof={asof}
        nonModal
        onClose={() => {}}
        onSwitchCard={() => {}}
        preload={{
          thesisName: "A card",
          row: {
            member: {
              ticker: "ACME",
              role: "leader",
              security_id: "s-acme",
              segment: "reactors",
              conviction: null,
              authored_by: "operator_set",
            } as never,
            ordinal: 0,
            call: call ? ({ triggers: [], ...call } as unknown as MemberCallOut) : null,
            scored: sc,
            bucket,
          },
          def: bucketDef(bucket),
          display,
          sharedValues: values as UserCompanyValuesOut | undefined,
        }}
      />
    </ClockProvider>,
  );
  return screen.getByRole("complementary");
}

describe("CompanyDrawer: the quiet lines under the meters", () => {
  const lines = (d: HTMLElement) => [...d.querySelectorAll(".np-shared > div")].map((e) => e.textContent);
  const cashSet = () => sharesFromFiling({ fact_type: "cash_burn" });
  const PURITY = "Purity: not set yet (yours to set on the card's Build tab)";

  it("says a value awaits the steward", () => {
    const awaiting = { ...cashAwaiting(), fact_type: "shares_outstanding" };
    expect(lines(renderDrawer({ values: company(awaiting, cashSet()) }))).toEqual([
      "Share count: awaiting the steward",
    ]);
  });

  it("says a value the platform has not read, and nothing about the one it has", () => {
    expect(lines(renderDrawer({ values: company(sharesFromFiling(), noValue("cash_burn")) }))).toEqual([
      "Cash: no value yet (the platform has not read the filings)",
    ]);
  });

  it("says another reason in the server's own words, lower-cased", () => {
    const none = noValue("shares_outstanding", {
      reason: "no-annual-filing",
      label: "No value yet: no 10-K, 10-Q, 20-F or 40-F on EDGAR",
    });
    expect(lines(renderDrawer({ values: company(none, cashSet()) }))).toEqual([
      "Share count: no value yet (no 10-K, 10-Q, 20-F or 40-F on EDGAR)",
    ]);
  });

  it("gives a cash-generative company no line (it is not a gap)", () => {
    const generative = noValue("cash_burn", {
      reason: "cash-generative",
      label: "Runway does not apply: the company generated cash",
    });
    expect(lines(renderDrawer({ values: company(sharesFromFiling(), generative) }))).toEqual([]);
  });

  it("says a newer filing is waiting beside an applied value", () => {
    const shares = sharesFromFiling({
      pending: { event_date: "2026-12-31", line: "A newer filing (dated Dec 31, 2026) is awaiting the steward" },
    });
    expect(lines(renderDrawer({ values: company(shares, cashSet()) }))).toEqual([
      "Share count: a newer filing (dated Dec 31, 2026) is awaiting the steward",
    ]);
  });

  it("asks for a blank purity, and draws no block at all when nothing applies", () => {
    const values = company(sharesFromFiling(), cashSet());
    expect(lines(renderDrawer({ scored: scored({ purity: fig() }), values }))).toEqual([PURITY]);
    cleanup();
    expect(renderDrawer({ values }).querySelector(".np-shared")).toBeNull();
  });

  it("guesses nothing about the shared values before their read lands", () => {
    expect(lines(renderDrawer({ scored: scored({ purity: fig() }) }))).toEqual([PURITY]);
  });

  it("asks a fund for no purity (it has none)", () => {
    expect(lines(renderDrawer({ scored: scored({ purity: fig(), instrument_kind: "etf" }) }))).toEqual([]);
  });

  it("says nothing of today's state on a dated view", () => {
    const d = renderDrawer({
      scored: scored({ purity: fig() }),
      values: company(noValue("shares_outstanding"), noValue("cash_burn")),
      asof: "2026-06-01",
    });
    expect(within(d).getByText("Scoring snapshot")).toBeInTheDocument();
    expect(d.querySelector(".np-shared")).toBeNull();
  });

  it("is gray text, never an alert, and never counts unconfirmed estimates", () => {
    const d = renderDrawer({
      scored: scored({ unconfirmed_estimates: 1 }),
      values: company(noValue("shares_outstanding"), noValue("cash_burn")),
    });
    expect(lines(d)).toHaveLength(2);
    expect(d.querySelector('.np-shared [role="alert"], .np-shared .np-thinflag, .np-shared .flag')).toBeNull();
    expect(d).not.toHaveTextContent(/unconfirmed estimate/);
  });
});

describe("CompanyDrawer: the runway", () => {
  const CAVEAT =
    "Last quarter's burn ($17.1M) is well below the year-to-date pace ($69.9M a quarter): runway reads 9.1 months at last quarter's pace and 2.2 months at the year-to-date pace.";
  const runway = (detail: Record<string, unknown>) => ({
    pips: 1,
    value: 9.1,
    provenance: [{ source: "10-q", ref: "https://www.sec.gov/x.htm", detail }],
  });
  const show = (r: unknown) => renderDrawer({ scored: scored({ runway: r }) });

  it("shows last quarter's pace, the year-to-date pace and the caveat", () => {
    show(runway({ ytd_quarterly_burn_usd: 69_943_025, ytd_runway_months: 2.2, pace_caveat: CAVEAT }));
    expect(screen.getByText("9.1 mo at last quarter's pace")).toBeInTheDocument();
    expect(screen.getByTestId("np-runway-pace")).toHaveTextContent(
      "Year-to-date pace: $69.9M burn a quarter, 2.2 mo of runway",
    );
    expect(screen.getByTestId("np-runway-caveat")).toHaveTextContent(CAVEAT);
  });

  it("speaks a yuan value's own currency, with its investment split", () => {
    show(
      runway({
        cash_usd: 1_200_000_000,
        quarterly_burn_usd: 50_000_000,
        currency: "CNY",
        investments_usd: 300_000_000,
        ytd_quarterly_burn_usd: 40_000_000,
      }),
    );
    expect(screen.getByTestId("np-runway-cash")).toHaveTextContent(
      "Cash CN¥1.2B, of which short-term investments CN¥300.0M; burn CN¥50.0M last quarter",
    );
    expect(screen.getByTestId("np-runway-pace")).toHaveTextContent("Year-to-date pace: CN¥40.0M burn a quarter");
  });

  it("shows no caveat for a steady quarter, and no pace line without a pace", () => {
    show(runway({ ytd_quarterly_burn_usd: 88_779_250, ytd_runway_months: 18.6 }));
    expect(screen.getByTestId("np-runway-pace")).toBeInTheDocument();
    expect(screen.queryByTestId("np-runway-caveat")).toBeNull();
    cleanup();
    show(runway({}));
    expect(screen.queryByTestId("np-runway-pace")).toBeNull();
  });

  it("reads n/a with the sentence where a runway means nothing, keeping the cash line", () => {
    const note =
      "Runway does not apply to this kind of company (a bank, insurer, broker, exchange, asset manager, lender or fund trust): its cash moves with customer money, loans or fund flows, not with spending.";
    show({
      pips: null,
      value: null,
      provenance: [
        { source: "10-q", ref: "https://www.sec.gov/x.htm", detail: { cash_usd: 12_000_000, quarterly_burn_usd: 3_000_000 } },
        { source: "computed", ref: "runway:not-applicable", detail: { note } },
      ],
    });
    expect(screen.getByTestId("np-runway-na")).toHaveTextContent(note);
    expect(screen.getByTestId("np-runway-cash")).toHaveTextContent("Cash $12.0M; burn $3.0M last quarter");
    expect(screen.queryByTestId("np-runway-pace")).toBeNull();
    expect(screen.getAllByText("n/a").length).toBeGreaterThan(0);
  });
});

describe("CompanyDrawer: the identity block and data-health notes", () => {
  const cell = (d: HTMLElement, key: string) =>
    [...d.querySelectorAll(".np-idgrid .cell")]
      .find((c) => c.querySelector(".k")?.textContent === key)
      ?.querySelector(".v")?.textContent;
  // one tape signal and no insider signal: what a foreign filer's payload looks like
  const tapeOnly = {
    security_id: "s-acme",
    ticker: "ACME",
    signals: [
      { kind: "vcp", label: "VCP", headline: null, metrics: [], events: [], basis: { source: "fact_price_eod", params: {} } },
    ],
  } as unknown as MemberDisplaySignalsOut;

  it("says a foreign filer files no Form 4, in Origin and beside its indicators", () => {
    const d = renderDrawer({ scored: scored({ origin: "Canada", foreign_filer_form: "40-F" }), display: tapeOnly });
    expect(cell(d, "Origin")).toBe("Canada · 40-F · no Form 4");
    expect(within(d).getByText("N/A — foreign filer (40-F), no Form 4 (§16-exempt)")).toBeInTheDocument();
  });

  it("keeps the filer tell when the origin is unknown", () => {
    const d = renderDrawer({ scored: scored({ origin: null, foreign_filer_form: "20-F" }), display: tapeOnly });
    expect(cell(d, "Origin")).toBe("20-F · no Form 4");
    expect(within(d).getByText("N/A — foreign filer (20-F), no Form 4 (§16-exempt)")).toBeInTheDocument();
  });

  const noSignals = { security_id: "s-acme", ticker: "ACME", signals: [] } as unknown as MemberDisplaySignalsOut;

  it("says a foreign filer files no Form 4 when it has no indicators at all, with no zero count", () => {
    const d = renderDrawer({ scored: scored({ foreign_filer_form: "20-F" }), display: noSignals });
    expect(within(d).getByText("N/A — foreign filer (20-F), no Form 4 (§16-exempt)")).toBeInTheDocument();
    expect(d.querySelector(".cd-slot-indicators .cd-sec-count")).toBeNull();
  });

  it("shows no indicators section for a domestic name with no indicators", () => {
    const d = renderDrawer({ display: noSignals });
    expect(d.querySelector(".cd-slot-indicators")).toBeNull();
  });

  it("leaves a domestic name's origin as it is, with no filer tell anywhere", () => {
    const d = renderDrawer({ display: tapeOnly });
    expect(cell(d, "Origin")).toBe("US");
    expect(d).not.toHaveTextContent(/no Form 4/);
  });

  it("shows 'Priced under' only when a resolved vendor symbol is set (never a blank row)", () => {
    expect(cell(renderDrawer({ scored: scored({ price_symbol: "ACMED" }) }), "Priced under")).toBe("ACMED");
    cleanup();
    expect(cell(renderDrawer({ scored: scored({ price_symbol: null }) }), "Priced under")).toBeUndefined();
  });

  it("warns of a thin price history only when the tape is starved", () => {
    expect(renderDrawer({ scored: scored({ thin_price_history: true }) })).toHaveTextContent(/thin price history/);
    cleanup();
    expect(renderDrawer({ scored: scored({ thin_price_history: false }) })).not.toHaveTextContent(/thin price history/);
  });

  it("notes a marked feed limitation quietly, its reason on hover, and nothing for an unmarked feed", () => {
    const why = "The vendor serves no history for this symbol: one bar (the current day) under every range";
    renderDrawer({ scored: scored({ price_feed_limitation: why }) });
    const note = screen.getByText("price history limited: vendor serves no history");
    expect(note.className).toBe("np-feednote"); // the gray note, not the amber warning
    expect(note).toHaveAttribute("title", why);
    cleanup();
    expect(renderDrawer({ scored: scored({ price_feed_limitation: null }) })).not.toHaveTextContent(
      /price history limited/,
    );
  });
});

describe("CompanyDrawer: the call", () => {
  const clocks = (d: HTMLElement) => [...d.querySelectorAll(".cd-clocks .clock-row .x")].map((e) => e.textContent);
  // 2026-07-30 is the night (a Thursday); Friday 07-31 is the day the user acts
  const live: AppClock = { currentNight: NIGHT, marketToday: "2026-07-31", actionDay: "2026-07-31", failed: false };
  const show = (call: Record<string, unknown>, clock?: AppClock) =>
    renderDrawer({ bucket: "armed", call: { verdict: "starter_entry", ...call }, clock });

  it("says the setup bar is no probability on hover, and never calls it confidence", () => {
    const d = show({ confidence: 0.7 });
    const bar = within(d).getByText("70%").closest(`[title]`);
    expect(bar).toHaveAttribute("title", SETUP_STRENGTH_TOOLTIP);
    expect(d).not.toHaveTextContent(/confidence/i);
  });

  it("says a fund in the ETFs link is a sleeve that never counts", () => {
    const d = renderDrawer({ bucket: "etfs", scored: scored({ instrument_kind: "etf" }) });
    expect(within(d).getByText("ETF sleeve — never counts toward the call.")).toBeInTheDocument();
  });

  it("counts both clocks from the action day on a live view", () => {
    expect(clocks(show({ arm_until: "2026-08-03", exit_by: "2026-09-01" }, live))).toEqual([
      "Entry window · confirmation clock · act within 3d",
      "Hold exit-by · conviction clock · 32d",
    ]);
  });

  it("reads a window ending on the action day 'act today', and one that ended on the night 'lapsed'", () => {
    expect(clocks(show({ arm_until: "2026-07-31", exit_by: "2026-07-31" }, live))).toEqual([
      "Entry window · confirmation clock · act today",
      "Hold exit-by · conviction clock · today",
    ]);
    cleanup();
    expect(clocks(show({ arm_until: "2026-07-30" }, live))).toEqual(["Entry window · confirmation clock · lapsed"]);
  });

  it("counts a past view from its own as-of: the same dates read a day longer", () => {
    const later: AppClock = { ...live, currentNight: "2026-08-14", marketToday: "2026-08-17", actionDay: "2026-08-17" };
    expect(clocks(show({ arm_until: "2026-08-03", exit_by: "2026-09-01" }, later))).toEqual([
      "Entry window · confirmation clock · act within 4d",
      "Hold exit-by · conviction clock · 33d",
    ]);
  });
});
