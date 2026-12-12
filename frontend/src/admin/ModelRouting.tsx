import { useState } from "react";

import type { LlmRouteRowOut, LlmSeamOut } from "../api/hooks";
import { useClearLlmRoute, useLlmRoutes, useSetLlmRoute } from "../api/hooks";
import { errText } from "../workbench/format";

// The Model routing tab (docs/DATA_FLOW.md, "Switching a seam's provider or model"; docs/ADMIN.md): which provider and
// model each LLM seam runs on. A switch appends a row and applies to the next client the seam builds; Use default
// appends a clear (WB#1: every switch has its visible inverse). Only an overridden row is marked (WB#3). Nothing here
// calls a model, and nothing switches by itself.

export const RECALL_WARNING = "Changing this seam changes discovery recall.";

interface Draft {
  provider: string;
  model: string;
  maxTokens: string;
  note: string;
}

function setterWords(r: LlmRouteRowOut): string {
  return r.set_by_email ?? `user ${r.set_by.slice(0, 8)}`;
}

function when(iso: string): string {
  return iso.slice(0, 16).replace("T", " ");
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
  const [draft, setDraft] = useState<Draft>({
    provider: s.provider,
    model: s.model,
    maxTokens: s.override?.max_tokens != null ? String(s.override.max_tokens) : "",
    note: "",
  });
  const busy = put.isPending;
  const tokens = draft.maxTokens.trim() === "" ? null : Number(draft.maxTokens);
  const tokensOk = tokens === null || (Number.isInteger(tokens) && tokens >= min && tokens <= max);
  const ready = draft.provider !== "" && draft.model.trim() !== "" && tokensOk;
  const set = (k: keyof Draft) => (e: { target: { value: string } }) => setDraft({ ...draft, [k]: e.target.value });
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
              model_setting: `${draft.provider}:${draft.model.trim()}`,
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
      <button type="submit" className="adm-minibtn" disabled={busy || !ready}>
        Save route
      </button>
      <button type="button" className="adm-minibtn" disabled={busy} onClick={onDone}>
        Cancel
      </button>
      {put.isError && <div className="adm-err">{errText(put.error)}</div>}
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
            </span>
            <div className="adm-sub">
              {o.model_setting}
              {o.max_tokens != null ? `, max tokens ${o.max_tokens}` : ""} · set by {setterWords(o)} ·{" "}
              {when(o.recorded_at)}
              {o.note ? ` · ${o.note}` : ""}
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
      </td>
      <td>
        <div className="adm-repair-act">
          <button type="button" className="adm-minibtn" disabled={editing} onClick={() => setEditing(true)}>
            Change…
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
        keeps its model. Use default goes back to the .env setting. Nothing switches by itself.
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
