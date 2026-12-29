import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { Admin } from "../Admin";

// The Admin page over mocked hooks. The two invariant gates live here: the run trigger NEVER fires on
// mount (operator-initiated only — the mutate spy stays uncalled until the click), and loudness marks
// the exception (stale/unhealthy loud; current / never-begun / never-ran quiet).

const OK_RUN = {
  ran_at: "2026-07-17T22:30:01+00:00",
  finished_at: "2026-07-17T23:35:12+00:00",
  duration_s: 3911.0,
  asof: "2026-07-17",
  mode: "live",
  theses: 2,
  appended: 1,
  unchanged: 1,
  withheld: 0,
  errored: 0,
  transitions: 0,
  edgar_fetches: 88,
  healthy: true,
  problems: [] as string[],
  catch_up: false,
};

const FROZEN_RUN = {
  ...OK_RUN,
  ran_at: "2026-07-20T22:30:00+00:00",
  asof: "2026-07-20",
  appended: 0,
  unchanged: 2,
  edgar_fetches: 0,
  healthy: false,
  problems: ["FROZEN — 0 EDGAR fetches across 2 theses (the cache never refreshed)"],
};

// a late-wake --catch-up pass from BEFORE O5 (no completed count): the same 0 fetches as FROZEN_RUN, but
// healthy — the backend re-derives a pre-O5 artifact by the rule it ran under (a catch-up exempt) — and tagged
const CATCHUP_RUN = {
  ...OK_RUN,
  ran_at: "2026-09-10T03:05:00+00:00",
  asof: "2026-09-09",
  appended: 0,
  unchanged: 2,
  edgar_fetches: 0,
  catch_up: true,
};

const CLEAN_WINDOW = { missed: 0, missed_asofs: [] as string[], window_days: 10 };

// G5a — the price-tape panel as the artifact-sourced read serves it. Two rows on purpose: one ordinary
// name, and one with NO ticker (an unresolved/renamed member), which must still render — by id, never
// dropped (#9). The ids are synthetic fixtures, not real securities.
const TAPE_TWO_STALE = {
  asof: "2026-07-17",
  ran_at: "2026-07-17T22:30:01+00:00",
  stale_days: 5,
  fund_shares_stale_days: 7,
  stale: [
    {
      security_id: "11111111-1111-1111-1111-111111111111",
      ticker: "AAA",
      edge: "2026-06-30",
      thesis: "Thesis One",
      kind: "price",
    },
    {
      security_id: "22222222-2222-2222-2222-222222222222",
      ticker: null as string | null,
      edge: null as string | null,
      thesis: "Thesis Two",
      kind: "price",
    },
  ],
  newly_stale: ["AAA"],
};

// F1 — the same panel carrying BOTH feeds: the two price rows above plus one ETF sleeve whose
// fund-shares sampling stopped. The two kinds must render as separate blocks with separate copy,
// because the repairs differ.
const TAPE_BOTH_KINDS = {
  ...TAPE_TWO_STALE,
  stale: [
    ...TAPE_TWO_STALE.stale,
    {
      security_id: "33333333-3333-3333-3333-333333333333",
      ticker: "FUND" as string | null,
      edge: "2026-07-02" as string | null,
      thesis: "Thesis One",
      kind: "fund_shares",
    },
  ],
  newly_stale: ["FUND"],
};

// G5b — the panel carrying a CLOSED tape (a name that stopped trading — delisted/acquired/deregistered,
// closed_at set) alongside a plain feed-gap row (closed_at null). The two must render in SEPARATE blocks:
// the feed gap loud ("stale — repair"), the closed one quiet ("stopped trading"), and the closed name is
// NOT in newly_stale (it does not page — an expected event, #7/WB#3).
const TAPE_WITH_CLOSED = {
  ...TAPE_TWO_STALE,
  stale: [
    TAPE_TWO_STALE.stale[0], // AAA — a plain feed gap (closed_at absent)
    {
      security_id: "44444444-4444-4444-4444-444444444444",
      ticker: "GONE" as string | null,
      edge: "2026-06-30" as string | null,
      thesis: "Thesis One",
      kind: "price",
      closed_at: "2026-07-02" as string | null,
    },
  ],
  newly_stale: ["AAA"],
};

// T1 — the panel carrying a RENAMED repair row (EDGAR lists the company under another symbol, the VRME →
// OPNW shape) beside a plain feed-gap row. Both are loud repair rows; only the renamed one names EDGAR's
// symbols, and neither is in the quiet closed block.
const TAPE_WITH_RENAMED = {
  ...TAPE_TWO_STALE,
  stale: [
    TAPE_TWO_STALE.stale[0], // AAA — a plain feed gap (renamed absent)
    {
      security_id: "55555555-5555-5555-5555-555555555555",
      ticker: "VRME" as string | null,
      edge: "2026-10-06" as string | null,
      thesis: "Thesis One",
      kind: "price",
      closed_at: null as string | null,
      renamed: true,
      edgar_tickers: ["OPNW"] as string[] | null,
    },
  ],
  newly_stale: ["VRME"],
};

const STATUS_CURRENT = {
  record: {
    edge: "2026-07-17",
    today: "2026-07-20",
    expected_asof: "2026-07-17",
    days_behind: 0,
    stale: false,
    reason: "current — no scheduled run is missing",
    ...CLEAN_WINDOW,
  },
  last_run: OK_RUN,
  cron: { status: "healthy", detail: "last run asof 2026-07-17 (live)" },
};

const STATUS_STALE = {
  record: {
    edge: "2026-07-17",
    today: "2026-07-21",
    expected_asof: "2026-07-21",
    days_behind: 2,
    stale: true,
    reason: "2 expected run(s) behind — last expected as-of 2026-07-21",
    ...CLEAN_WINDOW,
  },
  last_run: OK_RUN,
  cron: { status: "stale", detail: "record edge 2026-07-17 is 2 expected run(s) behind" },
};

// the wrong-day shape: the edge (Thu 09-10) is CURRENT, but Tuesday has no call-of-record
const STATUS_GAPPY = {
  record: {
    edge: "2026-09-10",
    today: "2026-09-10",
    expected_asof: "2026-09-10",
    days_behind: 0,
    stale: false,
    reason: "current at the edge — but 1 of the last 10 scheduled run(s) have no call-of-record",
    missed: 1,
    missed_asofs: ["2026-09-08"],
    window_days: 10,
  },
  last_run: OK_RUN,
  cron: {
    status: "gappy",
    detail: "record has 1 hole(s) in the last 10 scheduled runs: 2026-09-08 — a run fired on the wrong day",
  },
};

// M1 — the PARTIAL shape (MEASURED 2026-10-12): the 22:30 pass recorded 4 of 12 theses and the VM died. Every
// night has SOME post-close row, so no night is a hole — judged per thesis, 10-12 is partial.
const STATUS_PARTIAL = {
  record: {
    edge: "2026-10-12",
    today: "2026-10-13",
    expected_asof: "2026-10-12",
    days_behind: 0,
    stale: false,
    reason:
      "current at the edge — but 1 of the last 10 scheduled night(s) are PARTIAL (not every thesis has a post-22:30 call-of-record)",
    ...CLEAN_WINDOW,
    partial_nights: [
      { asof: "2026-10-12", covered: 4, expected: 12, reconstructed_only: 0, daytime_only: 0, late: 0 },
    ],
  },
  last_run: OK_RUN,
  cron: {
    status: "gappy",
    detail: "1 PARTIAL night(s) — not every thesis has a post-22:30 call-of-record: 2026-10-12: 4 of 12 theses",
  },
};

// M1 — a pass IN FLIGHT inside its run timeout: not an alarm, and its own night is not judged yet
const STATUS_RUNNING = {
  record: { ...STATUS_PARTIAL.record, partial_nights: [], reason: "current — no scheduled run is missing" },
  last_run: OK_RUN,
  cron: { status: "running", detail: "a pass is running (started 2026-10-16 22:30 EDT, asof 2026-10-16)" },
};

// a window whose 09-29 / 09-30 were backfilled (pipeline.backfill, reconstructed rows): resolved, quiet
const STATUS_BACKFILLED = {
  record: {
    ...STATUS_PARTIAL.record,
    partial_nights: [],
    reason: "current — no scheduled run is missing",
    reconstructed_nights: [
      { asof: "2026-09-29", reconstructed: 12, expected: 12 },
      { asof: "2026-09-30", reconstructed: 12, expected: 12 },
    ],
  },
  last_run: OK_RUN,
  cron: { status: "healthy", detail: "last run asof 2026-10-02 (live) — 12 appended" },
};

// the MEASURED 2026-10-12 shape after the boot catch-up: every thesis has a post-close row (4 on time, 8 ONLY
// late — a late row still COVERS its night), so nothing is partial and the cron is healthy, yet the Scoreboard
// sets the late rows aside (L1), so each is a gap there. Two of the eight here (synthetic names); the second
// also carries the rarer shape the wire can hold — two late rows on one night.
const LATE_ONLY_NIGHTS = [
  {
    thesis_id: "66666666-6666-6666-6666-666666666666",
    thesis_name: "Thesis Alpha",
    asof: "2026-10-12",
    recorded_at: "2026-10-13T17:05:00-04:00",
    edgar_open: "2026-10-13T06:00:00-04:00",
    n_rows: 1,
  },
  {
    thesis_id: "77777777-7777-7777-7777-777777777777",
    thesis_name: "Thesis Beta",
    asof: "2026-10-12",
    recorded_at: "2026-10-13T17:13:00-04:00",
    edgar_open: "2026-10-13T06:00:00-04:00",
    n_rows: 2,
  },
];
const STATUS_LATE_ONLY = {
  record: {
    ...STATUS_PARTIAL.record,
    partial_nights: [],
    reason: "current — no scheduled run is missing",
    late_only_nights: LATE_ONLY_NIGHTS,
  },
  last_run: OK_RUN,
  cron: { status: "healthy", detail: "last run asof 2026-10-12 (live) — 4 appended" },
};

// M2 — a catch-up that left 4 theses alone (their on-time rows already stood)
const SKIPPED_RUN = { ...CATCHUP_RUN, appended: 8, unchanged: 0, skipped: 4 };

// G2c — the DAYTIME-ONLY shape: Tuesday's only call-of-record was written by a pre-open pass (on Monday's
// bars), and that night's post-close pass failed or never fired. The row EXISTS, so the edge reads current
// and the old membership test called the night covered. It is a hole, and a distinct one.
const STATUS_DAYTIME_ONLY = {
  ...STATUS_GAPPY,
  record: {
    ...STATUS_GAPPY.record,
    reason:
      "current at the edge — but 1 of the last 10 scheduled run(s) have no post-22:30 call-of-record (1 with a daytime row only)",
    daytime_only_asofs: ["2026-09-08"],
  },
};

const STATUS_NEVER = {
  record: {
    edge: null,
    today: "2026-07-20",
    expected_asof: "2026-07-20",
    days_behind: null,
    stale: false,
    reason: "the record has never begun — no call-of-record logged yet",
    ...CLEAN_WINDOW,
  },
  last_run: null,
  cron: { status: "never_ran", detail: "no daily run has been recorded yet" },
};

const BACKUP = {
  name: "alphadeck-20260721T143000.sql",
  bytes: 2048,
  created_at: "2026-07-21T14:30:00+00:00",
  labeled: false,
};
const BACKUP_LABELED = {
  name: "alphadeck-20260717T025757-pre-shares-backfill.sql",
  bytes: 5_242_880,
  created_at: "2026-07-17T02:57:57+00:00",
  labeled: true,
};

const h = vi.hoisted(() => ({
  status: {} as Record<string, unknown>,
  runs: {} as Record<string, unknown>,
  start: {} as Record<string, unknown>,
  job: {} as Record<string, unknown>,
  backups: {} as Record<string, unknown>,
  createBackup: {} as Record<string, unknown>,
  backupJob: {} as Record<string, unknown>,
  repair: {} as Record<string, unknown>,
  queue: {} as Record<string, unknown>,
  // the four panel reads the tab counts lift (useAdminOwed): empty by default, set per test
  amends: {} as Record<string, unknown>,
  holds: {} as Record<string, unknown>,
  splits: {} as Record<string, unknown>,
  onboarding: {} as Record<string, unknown>,
  // the Stale companies tab's read (its card's behavior is in StaleCompanies.test.tsx): nothing to decide by default
  stale: {} as Record<string, unknown>,
  // the Users tab's own read (its behavior is in Users.test.tsx): a small readout by default, set per test
  users: {} as Record<string, unknown>,
  // the Issues tab's read: nothing open by default, set per test
  issues: {} as Record<string, unknown>,
}));

// the company panel's body (its behavior is in CompanyFacts.test.tsx and FactsPanel.test.tsx), stubbed here
vi.mock("../CompanyFacts", () => ({ CompanyFacts: () => <div data-testid="cf-panel-body" /> }));

