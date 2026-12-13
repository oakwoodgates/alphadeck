import { useState } from "react";

import type { LlmCheckOut, LlmRouteRowOut, LlmSeamOut } from "../api/hooks";
import { useCheckLlmRoute, useClearLlmRoute, useLlmRoutes, useSetLlmRoute } from "../api/hooks";
import { errText } from "../workbench/format";

// The Model routing tab (docs/DATA_FLOW.md, "Switching a seam's provider or model"; docs/ADMIN.md): which provider and
// model each LLM seam runs on. A switch appends a row and applies to the next client the seam builds; Use default
// appends a clear (WB#1: every switch has its visible inverse). Only an overridden row is marked (WB#3). Nothing here
// calls a model, and nothing switches by itself. Check asks the provider whether it has a model id (one GET of its
// models listing, never a model call); a save runs the same check on the server, which refuses a model id the
// provider answered it does not have and stores any other outcome on the row.

export const RECALL_WARNING = "Changing this seam changes discovery recall.";

interface Draft {
  provider: string;
  model: string;
  maxTokens: string;
  note: string;
}

type CheckHook = ReturnType<typeof useCheckLlmRoute>;

function setterWords(r: LlmRouteRowOut): string {
  return r.set_by_email ?? `user ${r.set_by.slice(0, 8)}`;
}

function when(iso: string): string {
  return iso.slice(0, 16).replace("T", " ");
}

/** A check's answer in one line. The mark is a character with an accessible label, never color alone. */
export function checkWords(c: LlmCheckOut): { mark: string; label: string; text: string; cls: string } {
  if (c.status === "found") return { mark: "✓", label: "found", text: `${c.provider} has ${c.model}`, cls: "c-found" };
  if (c.status === "not_found") return { mark: "✗", label: "not found", text: c.detail, cls: "c-missing" };
  return { mark: "!", label: "not verified", text: `could not verify: ${c.detail}`, cls: "c-unverified" };
}

function Mark({ mark, label }: { mark: string; label: string }) {
  return (
    <span role="img" aria-label={label}>
      {mark}
    </span>
  );
}

/** The inline answer of a Check click: pending, the provider's answer, or the request's own refusal. It wraps inside
 *  its cell, so it adds height and never width. */
function CheckLine({ check, testid }: { check: CheckHook; testid: string }) {
  if (check.isPending) {
    return (
      <div className="adm-sub adm-llm-checkline" data-testid={testid}>
        Checking…
      </div>
    );
  }
  if (check.isError) {
    return (
      <div className="adm-err adm-llm-checkline" data-testid={testid}>
        <Mark mark="✗" label="refused" /> {errText(check.error)}
      </div>
    );
  }
  if (!check.data) return null;
  const w = checkWords(check.data);
  return (
    <div className={`adm-sub adm-llm-checkline adm-llm-check ${w.cls}`} data-testid={testid}>
      <Mark mark={w.mark} label={w.label} /> {w.text}
    </div>
  );
}

/** The check stored on an overridden row when it was saved. Nothing when it was saved before checks existed. */
function StoredCheck({ o }: { o: LlmRouteRowOut }) {
  if (o.model_check === "found") {
    return (
      <span className="adm-llm-check c-found" data-testid="adm-llm-stored-check">
        <Mark mark="✓" label="found" /> model found
      </span>
    );
  }
  if (o.model_check === "unverified") {
    return (
      <span className="adm-llm-check c-unverified" data-testid="adm-llm-stored-check">
        <Mark mark="!" label="not verified" /> not verified
      </span>
    );
  }
  return null;
}

/** One history line: what a row did, who and when, and why. */
export function routeRowWords(r: LlmRouteRowOut): string {
  const what =
    r.model_setting == null
      ? `${r.seam}: back to the default`
      : `${r.seam}: ${r.model_setting}${r.max_tokens != null ? `, max tokens ${r.max_tokens}` : ""}`;
  return `${what} · ${setterWords(r)} · ${when(r.recorded_at)}${r.note ? ` · ${r.note}` : ""}`;
}

