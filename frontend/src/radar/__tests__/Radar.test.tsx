import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { MemoryRouter, useLocation } from "react-router";

import { Radar } from "../Radar";

// The Radar V2 page under test with API hooks stubbed: all 4 tabs (?tab=), Playbook filter (?playbook=),
// Signal vs. Broad term separation, Signal-only toggle, reversible Send to Build Studio, and Lifecycle links.

const h = vi.hoisted(() => ({
  q: { isLoading: false, error: null as unknown, data: null as unknown },
  attach: { isPending: false, error: null as unknown, mutate: vi.fn() },
  sendInbox: { isPending: false, error: null as unknown, mutate: vi.fn() },
  catalyst: { isPending: false, error: null as unknown, mutate: vi.fn() },
  fundAttach: { isPending: false, error: null as unknown, mutate: vi.fn() },
  ipos: { isLoading: false, error: null as unknown, data: null as unknown },
  iposCalls: [] as { days?: number; matchedOnly?: boolean }[],
  lifecycle: { isLoading: false, error: null as unknown, data: null as unknown },
  playbooks: { isLoading: false, error: null as unknown, data: [] as unknown[] },
}));

vi.mock("../../api/buildHooks", () => ({
  usePlaybooks: () => h.playbooks,
}));

vi.mock("../../api/hooks", () => ({
  useRadarSpac: () => h.q,
  useSpacAttach: () => h.attach,
  useRadarSendToInbox: () => h.sendInbox,
  useSpacCatalyst: () => h.catalyst,
  useFundAttach: () => h.fundAttach,
  useRadarIpos: (opts: { days?: number; matchedOnly?: boolean }) => {
    h.iposCalls.push(opts);
    return h.ipos;
  },
  useRadarLifecycle: () => h.lifecycle,
  useRadarFunds: () => ({
    isLoading: false,
    error: null,
    data: {
      filings: [],
      counts: {
        filings: 0,
        funds: 0,
        matched_funds: 0,
        unmatched_funds: 0,
        private_held_back_funds: 0,
        private_held_back_filings: 0,
      },
      window_days: 90,
      include_private: false,
      matched_only: true,
    },
  }),
}));

const EVENT = {
  cik: "0000002222",
  ticker: "LIVE",
  company_name: "Live Shell Acquisition Corp",
  security_id: "sid-2",
  form: "425",
  items: null,
  filed: "2026-08-04",
  accession: "acc-2201",
  url: "https://www.sec.gov/x-index.htm",
  deal_state: "announced",
  in_basket_of: [],
  in_inbox_of: [],
  matches: [
    {
      thesis_id: "t-1",
      thesis_name: "Rainbow Rush",
      signal_terms: ["psilocybin"],
      broad_terms: ["real-world assets"],
      truncated: false,
    },
  ],
};

const BROAD_ONLY_EVENT = {
  ...EVENT,
  cik: "0000003333",
  ticker: "BRDO",
  company_name: "Broad Acquisition Holdings",
  security_id: "sid-3",
  accession: "acc-3301",
  matches: [
    {
      thesis_id: "t-2",
      thesis_name: "Other Card",
      signal_terms: [],
      broad_terms: ["biotech"],
      truncated: false,
    },
  ],
};

const NOMATCH_EVENT = {
  ...EVENT,
  cik: "0000001111",
  ticker: "DEAD",
  company_name: "Dead Shell Corp",
  security_id: "sid-1",
  form: "8-K",
  items: ["1.02"],
  accession: "acc-1102",
  deal_state: "terminated",
  matches: [],
};

const IPO_EVENT = {
  security_id: "sid-ipo-1",
  cik: "0000100001",
  ticker: "LUMNX",
  company_name: "Lumen Photonics Inc",
  sector: "Semiconductors",
  form: "S-1",
  filed: "2026-08-03",
  accession: "acc-ipo-1",
  url: "https://www.sec.gov/ipo-1",
  snippet: "We build silicon photonics interconnects for AI clusters.",
  in_basket_of: [],
  in_inbox_of: [],
  matches: [
    {
      thesis_id: "t-1",
      thesis_name: "Rainbow Rush",
      signal_terms: ["silicon photonics"],
      broad_terms: ["optical"],
    },
  ],
};