vi.mock("../../api/hooks", () => ({
  // the "Massive.com disagrees" card is its own read (VendorCheck.test.tsx); here it never answers
  useVendorDisagrees: () => ({ data: undefined, isLoading: true, isError: false, error: null }),
  useReplacedStewardValues: () => ({ data: undefined, isLoading: true, isError: false, error: null }),
  useShareAudit: () => ({ data: undefined, isLoading: true, isError: false, error: null }),
  useShareAuditRows: () => ({ data: undefined, isLoading: true, isError: false, error: null }),
  useRaiseAuditFindings: () => ({ mutate: () => {}, isPending: false, isError: false, data: undefined, error: null }),
  useAdminStatus: () => h.status,
  useAdminRuns: () => h.runs,
  // the Issues tab's read (its body's behavior is in IssuesTab.test.tsx): nothing open by default
  useAdminIssues: () => h.issues,
  // the Skipped filings card on the Issues tab (its behavior is in SkippedFilings.test.tsx): no pass yet
  useAdminSkips: () => ({
    data: { asof: null, started_at: null, partial: false, kinds: [] },
    isError: false,
    error: null,
  }),
  // the Failing fetches card on the Issues tab (FailingFetches.test.tsx): nothing failing
  useAdminFailingFetches: () => ({ data: { asof: "2099-01-02", passes_read: 1, rows: [] }, isError: false, error: null }),
  useAdminSkipRows: () => ({ data: undefined, isLoading: true, isError: false, error: null }),
  useStartDailyRun: () => h.start,
  useDailyRunJob: () => h.job,
  useBackups: () => h.backups,
  useCreateBackup: () => h.createBackup,
  useBackupJob: () => h.backupJob,
  // T2/Q8 — the price-feed repair writes (the panel's own behavior is in PriceFeedRepairs.test.tsx)
  useAdoptPriceSymbol: () => h.repair,
  useSetPriceSymbol: () => h.repair,
  useUndoPriceSymbolChange: () => h.repair,
  useAcknowledgeUnpriceable: () => h.repair,
  useRevokeAcknowledgment: () => h.repair,
  // T7 — the successor-CIK writes on the same panel
  useAdoptSuccessorCik: () => h.repair,
  useUndoCikChange: () => h.repair,
  // S31 — the predecessor links on the same panel (their behavior is in PredecessorLinks.test.tsx)
  useLinkPredecessor: () => h.repair,
  useUndoPredecessorLink: () => h.repair,
  useNoPredecessor: () => h.repair,
  useRevokeNoPredecessor: () => h.repair,
  // 0056 — the known feed limitations on the same panel
  useMarkLimitedHistory: () => h.repair,
  useUndoLimitedHistory: () => h.repair,
  // S28 PR 2 — the Company list conflicts actions (their behavior is in CompanyListConflicts.test.tsx)
  useAcknowledgeConflict: () => h.repair,
  useRevokeConflictAck: () => h.repair,
  useApplyConflictRename: () => h.repair,
  useUndoConflictRename: () => h.repair,
  // R8-A — the Insider amendments panel (its own behavior is in InsiderAmendments.test.tsx): empty here
  useInsiderAmendments: () => h.amends,
  useApplyAmendment: () => h.repair,
  useKeepOriginal: () => h.repair,
  useAddToOriginal: () => h.repair,
  useLinkAmendment: () => h.repair,
  useRevokeAmendmentDecision: () => h.repair,
  useUndoSystemPick: () => h.repair,
  // bad dates step 3 — the Held insider rows panel (its own behavior is in InsiderHolds.test.tsx): empty here
  useInsiderHolds: () => h.holds,
  useApproveHold: () => h.repair,
  useDismissHold: () => h.repair,
  useRevokeHoldDecision: () => h.repair,
  // the Insider history flags card (its own behavior is in InsiderHistoryFlags.test.tsx): none here
  useInsiderHistoryFlags: () => ({ data: { flags: [] }, isError: false, error: null }),
  useSetInsiderHistoryFlag: () => h.repair,
  useUndoInsiderHistoryFlag: () => h.repair,
  // split plan S1 — the Splits panel (its own behavior is in SplitList.test.tsx): empty here
  useDataFlags: () => ({ data: undefined, isError: false }),
  useSplitList: () => h.splits,
  useConfirmSplit: () => h.repair,
  useConfirmSplitValues: () => h.repair,
  useRejectSplit: () => h.repair,
  useRevokeSplit: () => h.repair,
  useRestoreSplit: () => h.repair,
  useDismissJump: () => h.repair,
  useUndoJumpDismissal: () => h.repair,
  // F1-5 — the unplaced filings' Dismiss and Undo (their behavior is in SplitList.test.tsx)
  useDismissUnplaced: () => h.repair,
  useUndoUnplacedDismissal: () => h.repair,
  // F2-2 — the Splits panel's "Add this split..." (its behavior is in SplitList.test.tsx)
  useAddSplit: () => h.repair,
  // X1 — the Onboarding panel (its own behavior is in Onboarding.test.tsx): an empty queue here
  useOnboarding: () => h.onboarding,
  useRetryOnboarding: () => h.repair,
  // V2 W4c — the Shared facts card (its own behavior is in SharedFacts.test.tsx): an empty queue here
  usePlatformQueue: () => h.queue,
  // the Stale companies card (its own behavior is in StaleCompanies.test.tsx): its read only, for the owed count
  useStaleCompanies: () => h.stale,
  // Fact Coverage and the decisions card have their own test files: closed and unread here
  PLATFORM_COVERAGE_PAGE: 50,
  usePlatformCoverage: () => ({ data: undefined, isError: false, error: null }),
  // the Facts & flags side panel and its held rows (their behavior is in FactsPanel.test.tsx): closed here
  useRecentCompanyWrites: () => [],
  useCompanyValues: () => ({ data: undefined, isLoading: false, isError: false, error: null }),
  useQueueDecisions: () => ({ data: undefined, isError: false, error: null }),
  useResolveSecurities: () => ({ data: undefined, isFetching: false, isError: false, error: null }),
  // the Users tab (its own behavior is in Users.test.tsx): its read, the signed-in account and the four writes
  useAdminUsers: () => h.users,
  useMe: () => ({ data: undefined }),
  useSetAdminUserDisabled: () => h.repair,
  useSetAdminUserRole: () => h.repair,
  useSetWorkspaceCaps: () => h.repair,
  useCreateAdminUser: () => h.repair,
  // the Model routing tab (its own behavior is in ModelRouting.test.tsx): its read and its two writes
  useLlmRoutes: () => ({
    data: { seams: [], providers: [], history: [], max_tokens_min: 1, max_tokens_max: 64000 },
    isError: false,
    error: null,
  }),
  useSetLlmRoute: () => h.repair,
  useClearLlmRoute: () => h.repair,
}));

beforeEach(() => {
  h.status = {
    data: STATUS_CURRENT,
    isLoading: false,
    error: null,
    refetch: vi.fn(() => Promise.resolve()),
  };
  h.runs = {
    data: { runs: [OK_RUN] },
    isLoading: false,
    error: null,
    refetch: vi.fn(() => Promise.resolve()),
  };
  h.start = { mutate: vi.fn(), isPending: false, isError: false, error: null };
  h.job = { data: undefined, isError: false };
  h.backups = {
    data: { backups: [] },
    isLoading: false,
    error: null,
    refetch: vi.fn(() => Promise.resolve()),
  };
  h.createBackup = { mutate: vi.fn(), isPending: false, isError: false, error: null };
  h.backupJob = { data: undefined, isError: false };
  h.repair = { mutate: vi.fn(), isPending: false, isError: false, error: null };
  h.queue = {
    data: { items: [], total: 0, pen_only_total: 0 },
    isLoading: false,
    isError: false,
    error: null,
  };
  h.amends = {
    data: { owed: [], auto: [], decided: [], historical: [], queued: [], inert: [], total: 0 },
    isError: false,
    error: null,
  };
  h.holds = { data: { total: 0 }, isError: false, error: null };
  h.splits = {
    data: { needs_review: [], announced: [], confirmed: [], set_aside: [], total: 0 },
    isError: false,
    error: null,
  };
  h.onboarding = {
    data: {
      counts: { queued: 0, in_progress: 0, done: 0, failed: 0, parked: 0 },
      pending: [],
      recent_done: [],
      last_run: null,
      window: "21:30-23:30 EDT",
      stalled: null,
      history_legs: ["form4", "form8k", "schedule13"],
    },
    isError: false,
    error: null,
  };
  h.stale = { data: { to_decide: [], decided: [], no_reason: [] }, isError: false, error: null };
  h.issues = { data: { days: 7, open: [], recent: [], facts: [], read_error: false }, isError: false, error: null };
  h.users = {
    data: {
      users: [],
      workspaces: [],
      allowance_limits: { extract: 30, price_pull: 10, holdings: 30, chain_draft: 10, term_run: 20, flag: 0 },
      market_day: "2026-12-02",
      totals: {
        users: 0,
        users_enabled: 0,
        workspaces: 0,
        live_cards: 0,
        companies: 0,
        calls: 0,
        newest_backup_at: null,
      },
    },
    isError: false,
    error: null,
  };
});

/** The Admin page on one tab (absent = the Overview, the default), inside a router: the tabs' links are real links. */
function renderAdmin(tab?: string, entry?: string) {
  return render(
    <MemoryRouter initialEntries={entry ? [entry] : undefined}>
      <Admin tab={tab} />
    </MemoryRouter>,
  );
}

describe("Admin — the Facts & flags company panel", () => {
  const SID = "00000000-0000-4000-8000-000000000007";

  it("opens on ?company= on Facts & flags, and the lists make room for it", () => {
    renderAdmin("facts-flags", `/admin/facts-flags?company=${SID}&from=sc`);
    expect(screen.getByRole("complementary")).toBeInTheDocument();
    expect(screen.getByTestId("adm-panel-facts-flags").className).toContain("with-panel");
  });

  it("opens on ?company= on Cash & burn too, beside that tab's own queue", () => {
    renderAdmin("cash-burn", `/admin/cash-burn?company=${SID}&from=cb`);
    expect(screen.getByRole("complementary")).toBeInTheDocument();
    expect(screen.getByTestId("adm-panel-cash-burn").className).toContain("with-panel");
    expect(screen.getByTestId("adm-cash-burn")).toBeInTheDocument();
    expect(screen.queryByTestId("adm-shared-facts")).toBeNull();
  });

  it("is absent without ?company= and on every other tab", () => {
    const { unmount } = renderAdmin("facts-flags", "/admin/facts-flags");
    expect(screen.queryByRole("complementary")).toBeNull();
    expect(screen.getByTestId("adm-panel-facts-flags").className).not.toContain("with-panel");
    unmount();
    renderAdmin("insiders", `/admin/insiders?company=${SID}`);
    expect(screen.queryByRole("complementary")).toBeNull();
  });
});

describe("Admin — loading + guards", () => {
  it("shows the loading note while the status loads", () => {
    h.status = { data: undefined, isLoading: true, error: null, refetch: vi.fn() };
    renderAdmin();
    expect(screen.getByText("Reading the run record…")).toBeInTheDocument();
  });

  it("shows the unreachable note on a status error", () => {
    h.status = { data: undefined, isLoading: false, error: new Error("boom"), refetch: vi.fn() };
    renderAdmin();
    expect(screen.getByText(/Admin status unavailable/)).toBeInTheDocument();
  });

  it("the Users tab does not wait on the status read: its body renders while the status still loads", () => {
    h.status = { data: undefined, isLoading: true, error: null, refetch: vi.fn() };
    renderAdmin("users");
    expect(screen.getByRole("tabpanel", { name: "Users" })).toBeInTheDocument();
    expect(within(screen.getByTestId("adm-panel-users")).getByTestId("adm-users")).toBeInTheDocument();
    expect(screen.queryByText("Reading the run record…")).toBeNull();
  });

  it("a status error does not mark or blank the Users tab; Users shows its own error", () => {
    h.status = { data: undefined, isLoading: false, error: new Error("boom"), refetch: vi.fn() };
    const { unmount } = renderAdmin("users");
    expect(screen.queryByText(/Admin status unavailable/)).toBeNull();
    expect(screen.getByTestId("adm-users")).toBeInTheDocument();
    unmount();

    h.users = { data: undefined, isError: true, error: { detail: "steward only" } };
    renderAdmin("users");
    expect(screen.queryByText(/Admin status unavailable/)).toBeNull();
    expect(screen.getByTestId("adm-users")).toHaveTextContent("steward only");
  });

  it("the Model routing tab is its own read: a status error neither marks nor blanks it", () => {
    h.status = { data: undefined, isLoading: false, error: new Error("boom"), refetch: vi.fn() };
    renderAdmin("model-routing");
    expect(screen.queryByText(/Admin status unavailable/)).toBeNull();
    expect(screen.getByTestId("adm-llm-routing")).toBeInTheDocument();
    expect(screen.queryByTestId("adm-users")).toBeNull();
  });

  it("the Users body is mounted only on its tab, and once there with the status loaded", () => {
    const { unmount } = renderAdmin("users");
    expect(screen.getAllByTestId("adm-users")).toHaveLength(1);
    expect(screen.queryByTestId("adm-fresh")).toBeNull();
    unmount();
    renderAdmin();
    expect(screen.queryByTestId("adm-users")).toBeNull();
    expect(screen.queryByTestId("adm-panel-users")).toBeNull();
  });
});