function EditForm({
  s,
  providers,
  min,
  max,
  onDone,
}: {
  s: LlmSeamOut;
  providers: { name: string; supports_research: boolean }[];
  min: number;
  max: number;
  onDone: () => void;
}) {
  const put = useSetLlmRoute();
  const check = useCheckLlmRoute();
  const [draft, setDraft] = useState<Draft>({
    provider: s.provider,
    model: s.model,
    maxTokens: s.override?.max_tokens != null ? String(s.override.max_tokens) : "",
    note: "",
  });
  const busy = put.isPending;
  const setting = `${draft.provider}:${draft.model.trim()}`;
  const tokens = draft.maxTokens.trim() === "" ? null : Number(draft.maxTokens);
  const tokensOk = tokens === null || (Number.isInteger(tokens) && tokens >= min && tokens <= max);
  const named = draft.provider !== "" && draft.model.trim() !== "";
  const ready = named && tokensOk;
  const set = (k: keyof Draft) => (e: { target: { value: string } }) => {
    // a shown answer belongs to the provider and model it checked: changing either clears it (never the text)
    if (k === "provider" || k === "model") check.reset();
    setDraft({ ...draft, [k]: e.target.value });
  };
  return (
    <form
      className="adm-repair-act"
      data-testid="adm-llm-edit"
      onSubmit={(e) => {
        e.preventDefault();
        if (!ready) return;
        put.mutate(
          {
            seam: s.seam,
            body: {
              model_setting: setting,
              max_tokens: tokens,
              note: draft.note.trim() || null,
            },
          },
          { onSuccess: onDone },
        );
      }}
    >
      <select
        className="adm-input adm-input-sm"
        aria-label="provider"
        value={draft.provider}
        onChange={set("provider")}
        disabled={busy}
      >
        {providers.map((p) => (
          <option key={p.name} value={p.name} disabled={s.seam === "research" && !p.supports_research}>
            {p.name}
            {s.seam === "research" && !p.supports_research ? " (no web search)" : ""}
          </option>
        ))}
      </select>
      <input
        className="adm-input"
        type="text"
        aria-label="model id"
        placeholder="Model id"
        value={draft.model}
        onChange={set("model")}
        disabled={busy}
      />
      <input
        className="adm-input adm-input-sm"
        type="number"
        aria-label="max tokens"
        placeholder={`Max tokens (default ${s.env_max_tokens})`}
        min={min}
        max={max}
        value={draft.maxTokens}
        onChange={set("maxTokens")}
        disabled={busy}
      />
      <input
        className="adm-input"
        type="text"
        aria-label="note"
        placeholder="Note (optional)"
        maxLength={200}
        value={draft.note}
        onChange={set("note")}
        disabled={busy}
      />
      <button
        type="button"
        className="adm-minibtn"
        disabled={busy || check.isPending || !named}
        onClick={() => check.mutate({ seam: s.seam, modelSetting: setting })}
      >
        Check
      </button>
      <button type="submit" className="adm-minibtn" disabled={busy || !ready}>
        Save route
      </button>
      <button type="button" className="adm-minibtn" disabled={busy} onClick={onDone}>
        Cancel
      </button>
      <CheckLine check={check} testid="adm-llm-form-check" />
      {put.isError && (
        <div className="adm-err adm-llm-checkline" data-testid="adm-llm-save-err">
          {errText(put.error)}
        </div>
      )}
    </form>
  );
}

