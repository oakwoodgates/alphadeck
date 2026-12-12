import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { LlmRoutesOut, LlmSeamOut } from "../../api/hooks";
import { ModelRouting, RECALL_WARNING, routeRowWords } from "../ModelRouting";

// The Admin "Model routing" tab over mocked hooks, typed against the generated wire shape (LlmRoutesOut, the object
// GET /admin/llm/routes returns in backend/tests/app/test_admin_llm_api.py). Only an overridden row is marked
// (WB#3); an override has its visible inverse, Use default (WB#1); the recall warning sits on keyword, decompose
// and research only; nothing is written on mount.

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

const h = vi.hoisted(() => ({
  q: {} as Record<string, unknown>,
  put: {} as Record<string, unknown>,
  clear: {} as Record<string, unknown>,
}));

vi.mock("../../api/hooks", () => ({
  useLlmRoutes: () => h.q,
  useSetLlmRoute: () => h.put,
  useClearLlmRoute: () => h.clear,
}));

const fn = (m: Record<string, unknown>) => m.mutate as ReturnType<typeof vi.fn>;

describe("ModelRouting", () => {
  beforeEach(() => {
    h.q = { data: readout(), isLoading: false, isError: false, error: null };
    h.put = { mutate: vi.fn(), isPending: false, isError: false, error: null };
    h.clear = { mutate: vi.fn(), isPending: false, isError: false, error: null };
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
});