describe("Admin — honest loudness on the freshness widget", () => {
  it("a CURRENT record is quiet (no stale styling, a plain 'current')", () => {
    renderAdmin();
    const fresh = screen.getByTestId("adm-fresh");
    expect(fresh.className).not.toMatch(/stale|gappy/);
    expect(fresh.textContent).toContain("current");
    expect(fresh.textContent).toContain("2026-07-17");
    // a clean window renders NO missed-nights list — a control that doesn't discriminate doesn't render
    expect(screen.queryByTestId("adm-missed")).toBeNull();
    // ...and no stale-tape panel either: "no stale tapes" is the normal night (honest loudness)
    expect(screen.queryByTestId("adm-stale-tapes")).toBeNull();
    expect(fresh.textContent).not.toContain("no call-of-record");
  });

  it("a PARTIAL night is loud: the 10-12 shape (a pass killed after 4 of 12 theses) is named per night", () => {
    // M1: no night is a hole (every one has SOME post-close row) and the edge is current — exactly the
    // state that used to read healthy for ~18 h. Judged per thesis, the killed night is partial.
    h.status = { ...h.status, data: STATUS_PARTIAL };
    renderAdmin();
    const fresh = screen.getByTestId("adm-fresh");
    expect(fresh.className).toMatch(/gappy/);
    expect(screen.queryByTestId("adm-missed")).toBeNull(); // not a hole — a partial night
    const partial = screen.getByTestId("adm-partial");
    expect(partial.textContent).toContain("PARTIAL");
    expect(partial.textContent).toContain("2026-10-12: 4 of 12 theses");
    expect(screen.getByTestId("adm-cron").querySelector(".adm-chip")?.className).toMatch(/s-gappy/);
  });

  it("a BACKFILLED night is QUIET: listed with its reconstructed count, never loud, the cron healthy", () => {
    // operator decision 2026-10-16: the backfill resolves the hole, so a NEW miss stands out
    h.status = { ...h.status, data: STATUS_BACKFILLED };
    renderAdmin();
    const fresh = screen.getByTestId("adm-fresh");
    expect(fresh.className).not.toMatch(/gappy|stale/);
    expect(screen.queryByTestId("adm-partial")).toBeNull();
    const line = screen.getByTestId("adm-reconstructed");
    expect(line.className).toMatch(/adm-quiet/);
    expect(line.className).not.toMatch(/adm-loud/);
    expect(line.textContent).toContain("2026-09-29 (12 of 12 theses)");
    expect(screen.getByTestId("adm-cron").querySelector(".adm-chip")?.className).toMatch(/s-healthy/);
  });

  it("a LATE-ONLY thesis-night is QUIET and distinct: each named with its night and recorded-at, the cron healthy", () => {
    // operator decision 2026-10-17: Admin must not read "covered" where the Scoreboard shows a gap
    h.status = { ...h.status, data: STATUS_LATE_ONLY };
    renderAdmin();
    const fresh = screen.getByTestId("adm-fresh");
    expect(fresh.className).not.toMatch(/gappy|stale/); // informational — never turns the card loud
    expect(screen.queryByTestId("adm-partial")).toBeNull();
    expect(screen.queryByTestId("adm-reconstructed")).toBeNull(); // its own marker, not the backfill's
    const block = screen.getByTestId("adm-late-only");
    expect(block.querySelector(".adm-loud")).toBeNull();
    const line = block.querySelector(".adm-line");
    expect(line?.className).toMatch(/adm-quiet/);
    expect(line?.textContent).toContain(
      "2 thesis-night(s) recorded only late — set aside on the Scoreboard (late rows never define an episode)",
    );
    const items = [...block.querySelectorAll("li")].map((li) => li.textContent);
    expect(items).toEqual([
      "Thesis Alpha — night 2026-10-12 · recorded 2026-10-13 17:05 ET (11 h past the EDGAR open)",
      "Thesis Beta — night 2026-10-12 · recorded 2026-10-13 17:13 ET (11 h past the EDGAR open; 2 late rows)",
    ]);
    // the pointer to the Scoreboard's own late banner
    expect(block.textContent).toContain('"late-recorded nights" line');
    expect(block.querySelector("a.adm-link")?.getAttribute("href")).toBe("/scoreboard");
    expect(screen.getByTestId("adm-cron").querySelector(".adm-chip")?.className).toMatch(/s-healthy/);
  });

  it("ZERO late-only nights render nothing — a line true of no night carries no information", () => {
    h.status = {
      ...h.status,
      data: { ...STATUS_LATE_ONLY, record: { ...STATUS_LATE_ONLY.record, late_only_nights: [] } },
    };
    renderAdmin();
    expect(screen.queryByTestId("adm-late-only")).toBeNull();
    expect(screen.getByTestId("adm-fresh").textContent).not.toContain("recorded only late");
  });

  it("an older backend without the field renders no late-only line either", () => {
    renderAdmin(); // STATUS_CURRENT carries no late_only_nights at all
    expect(screen.queryByTestId("adm-late-only")).toBeNull();
  });

  it("a pass IN FLIGHT reads RUNNING, quietly — no partial line, no loud freshness card", () => {
    h.status = { ...h.status, data: STATUS_RUNNING };
    renderAdmin();
    expect(screen.getByTestId("adm-fresh").className).not.toMatch(/gappy|stale/);
    expect(screen.queryByTestId("adm-partial")).toBeNull();
    const chip = screen.getByTestId("adm-cron").querySelector(".adm-chip");
    expect(chip?.className).toMatch(/s-running/);
    expect(chip?.textContent).toBe("running");
  });

  it("a catch-up's SKIPPED theses (M2) show on its run line, and only when there are any", () => {
    h.status = { ...h.status, data: { ...STATUS_RUNNING, last_run: SKIPPED_RUN } };
    renderAdmin();
    expect(screen.getByTestId("adm-cron").textContent).toContain("4 skipped (on-time row stands)");
    h.status = { ...h.status, data: { ...STATUS_RUNNING, last_run: OK_RUN } };
    renderAdmin();
    expect(screen.getAllByTestId("adm-cron").at(-1)?.textContent).not.toContain("skipped");
  });

  it("the run line names the WHOLE pass time and its slowest leg (X5), and nothing on a pre-X5 artifact", () => {
    const TIMED_RUN = { ...OK_RUN, pass_total_s: 4200.0, top_leg: "form4", top_leg_s: 1500.0 };
    h.status = { ...h.status, data: { ...STATUS_CURRENT, last_run: TIMED_RUN } };
    renderAdmin();
    expect(screen.getByTestId("adm-cron").textContent).toContain(
      "65 min · whole pass 70 min · slowest leg form4 25 min",
    );
    h.status = { ...h.status, data: { ...STATUS_CURRENT, last_run: OK_RUN } };
    renderAdmin();
    expect(screen.getAllByTestId("adm-cron").at(-1)?.textContent).not.toContain("whole pass");
  });

  it("the Nightly issues block sits on the Cron health card, and nothing shows when it is null", () => {
    h.status = { ...h.status, data: STATUS_CURRENT };
    renderAdmin();
    expect(screen.queryByTestId("adm-nightly-issues")).toBeNull();
    expect(screen.queryByTestId("adm-no-sec-facts")).toBeNull();
    const issues = {
      asof: "2026-07-17",
      passenger_failures: [],
      thesis_fundamentals_errors: 0,
      refresh_failed: [],
      newly_missing: [],
      cron_at_fallback: true,
      cron_at_configured: "7:30",
    };
    const facts = { count: 1, companies: [{ security_id: "s9", ticker: "NOFX" }] };
    h.status = {
      ...h.status,
      data: { ...STATUS_CURRENT, nightly_issues: issues, fundamentals_no_sec_facts: facts },
    };
    renderAdmin();
    const card = screen.getAllByTestId("adm-cron").at(-1)!;
    expect(card.querySelector('[data-testid="adm-nightly-issues"]')).toHaveTextContent("22:30 fallback");
    expect(card.querySelector('[data-testid="adm-no-sec-facts"]')).toHaveTextContent("1 company has");
  });

  it("the run line counts fundamentals refresh failures only when there are any", () => {
    const FUND_RUN = { ...OK_RUN, fundamentals_refresh: { new: 2, known: 3, thesis_errors: 1 } };
    h.status = { ...h.status, data: { ...STATUS_CURRENT, last_run: FUND_RUN } };
    renderAdmin();
    const line = screen.getByTestId("adm-cron").textContent;
    expect(line).toContain("fundamentals refresh failures: 2 new · 3 known");
    expect(line).toContain("1 thesis fundamentals step(s) failed");
    const CLEAN_RUN = { ...OK_RUN, fundamentals_refresh: { new: 0, known: 0, thesis_errors: 0 } };
    h.status = { ...h.status, data: { ...STATUS_CURRENT, last_run: CLEAN_RUN } };
    renderAdmin();
    expect(screen.getAllByTestId("adm-cron").at(-1)?.textContent).not.toContain("fundamentals");
  });

  it("the run line names failed passenger legs only when there are any", () => {
    const PASS_RUN = {
      ...OK_RUN,
      passenger_failures: [
        { leg: "spac_radar", raised: true, error: "E: x", errors: 0, samples: [] },
        { leg: "fund_radar", raised: false, error: null, errors: 3, samples: ["a"] },
      ],
    };
    h.status = { ...h.status, data: { ...STATUS_CURRENT, last_run: PASS_RUN } };
    renderAdmin();
    expect(screen.getByTestId("adm-cron").textContent).toContain(
      "passenger leg(s) failed: spac_radar (raised), fund_radar (3 item errors)",
    );
    h.status = { ...h.status, data: { ...STATUS_CURRENT, last_run: OK_RUN } };
    renderAdmin();
    expect(screen.getAllByTestId("adm-cron").at(-1)?.textContent).not.toContain("passenger");
  });

  it("a GAPPY record is loud: gappy styling + the missed nights listed, and the cron chip says so", () => {
    h.status = { ...h.status, data: STATUS_GAPPY };
    renderAdmin();
    const fresh = screen.getByTestId("adm-fresh");
    expect(fresh.className).toMatch(/gappy/);
    expect(fresh.className).not.toMatch(/stale/); // the edge itself is current — the hole is the alarm
    const missed = screen.getByTestId("adm-missed");
    expect(missed.textContent).toContain("1");
    // since G2c the line names the CUTOFF a night must clear, not just "a record exists"
    expect(missed.textContent).toContain("no post-close call-of-record");
    expect(missed.textContent).toContain("2026-09-08");
    // ...and this night has NO row at all, so it must NOT carry the daytime-only mark
    expect(missed.textContent).not.toContain("daytime row only");
    const cron = screen.getByTestId("adm-cron");
    expect(cron.textContent).toContain("gappy");
    expect(cron.textContent).toContain("2026-09-08");
    expect(cron.querySelector(".adm-chip")?.className).toMatch(/s-gappy/);
  });

  it("marks a night whose ONLY row is a DAYTIME one, distinctly from a night that ran nothing", () => {
    // G2c: the two shapes call for different responses — "nothing fired" versus "a pass ran on the prior
    // session's bars and then the post-close pass failed or never fired". The mark is the only way to tell
    // them apart on the page; the test above pins that an ordinary hole does not carry it.
    h.status = { ...h.status, data: STATUS_DAYTIME_ONLY };
    renderAdmin();
    const missed = screen.getByTestId("adm-missed");
    expect(missed.textContent).toContain("2026-09-08 (daytime row only)");
    expect(screen.getByTestId("adm-fresh").className).toMatch(/gappy/); // still loud
  });

  it("a STALE record is loud (stale styling + days behind)", () => {
    h.status = { ...h.status, data: STATUS_STALE };
    renderAdmin();
    const fresh = screen.getByTestId("adm-fresh");
    expect(fresh.className).toMatch(/stale/);
    expect(fresh.textContent).toContain("2");
    expect(fresh.textContent).toContain("expected run(s) behind");
  });

  it("a never-begun record is the QUIET fresh-install state, not an alarm", () => {
    h.status = { ...h.status, data: STATUS_NEVER };
    renderAdmin();
    const fresh = screen.getByTestId("adm-fresh");
    expect(fresh.className).not.toMatch(/stale/);
    expect(fresh.textContent).toContain("never begun");
    expect(screen.getByTestId("adm-cron").textContent).toContain("never ran");
  });

  it("a STOPPED price tape is listed with its last-bar date, and a ticker-less row renders by id", () => {
    // G5a: the panel is the operator's "is it watched?" view for prices. A name whose vendor series ended
    // (a rename the vendor priced under a new symbol, a delisting) goes dark for every price-driven
    // signal, so each row must name WHICH name, WHEN its tape stopped, and under which thesis. The
    // ticker-less row is the #9 case: it renders by security id rather than disappearing.
    h.status = { ...h.status, data: { ...STATUS_CURRENT, tape: TAPE_TWO_STALE } };
    renderAdmin();
    const panel = screen.getByTestId("adm-stale-tapes");
    expect(panel.textContent).toContain("2");
    expect(panel.textContent).toContain("AAA");
    expect(panel.textContent).toContain("2026-06-30"); // the edge date, not just a count
    expect(panel.textContent).toContain("Thesis One");
    // the ticker-less member: by id, and its empty edge reads "never" rather than blank
    expect(panel.textContent).toContain("22222222-2222-2222-2222-222222222222");
    expect(panel.textContent).toContain("never");
    // and it tells the operator what to do about it
    expect(panel.textContent).toMatch(/price symbol/i);
  });

  it("an EMPTY stale list renders no panel (a list true of nothing carries no information)", () => {
    h.status = {
      ...h.status,
      data: { ...STATUS_CURRENT, tape: { ...TAPE_TWO_STALE, stale: [], newly_stale: [] } },
    };
    renderAdmin();
    expect(screen.queryByTestId("adm-stale-tapes")).toBeNull();
    // ...and the freshness card is otherwise untouched (no empty-state noise)
    expect(screen.getByTestId("adm-fresh").textContent).toContain("current");
  });

  it("stale rows that could not be read are said even when no row is left to list", () => {
    h.status = {
      ...h.status,
      data: {
        ...STATUS_CURRENT,
        tape: { ...TAPE_TWO_STALE, stale: [], newly_stale: [], unreadable: 2, massive_unreadable: 1 },
      },
    };
    renderAdmin();
    expect(screen.getByTestId("adm-tape-unreadable")).toHaveTextContent("2 of the stopped-feed rows");
    expect(screen.getByTestId("adm-tape-massive-unreadable")).toHaveTextContent("Massive.com's answer");
  });

  it("a stopped FUND-SHARES tape renders its own block, with its own threshold and repair", () => {
    // F1: the two feeds stop the same silent way but are repaired differently — a price tape by pointing
    // the vendor symbol at the renamed listing, a fund-shares tape by checking the fund/ticker/source. So
    // they must not share one block: each names its own count, its own threshold and its own next step.
    h.status = { ...h.status, data: { ...STATUS_CURRENT, tape: TAPE_BOTH_KINDS } };
    renderAdmin();

    const funds = screen.getByTestId("adm-stale-fund-shares");
    expect(funds.textContent).toContain("FUND");
    expect(funds.textContent).toContain("2026-07-02"); // its last SAMPLE date
    expect(funds.textContent).toContain("7"); // ...under the fund threshold, not the tape's 5
    expect(funds.textContent).toMatch(/sample/i);
    expect(funds.textContent).not.toMatch(/price symbol/i); // that is the OTHER feed's repair

    // ...and the price block is still its own, still counting only its own rows
    const tapes = screen.getByTestId("adm-stale-tapes");
    expect(tapes.textContent).toContain("2"); // the two price rows, not 3
    expect(tapes.textContent).not.toContain("FUND");
    expect(tapes.textContent).toMatch(/price symbol/i);
  });

  it("no fund-shares block when only price tapes are stale (honest loudness, per feed)", () => {
    // The normal night on an all-equity basket: the fund block must be ABSENT, not an empty list — a
    // block true of nothing carries no information, and today most baskets hold no ETF sleeve at all.
    h.status = { ...h.status, data: { ...STATUS_CURRENT, tape: TAPE_TWO_STALE } };
    renderAdmin();
    expect(screen.getByTestId("adm-stale-tapes")).toBeTruthy();
    expect(screen.queryByTestId("adm-stale-fund-shares")).toBeNull();
  });

  it("a CLOSED (delisted) tape renders in its own QUIET block, not the loud stale one", () => {
    // G5b: a name that stopped trading (delisted / acquired / deregistered) is an EXPECTED event, not a
    // feed gap to repair — so it must render QUIETLY in its own block, saying WHEN it stopped, and must
    // NOT appear in the loud "stale — repair" block (whose "set the vendor price symbol" advice would be
    // wrong for it). It is still SHOWN, never dropped (#9).
    h.status = { ...h.status, data: { ...STATUS_CURRENT, tape: TAPE_WITH_CLOSED } };
    renderAdmin();

    const closed = screen.getByTestId("adm-closed-tapes");
    expect(closed.textContent).toContain("GONE");
    expect(closed.textContent).toContain("2026-07-02"); // the date it stopped trading
    expect(closed.textContent).toMatch(/stopped trading/i);
    expect(closed.textContent).not.toMatch(/price symbol/i); // no repair advice — nothing to repair
    // the closed block is QUIET — no loud/armed accent (honest loudness, #7/WB#3)
    expect(closed.querySelector(".adm-loud")).toBeNull();

    // ...the closed name is NOT in the loud stale-repair block, which still shows the real feed gap
    const tapes = screen.getByTestId("adm-stale-tapes");
    expect(tapes.textContent).toContain("AAA");
    expect(tapes.textContent).not.toContain("GONE");
    expect(tapes.textContent).toMatch(/price symbol/i);
  });

  it("no closed block when no tape is closed (honest loudness — an expected event, shown only when present)", () => {
    h.status = { ...h.status, data: { ...STATUS_CURRENT, tape: TAPE_TWO_STALE } };
    renderAdmin();
    expect(screen.queryByTestId("adm-closed-tapes")).toBeNull();
  });

  it("a RENAMED stale tape stays in the loud repair block and names EDGAR's symbols (T1)", () => {
    h.status = { ...h.status, data: { ...STATUS_CURRENT, tape: TAPE_WITH_RENAMED } };
    renderAdmin();

    const tapes = screen.getByTestId("adm-stale-tapes");
    expect(tapes.textContent).toContain("VRME");
    expect(tapes.textContent).toContain("renamed — EDGAR lists OPNW");
    // the marker rides ONLY the renamed row — a plain repair row carries none (WB#3)
    expect(screen.getAllByTestId("adm-renamed")).toHaveLength(1);
    // a renamed row is a REPAIR row, never the quiet closed block
    expect(screen.queryByTestId("adm-closed-tapes")).toBeNull();
  });
});

