import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { LlmCheckOut, LlmRoutesOut, LlmSeamOut } from "../../api/hooks";
import { ModelRouting, RECALL_WARNING, routeRowWords } from "../ModelRouting";

// The Admin "Model routing" tab over mocked hooks, typed against the generated wire shape (LlmRoutesOut, the object
// GET /admin/llm/routes returns in backend/tests/app/test_admin_llm_api.py). Only an overridden row is marked
// (WB#3); an override has its visible inverse, Use default (WB#1); the recall warning sits on keyword, decompose
// and research only; nothing is written or checked on mount. The model check (POST .../check, the LlmCheckOut shape
// in backend/tests/app/test_admin_llm_api.py) is a per-caller mutation here too: each row and the form keep their own
// answer, so the mock keeps React state per hook call.

const STEWARD = "00000000-0000-0000-0000-00000000a001";

const seam = (over: Partial<LlmSeamOut>): LlmSeamOut => ({
  seam: "flag",
  uses: "flag explanation",
  env_provider: "anthropic",
  env_model: "claude-haiku",
  env_max_tokens: 256,
  override: null,
  override_valid: true,
  provider: "anthropic",
  model: "claude-haiku",
  max_tokens: 256,
  key_present: true,
  supports_seam: true,
  changes_recall: false,
  ...over,
});

const ROUTED = {
  id: "00000000-0000-0000-0000-0000000000r1",
  seam: "keyword",
  model_setting: "openai:gpt-routed",
  max_tokens: 900,
  set_by: STEWARD,
  set_by_email: "s@example.test",
  note: "Anthropic is down",
  recorded_at: "2026-12-11T15:04:00Z",
};

const readout = (): LlmRoutesOut => ({
  seams: [
    seam({}),
    seam({ seam: "decompose", changes_recall: true }),
    seam({ seam: "research", changes_recall: true }),
    seam({
      seam: "keyword",
      changes_recall: true,
      override: ROUTED,
      provider: "openai",
      model: "gpt-routed",
      max_tokens: 900,
      key_present: false,
    }),
    seam({ seam: "tier_rec" }),
    seam({ seam: "purity" }),
  ],
  providers: [
    { name: "anthropic", supports_research: true },
    { name: "openai", supports_research: false },
  ],
  history: [ROUTED, { ...ROUTED, id: "00000000-0000-0000-0000-0000000000r0", model_setting: null, max_tokens: null, note: null }],
  max_tokens_min: 1,
  max_tokens_max: 64000,
});

type CheckVars = { seam: string; modelSetting?: string | null };

const h = vi.hoisted(() => ({
  q: {} as Record<string, unknown>,
  put: {} as Record<string, unknown>,
  clear: {} as Record<string, unknown>,
  // what a check answers: an LlmCheckOut, an error object (a refused request), or "pending" (never answers)
  answer: (() => null) as (v: { seam: string; modelSetting?: string | null }) => unknown,
  checks: [] as { seam: string; modelSetting?: string | null }[],
}));

vi.mock("../../api/hooks", async () => {
  const React = await import("react");
  const idle = { data: undefined, isPending: false, isError: false, error: null };
  return {
    useLlmRoutes: () => h.q,
    useSetLlmRoute: () => h.put,
    useClearLlmRoute: () => h.clear,
    useCheckLlmRoute: () => {
      const [st, setSt] = React.useState<Record<string, unknown>>(idle);
      return {
        ...st,
        mutate: (v: CheckVars) => {
          h.checks.push(v);
          const a = h.answer(v);
          if (a === "pending") setSt({ ...idle, isPending: true });
          else if (a && typeof a === "object" && "status" in a) setSt({ ...idle, data: a });
          else setSt({ ...idle, isError: true, error: a });
        },
        reset: () => setSt(idle),
      };
    },
  };
});

const answered = (over: Partial<LlmCheckOut>): LlmCheckOut => ({
  provider: "anthropic",
  model: "claude-haiku",
  status: "found",
  detail: "anthropic has claude-haiku.",
  ...over,
});

const cellCount = (testid: string) => screen.getByTestId(testid).querySelectorAll(":scope > td").length;

const fn = (m: Record<string, unknown>) => m.mutate as ReturnType<typeof vi.fn>;