const LIFECYCLE_ALERT = {
  thesis_id: "t-1",
  thesis_name: "Rainbow Rush",
  security_id: "sid-lc-1",
  ticker: "DLST",
  company_name: "Delisted Corp",
  segment: "Core",
  event_kind: "delisting_form25",
  severity: "high",
  form: "25-NSE",
  accession: "acc-f25-1",
  detected_date: "2026-08-02",
  summary: "Form 25-NSE filed: Removal from Listing",
  url: "https://www.sec.gov/f25-1",
  build_path: "/thesis/t-1?tab=build",
};

const renderPage = (url = "/radar") =>
  render(
    <MemoryRouter initialEntries={[url]}>
      <Radar />
      <LocationProbe />
    </MemoryRouter>,
  );

// shows the router's current search string, so the tab & playbook tests can assert the URL param
function LocationProbe() {
  return <div data-testid="search">{useLocation().search}</div>;
}

beforeEach(() => {
  h.q = {
    isLoading: false,
    error: null,
    data: { events: [EVENT, NOMATCH_EVENT], window_days: 90, shells_known: 12 },
  };
  h.ipos = {
    isLoading: false,
    error: null,
    data: {
      events: [IPO_EVENT],
      counts: { total: 3, matched: 1, signal_matched: 1, unmatched: 2 },
      window_days: 90,
      matched_only: true,
    },
  };
  h.iposCalls = [];
  h.lifecycle = {
    isLoading: false,
    error: null,
    data: {
      alerts: [LIFECYCLE_ALERT],
      counts_by_kind: { delisting_form25: 1 },
      total: 1,
      window_days: 90,
    },
  };
  h.playbooks = { isLoading: false, error: null, data: [] };
  h.attach.mutate.mockClear();
  h.sendInbox.mutate.mockClear();
  h.catalyst.mutate.mockClear();
  h.fundAttach.mutate.mockClear();
});

describe("Radar — the SPAC tape", () => {
  it("renders rows with state chips, form+items, separated Signal/Broad terms, and the filing link", () => {
    renderPage();
    expect(screen.getByText("LIVE")).toBeInTheDocument();
    expect(screen.getByText("deal announced")).toBeInTheDocument();
    expect(screen.getByText("deal terminated")).toBeInTheDocument();
    expect(screen.getByText("8-K · 1.02")).toBeInTheDocument();
    expect(screen.getByText("signal")).toBeInTheDocument();
    expect(screen.getByText("psilocybin")).toBeInTheDocument();
    expect(screen.getByText("broad")).toBeInTheDocument();
    expect(screen.getByText("real-world assets")).toBeInTheDocument();
    const links = screen.getAllByText("filing ↗");
    expect(links[0]).toHaveAttribute("href", "https://www.sec.gov/x-index.htm");
    expect(screen.getByText(/12 shells known/)).toBeInTheDocument();
  });

  it("Signal matches only toggle filters out broad-only SPAC rows with quiet counts", async () => {
    const user = userEvent.setup();
    h.q.data = {
      events: [EVENT, BROAD_ONLY_EVENT, NOMATCH_EVENT],
      window_days: 90,
      shells_known: 12,
    };
    renderPage();
    expect(screen.getByText("LIVE")).toBeInTheDocument();
    expect(screen.getByText("BRDO")).toBeInTheDocument();
    const toggle = screen.getByLabelText(/Signal matches only \(2 matched · 1 signal · 1 broad-only\)/);
    await user.click(toggle);
    expect(screen.getByText("LIVE")).toBeInTheDocument();
    expect(screen.queryByText("BRDO")).not.toBeInTheDocument();
    expect(screen.queryByText("DEAD")).not.toBeInTheDocument();
  });

  it("a stored link that fails the URL rule is plain text, never an anchor (security PR 4a)", () => {
    h.q = {
      isLoading: false,
      error: null,
      data: { events: [{ ...EVENT, url: "javascript:alert(1)" }], window_days: 90, shells_known: 12 },
    };
    renderPage();
    expect(screen.getByText("filing ↗").closest("a")).toBeNull();
    expect(screen.queryByRole("link", { name: /filing/ })).toBeNull();
  });

  it("controls render ONLY on matched rows and wire attach, reversible Send to Build Studio, and catalyst", async () => {
    const user = userEvent.setup();
    renderPage();
    expect(screen.getAllByRole("button", { name: /add to/ })).toHaveLength(1);
    await user.click(screen.getByRole("button", { name: "Send to Build Studio (Tier 2A · SPAC DA)" }));
    expect(h.sendInbox.mutate).toHaveBeenCalledWith(
      expect.objectContaining({
        thesis_id: "t-1",
        source: "spac",
        cik: "0000002222",
        remove: false,
      }),
    );
    await user.click(screen.getByRole("button", { name: "+ add to Rainbow Rush" }));
    expect(h.attach.mutate).toHaveBeenCalledWith({
      thesis_id: "t-1",
      cik: "0000002222",
      detach: false,
    });
    await user.click(screen.getByRole("button", { name: "+ vote catalyst" }));
    expect(h.catalyst.mutate).toHaveBeenCalledWith({
      thesisId: "t-1",
      label: "LIVE combination vote",
    });
  });

  it("an in-inbox SPAC row shows reversible undo button", async () => {
    const user = userEvent.setup();
    h.q.data = {
      events: [{ ...EVENT, in_inbox_of: ["t-1"] }],
      window_days: 90,
      shells_known: 1,
    };
    renderPage();
    await user.click(screen.getByRole("button", { name: "✓ in Build Studio — undo" }));
    expect(h.sendInbox.mutate).toHaveBeenCalledWith(
      expect.objectContaining({
        thesis_id: "t-1",
        source: "spac",
        remove: true,
      }),
    );
  });

  it("an in-basket match shows the reversible remove (detach) instead of add", async () => {
    const user = userEvent.setup();
    h.q.data = {
      events: [{ ...EVENT, in_basket_of: ["t-1"] }],
      window_days: 90,
      shells_known: 1,
    };
    renderPage();
    await user.click(screen.getByRole("button", { name: "✓ in basket — remove" }));
    expect(h.attach.mutate).toHaveBeenCalledWith({
      thesis_id: "t-1",
      cik: "0000002222",
      detach: true,
    });
  });

  it("renders the honest empty state", () => {
    h.q.data = { events: [], window_days: 90, shells_known: 0 };
    renderPage();
    expect(screen.getByText(/No transition filings in the window/)).toBeInTheDocument();
  });
});