describe("Admin — cron health", () => {
  it("an UNHEALTHY last run surfaces its problems loudly", () => {
    h.status = {
      ...h.status,
      data: {
        ...STATUS_CURRENT,
        last_run: FROZEN_RUN,
        cron: { status: "unhealthy", detail: "last run needs attention: FROZEN" },
      },
    };
    renderAdmin();
    const cron = screen.getByTestId("adm-cron");
    expect(cron.textContent).toContain("unhealthy");
    expect(cron.textContent).toContain("FROZEN");
  });
});

describe("Admin — the run trigger (operator-initiated ONLY)", () => {
  it("NEVER kicks off a run on mount/render — the invariant test", () => {
    renderAdmin("runs-backups");
    expect((h.start.mutate as ReturnType<typeof vi.fn>).mock.calls.length).toBe(0);
  });

  it("the click fires the mutation; while the job runs the button disables and progress shows", async () => {
    const user = userEvent.setup();
    const mutate = vi.fn(
      (_vars: unknown, opts?: { onSuccess?: (ref: { job_id: string }) => void }) =>
        opts?.onSuccess?.({ job_id: "j1" }),
    );
    h.start = { mutate, isPending: false, isError: false, error: null };
    h.job = { data: { job_id: "j1", status: "running", result: null, error: null }, isError: false };
    renderAdmin("runs-backups");
    await user.click(screen.getByRole("button", { name: "Run daily now" }));
    expect(mutate).toHaveBeenCalledTimes(1);
    const btn = screen.getByRole("button", { name: "Running…" });
    expect(btn).toBeDisabled();
    expect(screen.getByText(/running the full daily pass/)).toBeInTheDocument();
  });

  it("renders the result when the job lands done", async () => {
    const user = userEvent.setup();
    h.start = {
      mutate: vi.fn((_v: unknown, o?: { onSuccess?: (r: { job_id: string }) => void }) =>
        o?.onSuccess?.({ job_id: "j1" }),
      ),
      isPending: false,
      isError: false,
      error: null,
    };
    h.job = {
      data: { job_id: "j1", status: "done", result: OK_RUN, error: null },
      isError: false,
    };
    renderAdmin("runs-backups");
    await user.click(screen.getByRole("button", { name: "Run daily now" }));
    const result = screen.getByTestId("adm-run-result");
    expect(result.textContent).toContain("done");
    expect(result.textContent).toContain("1 appended");
    expect(result.textContent).toContain("1 unchanged");
    // the read refresh fired once the run landed (a READ, not a re-kick)
    expect((h.status.refetch as ReturnType<typeof vi.fn>).mock.calls.length).toBeGreaterThan(0);
  });

  it("renders a loud error when the job fails", async () => {
    const user = userEvent.setup();
    h.start = {
      mutate: vi.fn((_v: unknown, o?: { onSuccess?: (r: { job_id: string }) => void }) =>
        o?.onSuccess?.({ job_id: "j1" }),
      ),
      isPending: false,
      isError: false,
      error: null,
    };
    h.job = {
      data: { job_id: "j1", status: "failed", result: null, error: "daily run failed: boom" },
      isError: false,
    };
    renderAdmin("runs-backups");
    await user.click(screen.getByRole("button", { name: "Run daily now" }));
    expect(screen.getByText(/run failed: daily run failed: boom/)).toBeInTheDocument();
  });

  it("a lost job (poll 404) is a visible message, never a spinner", async () => {
    const user = userEvent.setup();
    h.start = {
      mutate: vi.fn((_v: unknown, o?: { onSuccess?: (r: { job_id: string }) => void }) =>
        o?.onSuccess?.({ job_id: "j1" }),
      ),
      isPending: false,
      isError: false,
      error: null,
    };
    h.job = { data: undefined, isError: true };
    renderAdmin("runs-backups");
    await user.click(screen.getByRole("button", { name: "Run daily now" }));
    expect(screen.getByText(/lost from view/)).toBeInTheDocument();
  });

  it("a rejected kick-off (409) surfaces the server detail", () => {
    h.start = {
      mutate: vi.fn(),
      isPending: false,
      isError: true,
      error: { detail: "a daily run is already in progress" },
    };
    renderAdmin("runs-backups");
    expect(screen.getByText("a daily run is already in progress")).toBeInTheDocument();
  });
});

describe("Admin — run history", () => {
  it("renders a row per run with the artifact counts", () => {
    h.runs = {
      ...h.runs,
      data: { runs: [FROZEN_RUN, OK_RUN] },
    };
    renderAdmin("runs-backups");
    const hist = screen.getByTestId("adm-hist");
    expect(hist.textContent).toContain("2026-07-20");
    expect(hist.textContent).toContain("2026-07-17");
    expect(hist.textContent).toContain("FROZEN");
    expect(screen.getByText("ok")).toBeInTheDocument(); // the healthy row is quiet
  });

  it("an empty history is an honest quiet line", () => {
    h.runs = { ...h.runs, data: { runs: [] } };
    renderAdmin("runs-backups");
    expect(screen.getByText("no runs recorded yet")).toBeInTheDocument();
  });

  it("a catch-up row carries the catch-up tag and reads ok despite 0 fetches; a scheduled row does not", () => {
    h.runs = { ...h.runs, data: { runs: [CATCHUP_RUN, OK_RUN] } };
    renderAdmin("runs-backups");
    const hist = screen.getByTestId("adm-hist");
    expect(hist.textContent).toContain("2026-09-09");
    expect(screen.getAllByText("catch-up")).toHaveLength(1); // exactly the one catch-up row is tagged
    expect(screen.getAllByText("ok")).toHaveLength(2); // both rows healthy — the catch-up's 0 fetches are expected
    expect(hist.querySelector(".adm-row-bad")).toBeNull();
  });

  it("O5 — a run whose pulls FAILED shows completed/attempted; a healthy or pre-O5 row shows one count", () => {
    // the 2026-07-22 shape as an O5 artifact reads: 255 attempted, 0 completed (an empty User-Agent)
    const deadFeed = {
      ...FROZEN_RUN,
      ran_at: "2026-07-23T01:59:52+00:00",
      asof: "2026-07-22",
      edgar_fetches: 255,
      edgar_fetches_completed: 0,
      problems: [
        "FROZEN — 0 of 255 EDGAR fetches COMPLETED across 6 theses (every pull failed — no EDGAR data reached the pass)",
      ],
    };
    const healthy = { ...OK_RUN, ran_at: "2026-07-18T22:30:01+00:00", edgar_fetches_completed: 88 };
    h.runs = { ...h.runs, data: { runs: [deadFeed, healthy, OK_RUN] } };
    renderAdmin("runs-backups");
    const cells = Array.from(screen.getByTestId("adm-hist").querySelectorAll("tbody tr")).map(
      (tr) => tr.querySelectorAll("td")[8].textContent,
    );
    expect(cells).toEqual(["0/255", "88", "88"]); // completed == attempted → the one count; pre-O5 → attempts
  });

  it("O5 — the run line names the completed count only when some attempts failed", () => {
    h.status = {
      ...h.status,
      data: {
        ...STATUS_CURRENT,
        last_run: { ...FROZEN_RUN, edgar_fetches: 255, edgar_fetches_completed: 0 },
        cron: { status: "unhealthy", detail: "last run needs attention: FROZEN" },
      },
    };
    renderAdmin();
    expect(screen.getByTestId("adm-cron").textContent).toContain("255 EDGAR fetches (0 completed)");
  });
});

describe("Admin — backups (create + list, operator-initiated)", () => {
  it("NEVER creates a snapshot on mount/render — the invariant test", () => {
    renderAdmin("runs-backups");
    expect((h.createBackup.mutate as ReturnType<typeof vi.fn>).mock.calls.length).toBe(0);
  });

  it("the null last_backup state prompts to create one; a set one shows an age", () => {
    renderAdmin("runs-backups");
    expect(screen.getByTestId("adm-backups").textContent).toContain("no snapshots yet — create one");

    h.status = { ...h.status, data: { ...STATUS_CURRENT, last_backup: BACKUP } };
    renderAdmin("runs-backups");
    expect(screen.getAllByTestId("adm-backups")[1].textContent).toContain("last snapshot");
    expect(screen.getAllByTestId("adm-backups")[1].textContent).toContain("ago");
  });

  it("the click fires the create mutation; while it runs the button disables and progress shows", async () => {
    const user = userEvent.setup();
    const mutate = vi.fn(
      (_vars: unknown, opts?: { onSuccess?: (ref: { job_id: string }) => void }) =>
        opts?.onSuccess?.({ job_id: "b1" }),
    );
    h.createBackup = { mutate, isPending: false, isError: false, error: null };
    h.backupJob = {
      data: { job_id: "b1", status: "running", result: null, error: null },
      isError: false,
    };
    renderAdmin("runs-backups");
    await user.click(screen.getByRole("button", { name: "Create snapshot" }));
    expect(mutate).toHaveBeenCalledTimes(1);
    const btn = screen.getByRole("button", { name: "Creating…" });
    expect(btn).toBeDisabled();
    expect(screen.getByText(/running pg_dump/)).toBeInTheDocument();
  });

  it("renders the snapshot name + size when the job lands done", async () => {
    const user = userEvent.setup();
    h.createBackup = {
      mutate: vi.fn((_v: unknown, o?: { onSuccess?: (r: { job_id: string }) => void }) =>
        o?.onSuccess?.({ job_id: "b1" }),
      ),
      isPending: false,
      isError: false,
      error: null,
    };
    h.backupJob = {
      data: { job_id: "b1", status: "done", result: BACKUP, error: null },
      isError: false,
    };
    renderAdmin("runs-backups");
    await user.click(screen.getByRole("button", { name: "Create snapshot" }));
    const result = screen.getByTestId("adm-backup-result");
    expect(result.textContent).toContain("done");
    expect(result.textContent).toContain(BACKUP.name);
    expect(result.textContent).toContain("2.0 KB"); // fmtBytes(2048)
    // the read refresh fired once the snapshot landed (a READ, not a re-kick)
    expect((h.backups.refetch as ReturnType<typeof vi.fn>).mock.calls.length).toBeGreaterThan(0);
  });

  it("renders a loud error when the snapshot fails", async () => {
    const user = userEvent.setup();
    h.createBackup = {
      mutate: vi.fn((_v: unknown, o?: { onSuccess?: (r: { job_id: string }) => void }) =>
        o?.onSuccess?.({ job_id: "b1" }),
      ),
      isPending: false,
      isError: false,
      error: null,
    };
    h.backupJob = {
      data: { job_id: "b1", status: "failed", result: null, error: "disk full" },
      isError: false,
    };
    renderAdmin("runs-backups");
    await user.click(screen.getByRole("button", { name: "Create snapshot" }));
    expect(screen.getByText(/snapshot failed: disk full/)).toBeInTheDocument();
  });

  it("a lost snapshot job (poll 404) is a visible message, never a spinner", async () => {
    const user = userEvent.setup();
    h.createBackup = {
      mutate: vi.fn((_v: unknown, o?: { onSuccess?: (r: { job_id: string }) => void }) =>
        o?.onSuccess?.({ job_id: "b1" }),
      ),
      isPending: false,
      isError: false,
      error: null,
    };
    h.backupJob = { data: undefined, isError: true };
    renderAdmin("runs-backups");
    await user.click(screen.getByRole("button", { name: "Create snapshot" }));
    expect(screen.getByText(/lost from view/)).toBeInTheDocument();
  });

  it("a rejected create (409) surfaces the server detail", () => {
    h.createBackup = {
      mutate: vi.fn(),
      isPending: false,
      isError: true,
      error: { detail: "a snapshot is already in progress" },
    };
    renderAdmin("runs-backups");
    expect(screen.getByText("a snapshot is already in progress")).toBeInTheDocument();
  });

  it("renders the list newest-first with the labeled badge and sizes", () => {
    h.backups = { ...h.backups, data: { backups: [BACKUP, BACKUP_LABELED] } };
    renderAdmin("runs-backups");
    const sec = screen.getByTestId("adm-backups");
    expect(sec.textContent).toContain(BACKUP.name);
    expect(sec.textContent).toContain(BACKUP_LABELED.name);
    expect(sec.textContent).toContain("2.0 KB"); // fmtBytes(2048)
    expect(sec.textContent).toContain("5.0 MB"); // fmtBytes(5 MiB)
    expect(screen.getByText("labeled")).toBeInTheDocument(); // the labeled-dump marker
  });

  it("an empty snapshot list is an honest quiet line", () => {
    h.backups = { ...h.backups, data: { backups: [] } };
    renderAdmin("runs-backups");
    expect(screen.getByTestId("adm-backups").textContent).toContain("no snapshots yet");
  });
});