describe("ModelRouting", () => {
  beforeEach(() => {
    h.q = { data: readout(), isLoading: false, isError: false, error: null };
    h.put = { mutate: vi.fn(), isPending: false, isError: false, error: null };
    h.clear = { mutate: vi.fn(), isPending: false, isError: false, error: null };
    h.answer = () => answered({});
    h.checks = [];
  });

  it("shows every seam's effective model and marks only the overridden row", () => {
    render(<ModelRouting />);
    expect(screen.getAllByTestId(/^adm-llm-row-/)).toHaveLength(6);
    expect(screen.getAllByTestId("adm-llm-override")).toHaveLength(1);
    const kw = screen.getByTestId("adm-llm-row-keyword");
    expect(kw).toHaveTextContent("openai:gpt-routed");
    expect(kw).toHaveTextContent("set by s@example.test");
    expect(kw).toHaveTextContent("Anthropic is down");
    expect(kw).toHaveTextContent("default: anthropic:claude-haiku");
    expect(within(kw).getByTestId("adm-llm-nokey")).toHaveTextContent("No key set for this provider.");
    expect(screen.getAllByTestId("adm-llm-nokey")).toHaveLength(1);
    expect(fn(h.put)).not.toHaveBeenCalled();
    expect(fn(h.clear)).not.toHaveBeenCalled();
    expect(h.checks).toEqual([]);
  });

  it("warns about recall on keyword, decompose and research only", () => {
    render(<ModelRouting />);
    for (const s of ["keyword", "decompose", "research"]) {
      expect(within(screen.getByTestId(`adm-llm-row-${s}`)).getByTestId("adm-llm-recall")).toHaveTextContent(
        RECALL_WARNING,
      );
    }
    for (const s of ["flag", "tier_rec", "purity"]) {
      expect(within(screen.getByTestId(`adm-llm-row-${s}`)).queryByTestId("adm-llm-recall")).toBeNull();
    }
  });

  it("offers Use default only where an override is in force, and it clears that seam", async () => {
    const user = userEvent.setup();
    render(<ModelRouting />);
    expect(within(screen.getByTestId("adm-llm-row-flag")).queryByRole("button", { name: "Use default" })).toBeNull();
    await user.click(within(screen.getByTestId("adm-llm-row-keyword")).getByRole("button", { name: "Use default" }));
    expect(fn(h.clear)).toHaveBeenCalledWith({ seam: "keyword" });
  });

  it("saves a route as provider:model with an optional ceiling and note", async () => {
    const user = userEvent.setup();
    render(<ModelRouting />);
    const row = screen.getByTestId("adm-llm-row-purity");
    expect(screen.queryByTestId("adm-llm-editrow-purity")).toBeNull();
    await user.click(within(row).getByRole("button", { name: "Change…" }));
    // the form opens in a row of its own; the seam row keeps its button (disabled), so no column changes width
    expect(within(row).getByRole("button", { name: "Change…" })).toBeDisabled();
    expect(within(row).queryByTestId("adm-llm-edit")).toBeNull();
    const form = screen.getByTestId("adm-llm-editrow-purity");
    await user.selectOptions(within(form).getByLabelText("provider"), "openai");
    const model = within(form).getByLabelText("model id");
    await user.clear(model);
    await user.type(model, "gpt-x");
    await user.type(within(form).getByLabelText("max tokens"), "1200");
    await user.type(within(form).getByLabelText("note"), "trial");
    await user.click(within(form).getByRole("button", { name: "Save route" }));
    expect(fn(h.put)).toHaveBeenCalledWith(
      { seam: "purity", body: { model_setting: "openai:gpt-x", max_tokens: 1200, note: "trial" } },
      expect.anything(),
    );
  });

  it("does not offer a provider without web search for the research seam", async () => {
    const user = userEvent.setup();
    render(<ModelRouting />);
    const row = screen.getByTestId("adm-llm-row-research");
    await user.click(within(row).getByRole("button", { name: "Change…" }));
    const form = screen.getByTestId("adm-llm-editrow-research");
    const openai = within(form).getByRole("option", { name: "openai (no web search)" });
    expect(openai).toBeDisabled();
  });

  it("lists the history, newest first, with the clears", () => {
    render(<ModelRouting />);
    const items = within(screen.getByTestId("adm-llm-history")).getAllByRole("listitem");
    expect(items[0]).toHaveTextContent("keyword: openai:gpt-routed, max tokens 900 · s@example.test");
    expect(items[1]).toHaveTextContent("keyword: back to the default");
  });

  it("says when a stored route names a provider that is not registered", () => {
    h.q = {
      data: {
        ...readout(),
        seams: [seam({ override: { ...ROUTED, seam: "flag", model_setting: "gone:m" }, override_valid: false })],
      },
      isLoading: false,
      isError: false,
      error: null,
    };
    render(<ModelRouting />);
    expect(screen.getByTestId("adm-llm-invalid")).toHaveTextContent("not registered");
  });

  it("words a row without an account as its id", () => {
    expect(routeRowWords({ ...ROUTED, set_by_email: null })).toContain("user 00000000");
  });

  it("marks a stored check: found quietly, unverified with its reason, and none as not checked", () => {
    const at = (seamName: string, check: "found" | "unverified" | null, detail: string | null) =>
      seam({
        seam: seamName,
        override: { ...ROUTED, seam: seamName, model_check: check, model_check_detail: detail },
        provider: "openai",
        model: "gpt-routed",
      });
    h.q = {
      data: {
        ...readout(),
        seams: [
          at("flag", "found", "openai has gpt-routed."),
          at("purity", "unverified", "The provider did not answer in 5 s."),
          at("tier_rec", null, null),
        ],
      },
      isLoading: false,
      isError: false,
      error: null,
    };
    render(<ModelRouting />);
    const found = within(screen.getByTestId("adm-llm-row-flag")).getByTestId("adm-llm-stored-check");
    expect(found).toHaveTextContent("✓ model found");
    expect(within(found).getByRole("img", { name: "found" })).toHaveTextContent("✓");
    expect(screen.getByTestId("adm-llm-row-flag")).not.toHaveTextContent("not checked");

    const unv = screen.getByTestId("adm-llm-row-purity");
    expect(within(unv).getByTestId("adm-llm-stored-check")).toHaveTextContent("! not verified");
    expect(within(unv).getByRole("img", { name: "not verified" })).toBeInTheDocument();
    expect(unv).toHaveTextContent("The provider did not answer in 5 s.");

    const old = screen.getByTestId("adm-llm-row-tier_rec");
    expect(within(old).queryByTestId("adm-llm-stored-check")).toBeNull();
    expect(old).toHaveTextContent("not checked");
    expect(h.checks).toEqual([]); // the readout checks nothing
  });

  it.each([
    [answered({}), "found", "✓ anthropic has claude-haiku"],
    [
      answered({ status: "not_found", detail: "anthropic has no model named claude-haiku." }),
      "not found",
      "✗ anthropic has no model named claude-haiku.",
    ],
    [
      answered({ status: "unverified", detail: "The provider answered HTTP 401." }),
      "not verified",
      "! could not verify: The provider answered HTTP 401.",
    ],
  ])("checks what a row runs on now and answers inline in that row (%#)", async (a, label, words) => {
    const user = userEvent.setup();
    h.answer = () => a;
    render(<ModelRouting />);
    const row = screen.getByTestId("adm-llm-row-flag");
    const before = cellCount("adm-llm-row-flag");
    expect(within(row).queryByTestId("adm-llm-check-flag")).toBeNull();
    await user.click(within(row).getByRole("button", { name: "Check" }));
    expect(h.checks).toEqual([{ seam: "flag" }]); // no model named: the server checks what the row runs on
    const line = within(row).getByTestId("adm-llm-check-flag");
    expect(line).toHaveTextContent(words);
    expect(within(line).getByRole("img", { name: label })).toBeInTheDocument();
    // the answer sits in the Runs on cell: the row keeps its three cells, and no other row shows it
    expect(line.closest("td")).toBe(row.querySelectorAll(":scope > td")[1]);
    expect(cellCount("adm-llm-row-flag")).toBe(before);
    expect(screen.getAllByTestId(/^adm-llm-check-/)).toHaveLength(1);
  });

  it("offers Check on a default row too, and shows it pending", async () => {
    const user = userEvent.setup();
    h.answer = () => "pending";
    render(<ModelRouting />);
    const row = screen.getByTestId("adm-llm-row-tier_rec");
    expect(within(row).queryByRole("button", { name: "Use default" })).toBeNull();
    await user.click(within(row).getByRole("button", { name: "Check" }));
    expect(within(row).getByTestId("adm-llm-check-tier_rec")).toHaveTextContent("Checking…");
    expect(within(row).getByRole("button", { name: "Check" })).toBeDisabled();
  });

  it("checks the typed provider and model from the form, and a provider change clears the answer", async () => {
    const user = userEvent.setup();
    h.answer = (v) =>
      answered({ provider: "openai", model: "gpt-x", status: "unverified", detail: `No key set (${v.modelSetting}).` });
    render(<ModelRouting />);
    await user.click(within(screen.getByTestId("adm-llm-row-purity")).getByRole("button", { name: "Change…" }));
    const form = screen.getByTestId("adm-llm-editrow-purity");
    await user.selectOptions(within(form).getByLabelText("provider"), "openai");
    const model = within(form).getByLabelText("model id");
    await user.clear(model);
    await user.type(model, "gpt-x");
    await user.click(within(form).getByRole("button", { name: "Check" }));
    expect(h.checks).toEqual([{ seam: "purity", modelSetting: "openai:gpt-x" }]);
    expect(within(form).getByTestId("adm-llm-form-check")).toHaveTextContent(
      "! could not verify: No key set (openai:gpt-x).",
    );
    expect(fn(h.put)).not.toHaveBeenCalled(); // a check saves nothing
    await user.selectOptions(within(form).getByLabelText("provider"), "anthropic");
    expect(within(form).queryByTestId("adm-llm-form-check")).toBeNull();
    expect(within(form).getByLabelText("model id")).toHaveValue("gpt-x"); // the text stays
  });

  it("keeps the form open with the typed values and the server's sentence when a save is refused", async () => {
    const user = userEvent.setup();
    render(<ModelRouting />);
    await user.click(within(screen.getByTestId("adm-llm-row-keyword")).getByRole("button", { name: "Change…" }));
    const form = screen.getByTestId("adm-llm-editrow-keyword");
    await user.selectOptions(within(form).getByLabelText("provider"), "anthropic");
    const model = within(form).getByLabelText("model id");
    await user.clear(model);
    await user.type(model, "gpt-6.3-astra");
    await user.click(within(form).getByRole("button", { name: "Save route" }));
    expect(fn(h.put)).toHaveBeenCalledWith(
      { seam: "keyword", body: { model_setting: "anthropic:gpt-6.3-astra", max_tokens: 900, note: null } },
      expect.anything(),
    );
    // the server answers 422 with its sentence; onSuccess never runs, so the form stays open
    h.put = { ...h.put, isError: true, error: { detail: "anthropic has no model named gpt-6.3-astra." } };
    await user.type(within(form).getByLabelText("note"), "x"); // any re-render shows the mutation's new state
    const again = screen.getByTestId("adm-llm-editrow-keyword");
    expect(within(again).getByTestId("adm-llm-save-err")).toHaveTextContent(
      "anthropic has no model named gpt-6.3-astra.",
    );
    expect(within(again).getByLabelText("model id")).toHaveValue("gpt-6.3-astra");
    expect(within(again).getByLabelText("provider")).toHaveValue("anthropic");
  });

  it("adds no cell to the seam row when the form opens or a check answers", async () => {
    const user = userEvent.setup();
    render(<ModelRouting />);
    const row = screen.getByTestId("adm-llm-row-keyword");
    expect(cellCount("adm-llm-row-keyword")).toBe(3);
    await user.click(within(row).getByRole("button", { name: "Change…" }));
    await user.click(within(row).getByRole("button", { name: "Check" }));
    await user.click(within(screen.getByTestId("adm-llm-editrow-keyword")).getByRole("button", { name: "Check" }));
    expect(cellCount("adm-llm-row-keyword")).toBe(3);
    expect(cellCount("adm-llm-editrow-keyword")).toBe(1);
    expect(screen.getByTestId("adm-llm-editrow-keyword").querySelector("td")).toHaveAttribute("colspan", "3");
  });
});