function SeamRow({
  s,
  providers,
  min,
  max,
}: {
  s: LlmSeamOut;
  providers: { name: string; supports_research: boolean }[];
  min: number;
  max: number;
}) {
  const [editing, setEditing] = useState(false);
  const clear = useClearLlmRoute();
  const check = useCheckLlmRoute();
  const o = s.override;
  const row = (
    <tr data-testid={`adm-llm-row-${s.seam}`}>
      <td>
        <span className="adm-mono">{s.seam}</span>
        <div className="adm-sub">{s.uses}</div>
      </td>
      <td>
        <span className="adm-mono">
          {s.provider}:{s.model}
        </span>
        <span className="adm-sub"> · max tokens {s.max_tokens}</span>
        {o && (
          <>
            {" "}
            <span className="adm-badge b-labeled" data-testid="adm-llm-override">
              override
            </span>{" "}
            <StoredCheck o={o} />
            <div className="adm-sub">
              {o.model_setting}
              {o.max_tokens != null ? `, max tokens ${o.max_tokens}` : ""} · set by {setterWords(o)} ·{" "}
              {when(o.recorded_at)}
              {o.note ? ` · ${o.note}` : ""}
              {o.model_check == null ? " · not checked" : ""}
              {o.model_check === "unverified" && o.model_check_detail ? ` · ${o.model_check_detail}` : ""}
            </div>
            <div className="adm-sub">
              default: {s.env_provider}:{s.env_model} · max tokens {s.env_max_tokens}
            </div>
          </>
        )}
        {o && !s.override_valid && (
          <div className="adm-err" data-testid="adm-llm-invalid">
            This route names a provider that is not registered, so the default runs.
          </div>
        )}
        {!s.key_present && (
          <div className="adm-sub" data-testid="adm-llm-nokey">
            No key set for this provider.
          </div>
        )}
        {!s.supports_seam && (
          <div className="adm-err" data-testid="adm-llm-unsupported">
            This provider cannot run this seam.
          </div>
        )}
        {s.changes_recall && (
          <div className="adm-sub" data-testid="adm-llm-recall">
            {RECALL_WARNING}
          </div>
        )}
        <CheckLine check={check} testid={`adm-llm-check-${s.seam}`} />
      </td>
      <td>
        <div className="adm-repair-act">
          <button type="button" className="adm-minibtn" disabled={editing} onClick={() => setEditing(true)}>
            Change…
          </button>
          <button
            type="button"
            className="adm-minibtn"
            disabled={check.isPending}
            onClick={() => check.mutate({ seam: s.seam })}
          >
            Check
          </button>
          {o && (
            <button
              type="button"
              className="adm-minibtn"
              disabled={editing || clear.isPending}
              onClick={() => clear.mutate({ seam: s.seam })}
            >
              Use default
            </button>
          )}
        </div>
        {clear.isError && <div className="adm-err">{errText(clear.error)}</div>}
      </td>
    </tr>
  );
  // The form opens in a row of its own across the table, so the columns above never change width.
  return (
    <>
      {row}
      {editing && (
        <tr data-testid={`adm-llm-editrow-${s.seam}`}>
          <td colSpan={3}>
            <EditForm s={s} providers={providers} min={min} max={max} onDone={() => setEditing(false)} />
          </td>
        </tr>
      )}
    </>
  );
}

export function ModelRouting() {
  const q = useLlmRoutes();
  const seams = q.data?.seams ?? [];
  const providers = q.data?.providers ?? [];
  const history = q.data?.history ?? [];
  const min = q.data?.max_tokens_min ?? 1;
  const max = q.data?.max_tokens_max ?? 64000;
  return (
    <section className="adm-card" data-testid="adm-llm-routing">
      <div className="adm-h">Model routing</div>
      <div className="adm-sub">
        Which provider and model each model seam runs on. A change applies to the next draft; a draft already running
        keeps its model. Use default goes back to the .env setting. Nothing switches by itself. Check asks the provider
        whether it has the model id; it is not a model call and says nothing about quality.
      </div>
      {q.isError && <div className="adm-err">{errText(q.error)}</div>}
      {q.isLoading && <div className="adm-sub">Reading the routes…</div>}
      {seams.length > 0 && (
        <div className="adm-tblscroll">
          <table className="sf-table adm-llm-table" data-testid="adm-llm-table">
            <colgroup>
              <col className="adm-llm-c-seam" />
              <col />
              <col className="adm-llm-c-act" />
            </colgroup>
            <thead>
              <tr>
                <th>Seam</th>
                <th>Runs on</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {seams.map((s) => (
                <SeamRow key={s.seam} s={s} providers={providers} min={min} max={max} />
              ))}
            </tbody>
          </table>
        </div>
      )}
      {history.length > 0 && (
        <details className="adm-quietlist" data-testid="adm-llm-history">
          <summary className="adm-line adm-quiet">History ({history.length})</summary>
          <ul className="adm-problems adm-quietrows">
            {history.map((r) => (
              <li key={r.id} className="adm-sub">
                {routeRowWords(r)}
              </li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}