// T4 — the split-basis panel: a stored price tape on two split bases (island / cliff / flap). Flag only;
// rendered only when there is one, with the NEW-tonight marker on the rows that paged.
const SPLIT_PANEL = {
  asof: "2026-10-16",
  ran_at: "2026-10-17T02:30:00+00:00",
  window_days: 430,
  defects: [
    {
      security_id: "33333333-3333-3333-3333-333333333333",
      ticker: "VWAV",
      kind: "island",
      dates: ["2026-09-15", "2026-09-16"],
      factor: 18.02,
      events: 2,
    },
    {
      security_id: "44444444-4444-4444-4444-444444444444",
      ticker: "MPU",
      kind: "flap",
      dates: ["2026-09-10", "2026-09-11", "2026-09-14"],
      factor: 20,
      events: 274,
    },
  ],
  newly_flagged: ["VWAV island x18 (2026-09-16)"],
  error: null,
};

describe("Admin — split-basis defects (T4)", () => {
  it("lists each defect with its kind, step and newest bars, and marks only the NEW one", () => {
    h.status = { ...h.status, data: { ...STATUS_CURRENT, split_defects: SPLIT_PANEL } };
    renderAdmin();
    const panel = screen.getByTestId("adm-split-defects");
    expect(panel.textContent).toContain("2 split-basis defect(s)");
    expect(panel.textContent).toContain("VWAV");
    expect(panel.textContent).toContain("x18");
    expect(panel.textContent).toContain("2026-09-15, 2026-09-16");
    expect(panel.textContent).toContain("x20");
    expect(panel.textContent).toContain("(+271 more)"); // 274 flapping bars, three shown
    expect(screen.getAllByTestId("adm-split-new")).toHaveLength(1); // VWAV only
    expect(panel.textContent).toMatch(/flag only/i);
  });

  it("renders nothing when the scan is clean or has never run, and says so when it FAILED", () => {
    h.status = {
      ...h.status,
      data: { ...STATUS_CURRENT, split_defects: { ...SPLIT_PANEL, defects: [], newly_flagged: [] } },
    };
    renderAdmin();
    expect(screen.queryByTestId("adm-split-defects")).toBeNull();
    expect(screen.queryByTestId("adm-split-error")).toBeNull();
  });

  it("a FAILED scan is a loud line over the last good inventory", () => {
    h.status = {
      ...h.status,
      data: { ...STATUS_CURRENT, split_defects: { ...SPLIT_PANEL, error: "OSError: down" } },
    };
    renderAdmin();
    expect(screen.getByTestId("adm-split-error").textContent).toContain("OSError: down");
    expect(screen.getByTestId("adm-split-defects")).toBeTruthy();
  });

  it("SETTLED flaps are one quiet, collapsed gray line — never the loud block", () => {
    const settled = {
      ...SPLIT_PANEL.defects[1],
      reason: "the stored history changed basis and back, but every night's view reads a single basis",
    };
    h.status = {
      ...h.status,
      data: {
        ...STATUS_CURRENT,
        split_defects: { ...SPLIT_PANEL, defects: [], newly_flagged: [], settled: [settled] },
      },
    };
    renderAdmin();
    expect(screen.queryByTestId("adm-split-defects")).toBeNull(); // no alarm block for a settled row
    const line = screen.getByTestId("adm-split-settled");
    expect(line.tagName).toBe("DETAILS"); // collapsed until opened
    expect((line as HTMLDetailsElement).open).toBe(false);
    const summary = line.querySelector("summary");
    expect(summary?.className).toContain("adm-quiet");
    expect(summary?.className).not.toContain("adm-loud");
    expect(summary?.textContent).toContain("1 settled");
    expect(summary?.textContent).toContain("no view is affected");
    expect(line.textContent).toContain("MPU"); // still named (WB#2)
    expect(line.textContent).toContain("(+271 more)");
  });

  it("an older backend without the settled field renders no settled line", () => {
    h.status = { ...h.status, data: { ...STATUS_CURRENT, split_defects: SPLIT_PANEL } };
    renderAdmin();
    expect(screen.queryByTestId("adm-split-settled")).toBeNull();
  });
});

describe("Admin — the price feed repairs panel takes the rows it can act on (T2/Q8)", () => {
  // the renamed VRME row and the closed GONE row are held by the panel; the plain feed gap AAA is not
  const REPAIRS = {
    asof: "2026-07-17",
    ran_at: "2026-07-17T22:30:01+00:00",
    probe_evaluated: true,
    probe_error: null,
    renamed: [
      {
        security_id: "55555555-5555-5555-5555-555555555555",
        ticker: "VRME",
        edge: "2026-10-06",
        theses: [{ id: "t1", name: "Thesis One" }],
        edgar_tickers: ["OPNW"],
        edgar_name: "OpenWorld, Inc.",
        former_names: [],
        name_change_filings: [],
        candidates: [{ symbol: "OPNW", verified: true, overlap: 30, ratio: 1.0, bars: 500 }],
        recommended: "OPNW",
        probed: true,
        price_symbol: null,
        change: null,
      },
    ],
    unpriceable: [],
    acknowledged: [],
    closed: [
      {
        security_id: "44444444-4444-4444-4444-444444444444",
        ticker: "GONE",
        edge: "2026-06-30",
        thesis: "Thesis One",
        kind: "price",
        closed_at: "2026-07-02",
      },
    ],
    applied: [],
    expected_misses: 1,
  };

  it("a row the panel holds leaves the freshness blocks; a row it does not hold stays (#9)", () => {
    const tape = {
      ...TAPE_WITH_RENAMED,
      stale: [...TAPE_WITH_RENAMED.stale, TAPE_WITH_CLOSED.stale[1]],
    };
    h.status = { ...h.status, data: { ...STATUS_CURRENT, tape, price_repairs: REPAIRS } };
    // the panel sits on Prices & splits, the freshness card on the Overview: one place each
    const { unmount } = renderAdmin("prices-splits");
    const panel = screen.getByTestId("adm-price-repairs");
    expect(panel.textContent).toContain("VRME");
    expect(panel.textContent).toContain("GONE");
    expect(screen.queryByTestId("adm-fresh")).toBeNull();
    unmount();

    renderAdmin();
    expect(screen.queryByTestId("adm-price-repairs")).toBeNull();
    // the freshness card keeps the plain feed gap, and only that — VRME / GONE are not shown twice
    const tapes = screen.getByTestId("adm-stale-tapes");
    expect(tapes.textContent).toContain("AAA");
    expect(tapes.textContent).not.toContain("VRME");
    expect(screen.queryByTestId("adm-closed-tapes")).toBeNull();
  });

  it("a plain stopped tape says what Massive.com lists, quietly, and stays where it is; an unread row says nothing", () => {
    const gap = TAPE_WITH_RENAMED.stale.find((t) => t.ticker === "AAA")!;
    const ref = { symbol: "AAA", read_on: "2026-07-17", listed: true, active: false, type: "CS", delisted_utc: "2026-07-01" };
    const unread = { ...gap, security_id: "s-unread", ticker: "BBB", massive_ref: null };
    const tape = { ...TAPE_WITH_RENAMED, stale: [{ ...gap, massive_ref: ref }, unread] };
    h.status = { ...h.status, data: { ...STATUS_CURRENT, tape, price_repairs: REPAIRS } };
    renderAdmin();
    const [read, none] = within(screen.getByTestId("adm-stale-tapes")).getAllByRole("listitem");
    const line = within(read).getByTestId("adm-massive-ref");
    expect(line.textContent).toBe("Massive.com: CS, inactive, delisted 2026-07-01");
    expect(line).toHaveClass("adm-sub");
    expect(none.textContent).toContain("BBB");
    expect(within(none).queryByTestId("adm-massive-ref")).toBeNull();
    expect(screen.queryByTestId("adm-closed-tapes")).toBeNull(); // delisted there is evidence, never the closed class
  });

  it("without the panel (an older backend) every row stays in the freshness card", () => {
    h.status = { ...h.status, data: { ...STATUS_CURRENT, tape: TAPE_WITH_RENAMED } };
    const { unmount } = renderAdmin("prices-splits");
    expect(screen.queryByTestId("adm-price-repairs")).toBeNull();
    unmount();
    renderAdmin();
    expect(screen.getByTestId("adm-stale-tapes").textContent).toContain("VRME");
  });
});

describe("Admin — the split list's review count (split plan S1)", () => {
  it("is a loud line only when a split needs review", () => {
    h.status = { ...h.status, data: { ...STATUS_CURRENT, splits_needs_review: 3 } };
    renderAdmin();
    expect(screen.getByTestId("adm-splits-count").textContent).toContain("3 split(s) need your review");
    // the Splits panel is on another tab: the line links there instead of pointing down the page
    expect(within(screen.getByTestId("adm-splits-count")).getByRole("link")).toHaveAttribute(
      "href",
      "/admin/prices-splits",
    );
  });

  it("renders nothing at zero, or from an older backend without the field", () => {
    h.status = { ...h.status, data: { ...STATUS_CURRENT, splits_needs_review: 0 } };
    renderAdmin();
    expect(screen.queryByTestId("adm-splits-count")).toBeNull();
  });
});

describe("Admin — the fundamentals set-aside count (migration 0062)", () => {
  it("is a quiet line only when a stored row is set aside", () => {
    h.status = { ...h.status, data: { ...STATUS_CURRENT, fundamentals_set_aside: 79 } };
    renderAdmin();
    const line = screen.getByTestId("adm-fundamentals-set-aside");
    expect(line.textContent).toContain("79 stored revenue row(s) set aside");
    expect(line.className).toContain("adm-quiet");
  });

  it("renders nothing at zero, or from an older backend without the field", () => {
    h.status = { ...h.status, data: { ...STATUS_CURRENT, fundamentals_set_aside: 0 } };
    renderAdmin();
    expect(screen.queryByTestId("adm-fundamentals-set-aside")).toBeNull();
    h.status = { ...h.status, data: { ...STATUS_CURRENT } };
    renderAdmin();
    expect(screen.queryByTestId("adm-fundamentals-set-aside")).toBeNull();
  });
});

describe("Admin — share counts and cash/burn left in a workspace (V2 W0b)", () => {
  it("is one loud line naming the move only when such rows exist", () => {
    h.status = { ...h.status, data: { ...STATUS_CURRENT, platform_rows_in_workspaces: 2 } };
    renderAdmin();
    const line = screen.getByTestId("adm-platform-rows-in-workspaces");
    expect(line.textContent).toContain(
      "2 share-count or cash/burn row(s) sit in a workspace; V2 reads none of them.",
    );
    expect(line.textContent).toContain("python -m pipeline.v2_cutover move-platform-facts --apply");
    expect(line.className).toContain("adm-loud");
  });

  it("renders nothing at zero, or from an older backend without the field", () => {
    h.status = { ...h.status, data: { ...STATUS_CURRENT, platform_rows_in_workspaces: 0 } };
    renderAdmin();
    expect(screen.queryByTestId("adm-platform-rows-in-workspaces")).toBeNull();
    h.status = { ...h.status, data: { ...STATUS_CURRENT } };
    renderAdmin();
    expect(screen.queryByTestId("adm-platform-rows-in-workspaces")).toBeNull();
  });
});

describe("Admin — cards left on the data tenant (auth PR 2)", () => {
  it("is one loud line only when a card sits on the data tenant", () => {
    h.status = { ...h.status, data: { ...STATUS_CURRENT, data_tenant_theses: 2 } };
    renderAdmin();
    const line = screen.getByTestId("adm-data-tenant-theses");
    expect(line.textContent).toContain("2 card(s) sit on the data tenant");
    expect(line.className).toContain("adm-loud");
  });

  it("renders nothing at zero, or from an older backend without the field", () => {
    h.status = { ...h.status, data: { ...STATUS_CURRENT, data_tenant_theses: 0 } };
    renderAdmin();
    expect(screen.queryByTestId("adm-data-tenant-theses")).toBeNull();
    h.status = { ...h.status, data: { ...STATUS_CURRENT } };
    renderAdmin();
    expect(screen.queryByTestId("adm-data-tenant-theses")).toBeNull();
  });
});