describe("Radar — all 4 tabs and Playbook filter", () => {
  it("switches across SPAC, Fund launches, New IPOs, and Lifecycle alerts via ?tab=", async () => {
    const user = userEvent.setup();
    renderPage();
    expect(screen.getByText("LIVE")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "SPAC" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByTestId("search")).toHaveTextContent("");
    // Lifecycle alerts tab shows quiet count pill when > 0
    expect(screen.getByRole("tab", { name: /Lifecycle alerts/ })).toHaveTextContent("1");

    await user.click(screen.getByRole("tab", { name: "Fund launches" }));
    expect(screen.getByTestId("search")).toHaveTextContent("?tab=funds");
    expect(screen.getByText(/No filing in the window has a fund that fits/)).toBeInTheDocument();

    await user.click(screen.getByRole("tab", { name: "New IPOs" }));
    expect(screen.getByTestId("search")).toHaveTextContent("?tab=ipos");
    expect(screen.getByText("LUMNX")).toBeInTheDocument();
    expect(screen.getByText("silicon photonics")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Send to Build Studio (Tier 2B · New IPO)" }));
    expect(h.sendInbox.mutate).toHaveBeenCalledWith(
      expect.objectContaining({
        thesis_id: "t-1",
        source: "ipo",
        security_id: "sid-ipo-1",
        remove: false,
      }),
    );

    await user.click(screen.getByRole("tab", { name: /Lifecycle alerts/ }));
    expect(screen.getByTestId("search")).toHaveTextContent("?tab=lifecycle");
    expect(screen.getByText("DLST")).toBeInTheDocument();
    const buildLink = screen.getByRole("link", { name: "Open Build Studio →" });
    expect(buildLink).toHaveAttribute("href", "/thesis/t-1?tab=build");

    await user.click(screen.getByRole("tab", { name: "SPAC" }));
    expect(screen.getByTestId("search")).toHaveTextContent("");
    expect(screen.getByText("LIVE")).toBeInTheDocument();
  });

  it("Playbook filter persists in ?playbook= and filters across tabs with a 1-click Clear", async () => {
    const user = userEvent.setup();
    h.playbooks = {
      isLoading: false,
      error: null,
      data: [
        {
          id: "pb-1",
          name: "AI Infra",
          cards: [{ thesis_id: "t-1", thesis_name: "Rainbow Rush" }],
        },
      ],
    };
    h.q.data = {
      events: [EVENT, BROAD_ONLY_EVENT],
      window_days: 90,
      shells_known: 2,
    };
    renderPage();
    expect(screen.getByText("LIVE")).toBeInTheDocument();
    expect(screen.getByText("BRDO")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "AI Infra" }));
    expect(screen.getByTestId("search")).toHaveTextContent("?playbook=pb-1");
    expect(screen.getByText(/Filtered to Playbook/)).toBeInTheDocument();
    expect(screen.getByText("LIVE")).toBeInTheDocument();
    expect(screen.queryByText("BRDO")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Clear" }));
    expect(screen.getByTestId("search")).toHaveTextContent("");
    expect(screen.getByText("BRDO")).toBeInTheDocument();
  });

  it("a reload on ?tab=funds lands on the fund tape", () => {
    renderPage("/radar?tab=funds");
    expect(screen.getByRole("tab", { name: "Fund launches" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(screen.queryByText("LIVE")).not.toBeInTheDocument();
  });

  it("New IPOs renders a quiet in-basket badge instead of Send to Build Studio when already in basket", () => {
    h.ipos.data = {
      events: [{ ...IPO_EVENT, in_basket_of: ["t-1"] }],
      counts: { total: 1, matched: 1, signal_matched: 1, unmatched: 0 },
      window_days: 90,
      matched_only: true,
    };
    renderPage("/radar?tab=ipos");
    expect(screen.getByText("✓ in basket")).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /Send to Build Studio/ }),
    ).not.toBeInTheDocument();
  });

  it("New IPOs scopes Signal matches only toggle counts to the active Playbook", async () => {
    const user = userEvent.setup();
    const broadIpo = {
      ...IPO_EVENT,
      security_id: "sid-ipo-2",
      ticker: "BRDI",
      company_name: "Broad Optics Inc",
      accession: "acc-ipo-2",
      matches: [
        {
          thesis_id: "t-2",
          thesis_name: "Test Card B",
          signal_terms: [],
          broad_terms: ["optical"],
        },
      ],
    };
    h.playbooks = {
      isLoading: false,
      error: null,
      data: [
        {
          id: "pb-1",
          name: "Test Playbook A",
          cards: [{ thesis_id: "t-1", thesis_name: "Rainbow Rush" }],
        },
        {
          id: "pb-2",
          name: "Test Playbook B",
          cards: [{ thesis_id: "t-2", thesis_name: "Test Card B" }],
        },
      ],
    };
    h.ipos.data = {
      events: [IPO_EVENT, broadIpo],
      counts: { total: 4, matched: 2, signal_matched: 1, unmatched: 2 },
      window_days: 90,
      matched_only: true,
    };
    renderPage("/radar?tab=ipos");
    expect(screen.getByLabelText(/Signal matches only \(1 signal · 1 broad-only\)/)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Test Playbook B" }));
    expect(screen.getByLabelText(/Signal matches only \(0 signal · 1 broad-only\)/)).toBeInTheDocument();
  });

  it("Lifecycle alerts resets an empty kind filter to All when switching Playbooks", async () => {
    const user = userEvent.setup();
    const dropAlert = {
      ...LIFECYCLE_ALERT,
      thesis_id: "t-2",
      thesis_name: "Test Card B",
      security_id: "sid-lc-2",
      ticker: "DRP1",
      company_name: "Drop Corp",
      event_kind: "mention_drop",
      severity: "low",
      form: "10-K",
      accession: null,
      summary: "10-K mention drop — dropped prior SIGNAL terms: uranium",
      url: null,
      build_path: "/thesis/t-2?tab=build",
    };
    h.playbooks = {
      isLoading: false,
      error: null,
      data: [
        {
          id: "pb-1",
          name: "Test Playbook A",
          cards: [{ thesis_id: "t-1", thesis_name: "Rainbow Rush" }],
        },
        {
          id: "pb-2",
          name: "Test Playbook B",
          cards: [{ thesis_id: "t-2", thesis_name: "Test Card B" }],
        },
      ],
    };
    h.lifecycle.data = {
      alerts: [LIFECYCLE_ALERT, dropAlert],
      counts_by_kind: { delisting_form25: 1, mention_drop: 1 },
      total: 2,
      window_days: 90,
    };
    renderPage("/radar?tab=lifecycle");

    // Select Form 25 delisting filter while on All cards.
    await user.click(screen.getByRole("button", { name: "Form 25 delisting (1)" }));
    expect(screen.getByText("DLST")).toBeInTheDocument();
    expect(screen.queryByText("DRP1")).not.toBeInTheDocument();

    // Switch to Test Playbook B (which only has the mention_drop alert) — must fall back to All.
    await user.click(screen.getByRole("button", { name: "Test Playbook B" }));
    expect(screen.getByText("DRP1")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "All (1)" })).toHaveAttribute("aria-pressed", "true");
  });
});