describe("Admin — a run shown that is not the newest", () => {
  it("each job's line says its newest record could not be read, or could not be saved", () => {
    const line = { line: "x", ran_at: "2026-10-24T03:01:10Z", attention: false };
    h.status = {
      ...h.status,
      data: {
        ...STATUS_CURRENT,
        editions_nightly: { ...line, newer_unreadable: 1 },
        master_refresh: { ...line, newer_unreadable: 2 },
        platform_extraction: { ...line, run_kind: "backfill", unsaved_at: "2026-10-25T03:00:00Z" },
      },
    };
    renderAdmin();
    const gap = (id: string) => screen.getByTestId(`${id}-gap`);
    expect(gap("adm-editions-nightly").textContent).toBe(
      "The newest run's record could not be read; showing the run before it.",
    );
    expect(gap("adm-editions-nightly").className).toContain("adm-loud");
    expect(gap("adm-master-refresh").textContent).toBe(
      "The 2 newest run records could not be read; showing an earlier run.",
    );
    expect(gap("adm-platform-extraction").textContent).toBe(
      "A run on 2026-10-25 03:00 UTC could not save its record, so its result is not shown.",
    );
  });

  it("the nightly run's own damaged record is said on Cron health, the feed blocks and Prices & splits", () => {
    h.status = { ...h.status, data: { ...STATUS_CURRENT, runs_unreadable: 1 } };
    const { unmount } = renderAdmin();
    expect(screen.getByTestId("adm-cron-run-gap")).toHaveTextContent("showing the run before it");
    expect(screen.getByTestId("adm-feeds-run-gap")).toHaveTextContent("showing the run before it");
    unmount();
    renderAdmin("prices-splits");
    expect(screen.getByTestId("adm-prices-run-gap")).toHaveTextContent("showing the run before it");
  });

  it("says nothing when the newest record was read", () => {
    h.status = { ...h.status, data: { ...STATUS_CURRENT, runs_unreadable: 0 } };
    renderAdmin();
    expect(screen.queryByTestId("adm-cron-run-gap")).toBeNull();
    expect(screen.queryByTestId("adm-feeds-run-gap")).toBeNull();
  });

  it("the run history never says no runs when its records could not be read", () => {
    h.runs = { ...h.runs, data: { runs: [], unreadable: 3 } };
    renderAdmin("runs-backups");
    expect(screen.queryByText("no runs recorded yet")).toBeNull();
    expect(screen.getByTestId("adm-hist-unreadable")).toHaveTextContent("3 run record(s) could not be read");
  });
});

describe("Admin — the Scoreboard editions nightly line (editions S5)", () => {
  const LINE = "Edition 1 · page for Oct 23 added · 10 theses · self-check passed";

  it("renders the backend's line quietly on a normal night", () => {
    h.status = {
      ...h.status,
      data: {
        ...STATUS_CURRENT,
        editions_nightly: { line: LINE, ran_at: "2026-10-24T03:01:10Z", night: "2026-10-23", attention: false },
      },
    };
    renderAdmin();
    const line = screen.getByTestId("adm-editions-nightly");
    expect(line.textContent).toBe(LINE);
    expect(line.className).toContain("adm-quiet");
  });

  it("is loud only when the self-check found a mismatch or the job crashed", () => {
    h.status = {
      ...h.status,
      data: {
        ...STATUS_CURRENT,
        editions_nightly: {
          line: "Edition 1 · page for Oct 23 added · 10 theses · self-check: 1 thesis differs from the recorded call",
          ran_at: "2026-10-24T03:01:10Z",
          night: "2026-10-23",
          attention: true,
        },
      },
    };
    renderAdmin();
    expect(screen.getByTestId("adm-editions-nightly").className).toContain("adm-loud");
  });

  it("renders nothing before the job has run, or from an older backend", () => {
    h.status = { ...h.status, data: { ...STATUS_CURRENT, editions_nightly: null } };
    renderAdmin();
    expect(screen.queryByTestId("adm-editions-nightly")).toBeNull();
    h.status = { ...h.status, data: { ...STATUS_CURRENT } };
    renderAdmin();
    expect(screen.queryByTestId("adm-editions-nightly")).toBeNull();
  });
});

describe("Admin — the company-list line (the weekly master refresh)", () => {
  const LINE = "Company list · refreshed Oct 25 · 3 new · 2 renames · 0 conflicts";

  it("renders the backend's line quietly, loud only on a conflict or a failure, nothing before a run", () => {
    h.status = {
      ...h.status,
      data: { ...STATUS_CURRENT, master_refresh: { line: LINE, ran_at: "2026-10-25T13:00:40Z", attention: false } },
    };
    renderAdmin();
    const line = screen.getByTestId("adm-master-refresh");
    expect(line.textContent).toBe(LINE);
    expect(line.className).toContain("adm-quiet");
    h.status = {
      ...h.status,
      data: {
        ...STATUS_CURRENT,
        master_refresh: { line: LINE.replace("0 conflicts", "1 conflicts"), ran_at: "2026-10-25T13:00:40Z", attention: true },
      },
    };
    renderAdmin();
    expect(screen.getAllByTestId("adm-master-refresh").at(-1)?.className).toContain("adm-loud");
  });

  it("renders nothing before the job has run, or from an older backend", () => {
    h.status = { ...h.status, data: { ...STATUS_CURRENT, master_refresh: null } };
    renderAdmin();
    expect(screen.queryByTestId("adm-master-refresh")).toBeNull();
  });

  it("links to Prices & splits only when the run left a conflict (S28)", () => {
    h.status = {
      ...h.status,
      data: { ...STATUS_CURRENT, master_refresh: { line: LINE, ran_at: "2026-10-25T13:00:40Z", attention: false } },
    };
    renderAdmin();
    expect(screen.queryByTestId("adm-master-refresh-link")).toBeNull();
    h.status = {
      ...h.status,
      data: {
        ...STATUS_CURRENT,
        master_refresh: {
          line: LINE.replace("0 conflicts", "1 conflicts"),
          ran_at: "2026-10-25T13:00:40Z",
          attention: true,
          conflicts: [{ kind: "rename", cik: "0001990035", ticker: "SXPN", holders: [] }],
        },
      },
    };
    renderAdmin();
    expect(screen.getByTestId("adm-master-refresh-link")).toHaveAttribute("href", "/admin/prices-splits");
  });
});

describe("Admin — the shared-facts line (V2 W3c background extraction)", () => {
  const LINE =
    "Shared facts · Nov 13: 3 extracted: 2 applied, 1 to the steward, 0 nothing found · 9 SEC requests · 41s";

  it("renders the backend's line quietly, loud only on attention, nothing before a run", () => {
    h.status = {
      ...h.status,
      data: {
        ...STATUS_CURRENT,
        platform_extraction: { line: LINE, ran_at: "2026-11-14T03:43:12Z", run_kind: "nightly", attention: false },
      },
    };
    renderAdmin();
    const line = screen.getByTestId("adm-platform-extraction");
    expect(line.textContent).toBe(LINE);
    expect(line.className).toContain("adm-quiet");
    h.status = {
      ...h.status,
      data: {
        ...STATUS_CURRENT,
        platform_extraction: {
          line: "Shared facts · Nov 13: 0 extracted · 1 failed (ACME: SEC unreachable)",
          ran_at: "2026-11-14T03:43:12Z",
          run_kind: "nightly",
          attention: true,
        },
      },
    };
    renderAdmin();
    expect(screen.getAllByTestId("adm-platform-extraction").at(-1)?.className).toContain("adm-loud");
  });

  it("renders nothing before a run, or from an older backend", () => {
    h.status = { ...h.status, data: { ...STATUS_CURRENT, platform_extraction: null } };
    renderAdmin();
    expect(screen.queryByTestId("adm-platform-extraction")).toBeNull();
  });
});

describe("Admin — missing closing prices (2026-10-23)", () => {
  // synthetic companies; the line is the backend's own (the FE renders, never composes)
  const QUIET_LINE =
    "Closing prices · 3 of 679 companies had no close for Oct 23 at the night's run (1 OTC, a known issue) · usually arrive with the next night's pull";
  let n = 0;
  const row = (ticker: string, extra: Record<string, unknown> = {}) => ({
    security_id: `00000000-0000-0000-0000-${String(++n).padStart(12, "0")}`,
    ticker,
    session: "2026-10-23",
    edge: "2026-10-22",
    reason: "no_bar",
    error: null,
    loud: false,
    usual_late: false,
    late_nights: 1,
    judged_nights: 20,
    otc: false,
    ...extra,
  });
  const QUIET = {
    asof: "2026-10-23",
    ran_at: "2026-10-24T02:30:00+00:00",
    session: "2026-10-23",
    is_session: true,
    judged: 679,
    line: QUIET_LINE,
    missing: [
      row("PINK", { otc: true, usual_late: true, late_nights: 15 }),
      row("CHRON", { usual_late: true, late_nights: 12 }),
      row("ONCE"),
    ],
    still_missing: [] as ReturnType<typeof row>[],
    loud_lines: [] as string[],
    arrived: [
      {
        security_id: "00000000-0000-0000-0000-00000000aaaa",
        ticker: "ARRV",
        session: "2026-10-22",
        lag_h: 24.1,
        otc: false,
      },
    ],
    error: null as string | null,
  };

  it("says how many closes came from Massive.com under the line: quiet, loud when the backend says so, else absent", () => {
    const filled = { ...QUIET, filled_line: "Closing prices from Massive.com · 3 of 679", filled_loud: false };
    h.status = { ...h.status, data: { ...STATUS_CURRENT, missing_closes: filled } };
    const { unmount } = renderAdmin();
    expect(screen.getByTestId("adm-filled-closes").className).toContain("adm-quiet");
    unmount();
    h.status = { ...h.status, data: { ...STATUS_CURRENT, missing_closes: { ...filled, filled_loud: true } } };
    const loud = renderAdmin();
    expect(screen.getByTestId("adm-filled-closes").className).toContain("adm-loud");
    loud.unmount();
    h.status = { ...h.status, data: { ...STATUS_CURRENT, missing_closes: QUIET } };
    renderAdmin();
    expect(screen.queryByTestId("adm-filled-closes")).toBeNull();
    expect(screen.queryByTestId("adm-reread-closes")).toBeNull();
  });

  it("says what the second read of the previous session's file changed, always quiet", () => {
    const line = "Massive.com re-read · the file for Oct 20 was read again: 3 stored bar(s) updated";
    h.status = { ...h.status, data: { ...STATUS_CURRENT, missing_closes: { ...QUIET, reread_line: line } } };
    renderAdmin();
    expect(screen.getByTestId("adm-reread-closes").textContent).toBe(line);
    expect(screen.getByTestId("adm-reread-closes").className).toContain("adm-quiet");
  });

  it("renders the night's line QUIETLY, expanding to each company with its marker and the arrivals", () => {
    h.status = { ...h.status, data: { ...STATUS_CURRENT, missing_closes: QUIET } };
    renderAdmin();
    const block = screen.getByTestId("adm-missing-closes");
    const summary = block.querySelector("summary");
    expect(summary?.textContent).toBe(QUIET_LINE);
    expect(summary?.className).toContain("adm-quiet");
    expect(block.querySelector(".adm-loud")).toBeNull();
    expect(screen.queryByTestId("adm-missing-closes-loud")).toBeNull();
    // the OTC company says the known issue (not the generic usual-late); another chronic one says usually late
    expect(screen.getAllByTestId("adm-mc-otc")).toHaveLength(1);
    const usual = screen.getAllByTestId("adm-mc-usual");
    expect(usual).toHaveLength(1);
    expect(usual[0].textContent).toContain("usually late (12 of 20 nights)");
    expect(block.textContent).toContain("ONCE");
    expect(screen.getByTestId("adm-mc-arrived").textContent).toContain(
      "late, arrived: the 2026-10-22 close, 24.1 h after the pass that missed it",
    );
  });

  it("is LOUD only for an older session's close still missing after a later session's pass", () => {
    const loud = {
      ...QUIET,
      still_missing: [
        row("STUCK", { session: "2026-10-21", edge: "2026-10-20", loud: true }),
        row("WAIT", { session: "2026-10-22", loud: false }),
      ],
      loud_lines: ["1 company still has no close for Oct 21: STUCK"],
    };
    h.status = { ...h.status, data: { ...STATUS_CURRENT, missing_closes: loud } };
    renderAdmin();
    const block = screen.getByTestId("adm-missing-closes-loud");
    expect(block.querySelector(".adm-loud")?.textContent).toBe(
      "1 company still has no close for Oct 21: STUCK",
    );
    expect(block.textContent).toContain("STUCK");
    expect(block.textContent).not.toContain("WAIT"); // a not-yet-loud close stays in the quiet list
    expect(screen.getByTestId("adm-missing-closes").textContent).toContain("WAIT");
  });

  it("renders a clean night as one quiet line", () => {
    const clean = {
      ...QUIET,
      line: "Closing prices · all 679 companies had a close for Oct 23 at the night's run",
      missing: [],
      arrived: [],
    };
    h.status = { ...h.status, data: { ...STATUS_CURRENT, missing_closes: clean } };
    renderAdmin();
    const line = screen.getByTestId("adm-missing-closes");
    expect(line.textContent).toBe(clean.line);
    expect(line.className).toContain("adm-quiet");
  });

  it("renders nothing from an older backend (no field)", () => {
    h.status = { ...h.status, data: { ...STATUS_CURRENT } };
    renderAdmin();
    expect(screen.queryByTestId("adm-missing-closes")).toBeNull();
    expect(screen.queryByTestId("adm-missing-closes-loud")).toBeNull();
  });

  it("shows the same pass's Massive.com cross-check on Record freshness", () => {
    const crosscheck = {
      session: "2026-10-23",
      status: "on",
      compared: 679,
      disagree: 1,
      line: "Massive.com cross-check · Oct 23: 679 compared, 1 disagree",
      rows: [{ security_id: "s1", ticker: "OFF", kind: "disagree", ours: 5, massive: 10, ratio: 0.5 }],
    };
    h.status = { ...h.status, data: { ...STATUS_CURRENT, missing_closes: { ...QUIET, crosscheck } } };
    renderAdmin();
    expect(screen.getByTestId("adm-crosscheck").textContent).toContain("1 Yahoo price disagrees with Massive.com");
    expect(screen.getByTestId("adm-xc-row").textContent).toContain("OFF");
  });

  it("says so, loudly, when the check could not run", () => {
    const failed = { ...QUIET, error: "OperationalError: db down" };
    h.status = { ...h.status, data: { ...STATUS_CURRENT, missing_closes: failed } };
    renderAdmin();
    expect(screen.getByTestId("adm-missing-closes-error").className).toContain("adm-loud");
  });
});

describe("Admin — the automatic cut's line (editions S7)", () => {
  const LINE =
    "Edition 2 · data repair: re-scaled 40 stored price bar(s) onto the split list's scale · includes data " +
    "that arrived since Edition 1 · 12 company-nights changed";

  it("renders the backend's line quietly after a cut", () => {
    h.status = {
      ...h.status,
      data: {
        ...STATUS_CURRENT,
        editions_cut: { line: LINE, published_at: "2026-10-24T03:05:00Z", number: 2, attention: false },
      },
    };
    renderAdmin();
    const line = screen.getByTestId("adm-editions-cut");
    expect(line.textContent).toBe(LINE);
    expect(line.className).toContain("adm-quiet");
  });

  it("renders nothing when no cut happened in the last seven days, or from an older backend", () => {
    h.status = { ...h.status, data: { ...STATUS_CURRENT, editions_cut: null } };
    renderAdmin();
    expect(screen.queryByTestId("adm-editions-cut")).toBeNull();
  });

  it("is loud only for an unexplained change", () => {
    h.status = {
      ...h.status,
      data: {
        ...STATUS_CURRENT,
        editions_cut: {
          line: "Edition 2 · unexplained change · includes data that arrived since Edition 1 · 3 company-nights changed",
          published_at: "2026-10-24T03:05:00Z",
          number: 2,
          attention: true,
        },
      },
    };
    renderAdmin();
    expect(screen.getByTestId("adm-editions-cut").className).toContain("adm-loud");
  });
});

describe("Admin — the Shared facts card (V2 W4c)", () => {
  it("mounts, quiet, with the queue empty", () => {
    renderAdmin("facts-flags");
    const card = screen.getByTestId("adm-shared-facts");
    expect(card).toHaveTextContent("Nothing awaits you here");
    expect(screen.getByLabelText("Find a company (ticker or name)")).toBeInTheDocument();
    expect(screen.queryByTestId("sf-queue")).toBeNull();
    // it leads its tab, the Data flags card after it; the record-freshness card is the Overview's, not here
    expect(screen.getByTestId("adm-panel-facts-flags").firstElementChild).toBe(card);
    expect(screen.queryByTestId("adm-fresh")).toBeNull();
  });

  it("names a waiting company loudly in its section card and renders no Other work footer", () => {
    h.queue = {
      data: {
        items: [
          {
            security_id: "00000000-0000-4000-8000-000000000001",
            ticker: "ACME",
            name: "Acme Corp",
            cards: 2,
            pen_only: false,
            waiting_since: "2026-07-10T00:00:00Z",
            shares: {
              state: "awaiting_steward",
              candidate: {
                id: "00000000-0000-4000-8000-000000000900",
                security_id: "00000000-0000-4000-8000-000000000001",
                fact_type: "shares_outstanding",
                outcome: "flag",
                flags: ["stale-cover"],
                passages_unreadable: 0,
                recorded_at: "2026-07-10T00:00:00Z",
                shares: 1000000,
                event_date: "2026-06-30",
              },
              value: null,
            },
            cash_burn: null,
            open_flags: 0,
          },
        ],
        total: 1,
        pen_only_total: 0,
        section_counts: { facts: 1, shares_outstanding: 1, user_flags: 0, cash_burn: 0 },
        flag_counts: { shares_outstanding: [{ flag: "stale-cover", count: 1 }], cash_burn: [] },
      },
      isLoading: false,
      isError: false,
      error: null,
    };
    h.status = {
      ...(h.status as Record<string, unknown>),
      data: { ...STATUS_CURRENT, splits_needs_review: 2 },
    };
    renderAdmin("facts-flags");
    expect(screen.getByTestId("sf-section-shares-count")).toHaveTextContent("1 owed");
    expect(screen.queryByTestId("sf-other")).toBeNull();
  });

  it("is not shown while the status is unavailable", () => {
    h.status = { data: undefined, isLoading: false, error: new Error("boom"), refetch: vi.fn() };
    renderAdmin("facts-flags");
    expect(screen.queryByTestId("adm-shared-facts")).toBeNull();
  });
});

describe("Admin — tabs (/admin/:tab, docs/ADMIN.md Layout)", () => {
  const tab = (slug: string) => screen.getByTestId(`adm-tab-${slug}`);

  it("shows the tab it is handed, and an unknown or absent slug shows the Overview", () => {
    const { unmount } = renderAdmin("insiders");
    expect(screen.getByRole("tablist", { name: "Admin" })).toBeInTheDocument();
    expect(screen.getAllByRole("tab").map((t) => t.textContent)).toEqual([
      "Overview",
      "Insiders",
      "Prices & splits",
      "Facts & flags",
      "Cash & burn",
      "Stale companies",
      "Onboarding",
      "Runs & backups",
      "Issues",
      "Model routing",
      "Users",
    ]);
    expect(tab("insiders")).toHaveAttribute("aria-selected", "true");
    expect(tab("overview")).toHaveAttribute("aria-selected", "false");
    expect(screen.getByRole("tabpanel", { name: "Insiders" })).toBeInTheDocument();
    expect(screen.queryByTestId("adm-fresh")).toBeNull();
    unmount();

    for (const slug of ["junk", undefined]) {
      const r = renderAdmin(slug);
      expect(tab("overview")).toHaveAttribute("aria-selected", "true");
      expect(screen.getByTestId("adm-fresh")).toBeInTheDocument();
      r.unmount();
    }
  });

  it("puts each card on its tab: freshness, cron and owed on the Overview; run, backups and history together", () => {
    const { unmount } = renderAdmin();
    for (const id of ["adm-fresh", "adm-cron", "adm-owed"]) expect(screen.getByTestId(id)).toBeInTheDocument();
    for (const id of ["adm-run", "adm-backups", "adm-hist", "adm-shared-facts"]) {
      expect(screen.queryByTestId(id)).toBeNull();
    }
    unmount();
    renderAdmin("runs-backups");
    for (const id of ["adm-run", "adm-backups", "adm-hist"]) expect(screen.getByTestId(id)).toBeInTheDocument();
    for (const id of ["adm-fresh", "adm-cron", "adm-owed"]) expect(screen.queryByTestId(id)).toBeNull();
  });

  it("a click on another tab asks for its slug; the active tab asks for nothing", async () => {
    const user = userEvent.setup();
    const onSelectTab = vi.fn();
    render(
      <MemoryRouter>
        <Admin tab="overview" onSelectTab={onSelectTab} />
      </MemoryRouter>,
    );
    await user.click(tab("overview"));
    expect(onSelectTab).not.toHaveBeenCalled();
    await user.click(tab("runs-backups"));
    expect(onSelectTab).toHaveBeenCalledWith("runs-backups");
  });

  it("a run in flight survives a tab change (the job state lives above the tabs)", async () => {
    const user = userEvent.setup();
    h.start = {
      mutate: vi.fn((_v: unknown, o?: { onSuccess?: (r: { job_id: string }) => void }) =>
        o?.onSuccess?.({ job_id: "j1" }),
      ),
      isPending: false,
      isError: false,
      error: null,
    };
    h.job = { data: { job_id: "j1", status: "running", result: null, error: null }, isError: false };
    const { rerender } = render(
      <MemoryRouter>
        <Admin tab="runs-backups" />
      </MemoryRouter>,
    );
    await user.click(screen.getByRole("button", { name: "Run daily now" }));
    rerender(
      <MemoryRouter>
        <Admin tab="overview" />
      </MemoryRouter>,
    );
    expect(screen.queryByTestId("adm-run")).toBeNull();
    rerender(
      <MemoryRouter>
        <Admin tab="runs-backups" />
      </MemoryRouter>,
    );
    expect(screen.getByRole("button", { name: "Running…" })).toBeDisabled();
  });
});

describe("Admin — what each tab owes (useAdminOwed: the cards' own counts)", () => {
  // the queues' reads, each with something owed: the counts are the cards' own (list lengths, the API's count)
  const owing = () => {
    h.amends = { data: { owed: [{}, {}], auto: [{}], total: 3 }, isError: false, error: null };
    h.holds = { data: { total: 20, counts: { owed: 16 }, owed: [{}] }, isError: false, error: null };
    h.splits = {
      data: { needs_review: [{}, {}, {}], unlisted_jumps: [{}], announced: [], confirmed: [], set_aside: [], total: 3 },
      isError: false,
      error: null,
    };
    // 5 companies wait outside the pens: 3 on Share count (2 of them also on Cash and burn), 1 with a user flag, 1 with
    // an audit finding
    h.queue = {
      data: {
        items: [],
        total: 7,
        pen_only_total: 2,
        // one company waits on two of Facts & flags' cards: 4 companies (`facts`), 5 card rows
        section_counts: { facts: 4, shares_outstanding: 3, user_flags: 1, audit_findings: 1, cash_burn: 2 },
      },
      isLoading: false,
      isError: false,
      error: null,
    };
    // 3 to decide; the folded Decided and No permanent reason lists are never owed
    h.stale = {
      data: { to_decide: [{}, {}, {}], decided: [{}, {}], no_reason: [{}, {}, {}, {}] },
      isError: false,
      error: null,
    };
    h.onboarding = {
      data: { ...(h.onboarding.data as Record<string, unknown>), pending: [{ status: "failed" }, { status: "queued" }] },
      isError: false,
      error: null,
    };
    h.status = {
      ...h.status,
      data: {
        ...STATUS_CURRENT,
        price_repairs: {
          renamed: [{ security_id: "r1" }],
          unpriceable: [{ security_id: "u1" }],
          successor: [],
          acknowledged: [{ security_id: "a1" }],
          closed: [],
          applied: [],
        },
        // S28 — one owed conflict (touching a live basket, not acknowledged) and one not (quiet, never counted)
        master_refresh: {
          line: "Company list · refreshed Nov 28 · 0 new · 0 renames · 2 conflicts",
          ran_at: "2026-11-28T14:05:00Z",
          attention: true,
          conflicts: [
            { kind: "rename", cik: "0001990001", ticker: "GXRO", touches_basket: true, owed: true, holders: [] },
            { kind: "new_class", cik: "0001990033", ticker: "SXAT", touches_basket: false, owed: false, holders: [] },
          ],
        },
      },
    };
  };
  const count =(slug: string) => screen.queryByTestId(`adm-tab-count-${slug}`);

  it("labels each tab with what is owed there, loud", () => {
    owing();
    renderAdmin();
    expect(count("insiders")).toHaveTextContent("18"); // 2 amendments + 16 held rows (the API's count)
    // 1 renamed + 1 never priced + 1 conflict touching a basket + 3 to review + 1 jump
    expect(count("prices-splits")).toHaveTextContent("7");
    // its companies, each once (`facts`: 4, though its three cards list 3 + 1 + 1), cash and burn left out; Cash &
    // burn its own section's count
    expect(count("facts-flags")).toHaveTextContent("4");
    expect(count("cash-burn")).toHaveTextContent("2");
    expect(count("stale-companies")).toHaveTextContent("3"); // To decide only, not Decided or No permanent reason
    expect(count("onboarding")).toHaveTextContent("1"); // the failed name, not the queued one
    for (const slug of ["insiders", "prices-splits", "facts-flags", "cash-burn", "stale-companies", "onboarding"]) {
      expect(count(slug)?.className).toContain("adm-loud");
    }
    // nothing is owed on the Overview or Runs & backups: no badge at all
    expect(count("overview")).toBeNull();
    expect(count("runs-backups")).toBeNull();
  });

  it("never puts a badge on a tab owing nothing, quiet or otherwise", () => {
    h.status = {
      ...h.status,
      data: {
        ...STATUS_CURRENT,
        price_repairs: {
          renamed: [],
          unpriceable: [],
          successor: [],
          acknowledged: [{ security_id: "a1" }],
          closed: [],
          applied: [],
        },
      },
    };
    renderAdmin();
    expect(screen.queryAllByTestId(/^adm-tab-count-/)).toHaveLength(0);
    expect(screen.getByRole("tab", { name: "Insiders" })).toHaveTextContent(/^Insiders$/);
  });

  it("the Issues tab owes nothing: a quiet muted count of what is open, absent at zero", () => {
    const first = renderAdmin();
    expect(screen.queryByTestId("adm-tab-quiet-issues")).toBeNull();
    expect(screen.getByRole("tab", { name: "Issues" })).toHaveTextContent(/^Issues$/);
    first.unmount();
    const item = { area: "jobs", kind: "step_failed", label: "A scheduled job failed", count: 1 };
    h.issues = {
      data: { days: 7, open: [item, { ...item, area: "values", kind: "change_stamp_failed" }], recent: [], facts: [], read_error: false },
      isError: false,
      error: null,
    };
    const second = renderAdmin("insiders");
    const quiet = screen.getByTestId("adm-tab-quiet-issues");
    expect(quiet).toHaveTextContent("2");
    expect(quiet.className).toContain("adm-sub");
    expect(quiet.className).not.toContain("adm-loud");
    // never the owed badge, and never on the Overview's Owed card
    expect(count("issues")).toBeNull();
    second.unmount();
    renderAdmin();
    expect(screen.queryByTestId("adm-owed-issues")).toBeNull();
  });

  it("the Issues tab draws its own read, not the status read", () => {
    h.status = { data: undefined, isLoading: true, error: null, refetch: vi.fn() };
    renderAdmin("issues");
    expect(screen.queryByText("Reading the run record…")).toBeNull();
    expect(screen.getByTestId("adm-panel-issues")).toHaveTextContent("Nothing open.");
  });

  it("a read that has not answered gives its tab no count (never a guessed zero)", () => {
    h.amends = { data: undefined, isError: false, error: null };
    h.holds = { data: undefined, isError: false, error: null };
    renderAdmin();
    expect(count("insiders")).toBeNull();
    expect(screen.getByTestId("adm-owed-amendments")).toHaveTextContent("not read yet");
  });

  it("a read that failed says so on the Owed list, and its tab carries no count", () => {
    h.splits = { data: undefined, isError: true, error: { detail: "boom" } };
    renderAdmin();
    expect(screen.getByTestId("adm-owed-splits")).toHaveTextContent("could not be read (its tab says why)");
    expect(screen.getByTestId("adm-owed-splits")).not.toHaveTextContent("nothing owed");
    expect(count("prices-splits")).toBeNull();
  });

  it("S31: a successor issuer owes its predecessor link on the Owed list and the tab, until a link stands", () => {
    owing();
    const row = (id: string, linked: Record<string, unknown> | null) => ({
      security_id: id,
      ticker: null,
      theses: [],
      member_cik: "0002143673",
      succession_filings: [{ form: "8-K12B", filed: "2026-07-28", accession: "0001493152-26-034947", items: [] }],
      candidates: [],
      recommended: null,
      linked,
    });
    const link = {
      id: "l1",
      security_id: "p2",
      action: "link",
      predecessor_cik: "0001711570",
      successor_cik: "0002143673",
      basis: "operator:link-typed",
      created_at: "2026-12-01T15:00:00+00:00",
    };
    const data = h.status.data as Record<string, Record<string, unknown>>;
    h.status = {
      ...h.status,
      data: {
        ...data,
        price_repairs: {
          ...data.price_repairs,
          predecessor: [row("p1", null), row("p2", link)],
          predecessor_linked: [link],
        },
      },
    };
    renderAdmin();
    expect(screen.getByTestId("adm-owed-price-repairs")).toHaveTextContent(
      "1 successor issuer(s) owed a predecessor link · 1 renamed name(s) · 1 name(s) never priced",
    );
    expect(count("prices-splits")).toHaveTextContent("8"); // the 7 above + the one unlinked successor issuer
  });

  it("the Overview's Owed list: one line per queue, loud in the card's words, each a link to its tab", () => {
    owing();
    renderAdmin();
    const owed = screen.getByTestId("adm-owed");
    expect(within(owed).getAllByRole("listitem")).toHaveLength(9);
    const line = (key: string) => screen.getByTestId(`adm-owed-${key}`);
    expect(line("amendments")).toHaveTextContent("2 Form 4/A amendment(s) owed your decision");
    expect(line("holds")).toHaveTextContent("16 insider row(s) held and owed your decision");
    expect(line("price-repairs")).toHaveTextContent("1 renamed name(s) · 1 name(s) never priced");
    expect(line("company-list")).toHaveTextContent("1 conflict(s) owed: touch a live basket, not acknowledged");
    expect(line("splits")).toHaveTextContent(
      "3 split(s) need your review · 1 split-shaped jump(s) with no split listed",
    );
    expect(line("shared-facts")).toHaveTextContent(
      "3 companies on Share count · 1 company on User flags · 1 company on Audit findings",
    );
    expect(line("shared-facts")).not.toHaveTextContent(/cash/i);
    expect(line("cash-burn")).toHaveTextContent("2 companies await you");
    expect(line("cash-burn").querySelector(".adm-loud")).not.toBeNull();
    expect(line("stale-companies")).toHaveTextContent("3 companies to decide");
    expect(line("stale-companies").querySelector(".adm-loud")).not.toBeNull();
    expect(within(line("stale-companies")).getByRole("link", { name: "Stale companies" })).toHaveAttribute(
      "href",
      "/admin/stale-companies",
    );
    expect(line("onboarding")).toHaveTextContent("1 name(s) failed to load their history");
    expect(line("amendments").querySelector(".adm-loud")).not.toBeNull();
    expect(within(line("amendments")).getByRole("link", { name: "Insider amendments" })).toHaveAttribute(
      "href",
      "/admin/insiders",
    );
    expect(within(line("splits")).getByRole("link", { name: "Splits" })).toHaveAttribute(
      "href",
      "/admin/prices-splits",
    );
    expect(within(line("shared-facts")).getByRole("link", { name: "Shared facts" })).toHaveAttribute(
      "href",
      "/admin/facts-flags",
    );
    expect(within(line("cash-burn")).getByRole("link", { name: "Cash and burn" })).toHaveAttribute(
      "href",
      "/admin/cash-burn",
    );
  });

  it("counts a split you decided that needs your attention in the tab badge, as the Splits panel does", () => {
    h.splits = {
      data: {
        needs_review: [{}],
        unlisted_jumps: [],
        announced: [],
        confirmed: [{ needs_attention: ["Needs your attention: Massive.com stopped listing it."] }, {}],
        set_aside: [],
        total: 3,
      },
      isError: false,
      error: null,
    };
    renderAdmin();
    expect(screen.getByTestId("adm-owed-splits")).toHaveTextContent(
      "1 split(s) need your review · 1 split(s) you decided need your attention",
    );
    // SplitList's own "owed" count reads the same lists through splitsNeedingAttention: 1 + 1
    expect(count("prices-splits")).toHaveTextContent("2");
  });

  it("Stale companies: only Decided or No permanent reason rows owe nothing, so no badge and a quiet line", () => {
    h.stale = { data: { to_decide: [], decided: [{}], no_reason: [{}, {}] }, isError: false, error: null };
    renderAdmin();
    expect(count("stale-companies")).toBeNull();
    expect(screen.getByRole("tab", { name: "Stale companies" })).toHaveTextContent(/^Stale companies$/);
    const line = screen.getByTestId("adm-owed-stale-companies");
    expect(line).toHaveTextContent("nothing owed");
    expect(line.querySelector(".adm-loud")).toBeNull();
  });

  it("Stale companies: not read yet, then a failed read, never a guessed zero", () => {
    h.stale = { data: undefined, isError: false, error: null };
    const { unmount } = renderAdmin();
    expect(screen.getByTestId("adm-owed-stale-companies")).toHaveTextContent("not read yet");
    expect(count("stale-companies")).toBeNull();
    unmount();
    h.stale = { data: undefined, isError: true, error: { detail: "boom" } };
    renderAdmin();
    expect(screen.getByTestId("adm-owed-stale-companies")).toHaveTextContent("could not be read (its tab says why)");
    expect(count("stale-companies")).toBeNull();
  });

  it("Stale companies: a refetch that failed over a good read keeps the good count", () => {
    h.stale = { data: { to_decide: [{}], decided: [], no_reason: [] }, isError: true, error: { detail: "boom" } };
    renderAdmin();
    expect(count("stale-companies")).toHaveTextContent("1");
    expect(screen.getByTestId("adm-owed-stale-companies")).toHaveTextContent("1 company to decide");
  });

  it("a queue owing nothing says so quietly in the Owed list", () => {
    renderAdmin();
    const line = screen.getByTestId("adm-owed-splits");
    expect(line).toHaveTextContent("nothing owed");
    expect(line.querySelector(".adm-loud")).toBeNull();
  });

  it("a stalled onboarding queue is loud in the Owed list, though no name failed", () => {
    h.onboarding = {
      data: { ...(h.onboarding.data as Record<string, unknown>), stalled: "no run finished for 30 h" },
      isError: false,
      error: null,
    };
    renderAdmin();
    expect(screen.getByTestId("adm-owed-onboarding").querySelector(".adm-loud")).toHaveTextContent(
      "the queue stalled",
    );
    expect(count("onboarding")).toBeNull(); // the tab's count is the failed names: none failed
  });
});

describe("Admin — the long lists are capped (docs/ADMIN.md, Layout)", () => {
  const rowsOf = (testId: string) => screen.getByTestId(testId).querySelectorAll("tbody tr");

  it("Backups: the newest 10 snapshots, then show all N and show fewer; the last-snapshot line and Create stay on top", async () => {
    const user = userEvent.setup();
    const snaps = Array.from({ length: 12 }, (_, i) => ({
      ...BACKUP,
      name: `alphadeck-202607${String(21 - i).padStart(2, "0")}T143000.sql`,
      created_at: `2026-07-${String(21 - i).padStart(2, "0")}T14:30:00+00:00`,
    }));
    h.backups = { ...h.backups, data: { backups: snaps } };
    h.status = { ...h.status, data: { ...STATUS_CURRENT, last_backup: BACKUP } };
    renderAdmin("runs-backups");
    expect(rowsOf("adm-backups")).toHaveLength(10);
    const sec = screen.getByTestId("adm-backups");
    expect(sec).toHaveTextContent(snaps[0].name); // the newest first, as the server lists them
    expect(sec).not.toHaveTextContent(snaps[11].name);
    const toggle = screen.getByTestId("adm-backups-all");
    expect(toggle).toHaveTextContent("show all 12");
    // the age line and the trigger come before the list
    const table = sec.querySelector("table")!;
    for (const el of [screen.getByText(/last snapshot/), screen.getByRole("button", { name: "Create snapshot" })]) {
      expect(el.compareDocumentPosition(table) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    }
    await user.click(toggle);
    expect(rowsOf("adm-backups")).toHaveLength(12);
    expect(toggle).toHaveTextContent("show fewer");
    await user.click(toggle);
    expect(rowsOf("adm-backups")).toHaveLength(10);
  });

  it("a list that fits carries no toggle", () => {
    h.backups = { ...h.backups, data: { backups: [BACKUP, BACKUP_LABELED] } };
    renderAdmin("runs-backups");
    expect(screen.queryByTestId("adm-backups-all")).toBeNull();
    expect(screen.queryByTestId("adm-hist-all")).toBeNull();
  });

  it("Run history: the last 10 runs, then show all N", async () => {
    const runs = Array.from({ length: 12 }, (_, i) => ({
      ...OK_RUN,
      ran_at: `2026-07-${String(28 - i).padStart(2, "0")}T22:30:01+00:00`,
      asof: `2026-07-${String(28 - i).padStart(2, "0")}`,
    }));
    h.runs = { ...h.runs, data: { runs } };
    renderAdmin("runs-backups");
    expect(rowsOf("adm-hist")).toHaveLength(10);
    expect(screen.getByTestId("adm-hist")).toHaveTextContent("2026-07-28");
    expect(screen.getByTestId("adm-hist")).not.toHaveTextContent("2026-07-17");
    await userEvent.setup().click(screen.getByTestId("adm-hist-all"));
    expect(rowsOf("adm-hist")).toHaveLength(12);
  });

  it("a long health note is one line that opens on a click or a key; a short one is plain text", async () => {
    const user = userEvent.setup();
    const long = `INSIDER AMENDMENTS — ${Array.from({ length: 40 }, (_, i) => `0001628280-26-0${10000 + i}`).join(", ")}`;
    const LONG_RUN = { ...FROZEN_RUN, ran_at: "2026-07-21T22:30:00+00:00", problems: [long, "a second problem"] };
    const SHORT_RUN = { ...FROZEN_RUN, ran_at: "2026-07-22T22:30:00+00:00", problems: ["FROZEN"] };
    h.runs = { ...h.runs, data: { runs: [LONG_RUN, SHORT_RUN] } };
    renderAdmin("runs-backups");
    const notes = screen.getAllByTestId("adm-health-note");
    expect(notes).toHaveLength(1); // the short note opens nothing more: no toggle
    const [note] = notes;
    expect(note.tagName).toBe("BUTTON"); // keyboard reachable
    expect(note).toHaveAttribute("aria-expanded", "false");
    expect(note).toHaveClass("adm-health");
    expect(note).toHaveTextContent("(+1 more)");
    expect(note).toHaveAttribute("title", `${long}; a second problem`);
    await user.click(note);
    expect(note).toHaveAttribute("aria-expanded", "true");
    expect(note).toHaveClass("open");
    expect(note.querySelectorAll(".adm-health-p")).toHaveLength(2);
    expect(note).toHaveTextContent("a second problem");
    note.focus();
    await user.keyboard("{Enter}");
    expect(note).toHaveAttribute("aria-expanded", "false");
    const short = within(screen.getByTestId("adm-hist")).getByText("FROZEN");
    expect(short.tagName).toBe("SPAN");
  });
});

describe("Admin — a read that failed is never shown as none", () => {
  const withStatus = (over: Record<string, unknown>) => {
    h.status = { ...h.status, data: { ...STATUS_CURRENT, ...over } };
  };

  it("names each failed part on the Overview, and its queue is not 'nothing owed'", () => {
    withStatus({ data_tenant_theses: null, unread: ["price_repairs", "master_refresh", "data_tenant_theses"] });
    renderAdmin();
    const line = screen.getByTestId("adm-status-unread");
    expect(line).toHaveTextContent("the price feed repairs; the company-list refresh; the cards on the data tenant");
    expect(line.className).toContain("adm-loud");
    for (const id of ["price-repairs", "company-list"]) {
      expect(screen.getByTestId(`adm-owed-${id}`)).toHaveTextContent("could not be read");
      expect(screen.getByTestId(`adm-owed-${id}`)).not.toHaveTextContent("nothing owed");
    }
  });

  it("draws a card in place of each panel that could not be read", () => {
    withStatus({ unread: ["price_repairs", "master_refresh"] });
    renderAdmin("prices-splits");
    expect(screen.getByTestId("adm-price-repairs-unread")).toHaveTextContent("could not be read just now");
    expect(screen.getByTestId("adm-company-list-unread")).toHaveTextContent("could not be read just now");
  });

  it("an owed queue with unread rows says how many instead of 'nothing owed'", () => {
    withStatus({ master_refresh: { line: "Company list", attention: false, conflicts: [], renames: [], conflicts_unreadable: 3 } });
    renderAdmin();
    const owed = screen.getByTestId("adm-owed-company-list");
    expect(owed).toHaveTextContent("3 row(s) could not be read");
    expect(owed).not.toHaveTextContent("nothing owed");
  });

  it("counts the split-basis and missing-close rows and the leg failures that would not load", () => {
    withStatus({
      split_defects: { ...SPLIT_PANEL, defects: [], newly_flagged: [], unreadable: 2 },
      missing_closes: { asof: "2026-07-17", line: "No company was missing a close", missing: [], still_missing: [], arrived: [], unreadable: 1 },
      last_run: { ...OK_RUN, passenger_failures_unreadable: 1 },
    });
    renderAdmin();
    expect(screen.getByTestId("adm-split-unreadable")).toHaveTextContent("2 of the split-basis rows");
    expect(screen.getByTestId("adm-missing-closes-unreadable")).toHaveTextContent("1 of the missing-close rows");
    expect(screen.getByText(/1 more passenger leg failure\(s\) could not be read/)).toBeInTheDocument();
  });

  it("says nothing of it when every read answered", () => {
    withStatus({ unread: [] });
    const r = renderAdmin();
    expect(screen.queryByTestId("adm-status-unread")).toBeNull();
    r.unmount();
    renderAdmin("prices-splits");
    expect(screen.queryByTestId("adm-price-repairs-unread")).toBeNull();
    expect(screen.queryByTestId("adm-company-list-unread")).toBeNull();
  });
});
