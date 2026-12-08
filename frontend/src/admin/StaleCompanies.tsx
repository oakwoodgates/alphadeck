import { useState } from "react";
import { Link } from "react-router";

import type { StaleCompanyOut } from "../api/hooks";
import { useDecideStaleCompany, useReopenStaleCompany, useStaleCompanies } from "../api/hooks";
import { ExternalLink } from "../components/ExternalLink";
import { companyFactsPath } from "../nav";
import { errText } from "../workbench/format";
import {
  ACTION_HINT,
  ACTION_WORDS,
  NOTE_MAX,
  PERMANENT_REASONS,
  REASON_WORDS,
  TEMPORARY_REASONS,
  cashWords,
  countWords,
  draftReady,
  reasonWords,
  reopenWords,
  rowWords,
  type StaleAction,
  type StaleReason,
} from "./staleWords";

// The Stale companies tab (docs/STALE_COMPANIES.md; docs/ADMIN.md): companies whose share count is
// past the age limit, or that show none, with WHY. The machine proposes a reason from a Form 15 or Form 25 on file
// (evidence linked; it changes nothing until you act, invariant 10). Keep as final, Withhold and Point to successor
// each need a note and confirm in two steps; every decided company stays listed under Decided with Reopen (WB#1,
// WB#2). Quiet: only To decide is open by default (WB#3). No action removes a company or touches any card.

type Decide = ReturnType<typeof useDecideStaleCompany>;
type Reopen = ReturnType<typeof useReopenStaleCompany>;

interface Draft {
  action: StaleAction;
  reason: string;
  note: string;
  ticker: string;
  cik: string;
}

function Evidence({ c }: { c: StaleCompanyOut }) {
  const p = c.proposal;
  if (!p) return null;
  return (
    <div className="adm-sub" data-testid="adm-stale-proposal">
      proposed: {reasonWords(p.reason)} · Form {p.form} filed {p.filed} ·{" "}
      <ExternalLink href={p.url ?? null}>{p.accession}</ExternalLink>
    </div>
  );
}

function DecideForm({
  c,
  actions,
  decide,
}: {
  c: StaleCompanyOut;
  actions: StaleAction[];
  decide: Decide;
}) {
  const start = c.standing?.reason ?? c.proposal?.reason ?? "";
  const [draft, setDraft] = useState<Draft | null>(null);
  const busy = decide.isPending;
  const label = c.ticker ?? c.security_id;
  if (!draft) {
    return (
      <div className="adm-repair-act">
        {actions.map((a) => (
          <button
            key={a}
            type="button"
            className="adm-minibtn"
            disabled={busy || (a === "withhold" && c.no_count)}
            title={a === "withhold" && c.no_count ? "No count is shown, so there is nothing to withhold" : undefined}
            onClick={() =>
              setDraft({ action: a, reason: a === "successor" ? "succeeded" : start, note: "", ticker: "", cik: "" })
            }
          >
            {ACTION_WORDS[a]}…
          </button>
        ))}
      </div>
    );
  }
  const reasons = draft.action === "reason" ? [...PERMANENT_REASONS, ...TEMPORARY_REASONS] : PERMANENT_REASONS;
  const set = (k: keyof Draft) => (e: { target: { value: string } }) => setDraft({ ...draft, [k]: e.target.value });
  return (
    <form
      className="adm-repair-act"
      data-testid="adm-stale-confirm"
      onSubmit={(e) => {
        e.preventDefault();
        if (!draftReady(draft)) return;
        decide.mutate(
          {
            securityId: c.security_id,
            body: {
              action: draft.action,
              reason: draft.reason as StaleReason,
              note: draft.note.trim() || null,
              ...(draft.action === "successor"
                ? { successor_ticker: draft.ticker.trim() || null, successor_cik: draft.cik.trim() || null }
                : {}),
            },
          },
          { onSuccess: () => setDraft(null) },
        );
      }}
    >
      <span className="adm-sub">
        {ACTION_WORDS[draft.action]} for {label}: {ACTION_HINT[draft.action]}
      </span>
      <select
        className="adm-input adm-input-sm"
        aria-label="reason"
        value={draft.reason}
        onChange={set("reason")}
        disabled={busy || draft.action === "successor"}
      >
        <option value="">pick a reason</option>
        {reasons.map((r) => (
          <option key={r} value={r}>
            {REASON_WORDS[r]}
          </option>
        ))}
      </select>
      {draft.action === "successor" && (
        <>
          <input
            className="adm-input adm-input-sm"
            type="text"
            aria-label="successor ticker"
            placeholder="Successor ticker"
            value={draft.ticker}
            onChange={set("ticker")}
            disabled={busy}
          />
          <input
            className="adm-input adm-input-sm"
            type="text"
            aria-label="successor CIK"
            placeholder="or its CIK"
            value={draft.cik}
            onChange={set("cik")}
            disabled={busy}
          />
        </>
      )}
      <input
        className="adm-input"
        type="text"
        aria-label="note"
        placeholder={draft.action === "reason" ? "Note (optional)" : "Why (required)"}
        maxLength={NOTE_MAX}
        value={draft.note}
        onChange={set("note")}
        disabled={busy}
      />
      <button type="submit" className="adm-minibtn" disabled={busy || !draftReady(draft)}>
        Confirm: {ACTION_WORDS[draft.action]}
      </button>
      <button type="button" className="adm-minibtn" disabled={busy} onClick={() => setDraft(null)}>
        Cancel
      </button>
    </form>
  );
}

function ReopenButton({ c, reopen }: { c: StaleCompanyOut; reopen: Reopen }) {
  const [confirming, setConfirming] = useState(false);
  const id = c.standing?.id;
  if (!id) return null;
  if (!confirming) {
    return (
      <div className="adm-repair-act">
        <button type="button" className="adm-minibtn" disabled={reopen.isPending} onClick={() => setConfirming(true)}>
          Reopen…
        </button>
      </div>
    );
  }
  return (
    <div className="adm-repair-act" data-testid="adm-stale-reopen-confirm">
      <span className="adm-sub">
        {reopenWords(c)}{" "}
        {c.kind === "decided" && (
          <>
            Any stale audit finding this decision closed stays closed: reopen it on the{" "}
            <Link to={companyFactsPath(c.security_id, null, "/admin/stale-companies")}>company page</Link>.
          </>
        )}
      </span>
      <button
        type="button"
        className="adm-minibtn"
        disabled={reopen.isPending}
        onClick={() => reopen.mutate({ decisionId: id }, { onSuccess: () => setConfirming(false) })}
      >
        Confirm reopen
      </button>
      <button type="button" className="adm-minibtn" disabled={reopen.isPending} onClick={() => setConfirming(false)}>
        Cancel
      </button>
    </div>
  );
}

function CompanyRow({
  c,
  decide,
  reopen,
  quiet,
}: {
  c: StaleCompanyOut;
  decide: Decide;
  reopen: Reopen;
  quiet?: boolean;
}) {
  const history = c.history ?? [];
  const actions: StaleAction[] =
    c.kind === "no_reason" ? ["reason"] : ["keep", "withhold", "successor", "reason"];
  return (
    <li data-testid="adm-stale-row" className={quiet ? "adm-quiet" : undefined}>
      <div>
        <Link className="adm-mono" to={companyFactsPath(c.security_id, null, "/admin/stale-companies")}>
          {c.ticker ?? c.security_id}
        </Link>
        {c.name ? <span className="adm-sub"> {c.name}</span> : null} · {countWords(c)} · {cashWords(c)}
        {c.cards ? <span className="adm-sub"> · on {c.cards === 1 ? "1 card" : `${c.cards} cards`}</span> : null}
      </div>
      {c.standing ? (
        <div className="adm-sub" data-testid="adm-stale-standing">
          {rowWords(c.standing)}
        </div>
      ) : null}
      <Evidence c={c} />
      {c.kind !== "decided" && <DecideForm c={c} actions={actions} decide={decide} />}
      {/* every standing row, a recorded reason included, has its visible inverse (WB#1) */}
      {c.standing && <ReopenButton c={c} reopen={reopen} />}
      {history.length > (c.standing ? 1 : 0) && (
        <details className="adm-quietlist">
          <summary className="adm-line adm-quiet">History ({history.length})</summary>
          <ul className="adm-problems adm-quietrows">
            {history.map((r) => (
              <li key={r.id} className="adm-sub">
                {rowWords(r)}
              </li>
            ))}
          </ul>
        </details>
      )}
    </li>
  );
}

export function StaleCompanies() {
  const q = useStaleCompanies();
  const decide = useDecideStaleCompany();
  const reopen = useReopenStaleCompany();
  const failed = [decide, reopen].find((m) => m.isError);
  const toDecide = q.data?.to_decide ?? [];
  const decided = q.data?.decided ?? [];
  const noReason = q.data?.no_reason ?? [];
  const row = (quiet: boolean) => (c: StaleCompanyOut) => (
    <CompanyRow key={c.security_id} c={c} decide={decide} reopen={reopen} quiet={quiet} />
  );

  return (
    <section className="adm-card" data-testid="adm-stale-companies">
      <div className="adm-h">Stale companies</div>
      <div className="adm-sub">
        Companies on a card, or with a reason or decision of their own, whose share count is past the age limit or
        that show none. A Form 15 or Form 25 on file proposes a reason (it changes nothing until you act). One reason covers the share count and the
        cash and burn. A decision applies to the count it was made on: a newer count ends it by itself.
      </div>
      {q.isError && <div className="adm-err">{errText(q.error)}</div>}
      {failed && <div className="adm-err">{errText(failed.error)}</div>}

      <div className="adm-line" data-testid="adm-stale-to-decide-head">
        To decide ({toDecide.length})
      </div>
      {toDecide.length > 0 ? (
        <ul className="adm-repairs adm-divided" data-testid="adm-stale-to-decide">
          {toDecide.map(row(false))}
        </ul>
      ) : (
        <div className="adm-sub">Nothing to decide.</div>
      )}

      {decided.length > 0 && (
        <details className="adm-quietlist" data-testid="adm-stale-decided">
          <summary className="adm-line adm-quiet">Decided ({decided.length})</summary>
          <ul className="adm-repairs adm-quietrows">{decided.map(row(true))}</ul>
        </details>
      )}

      {noReason.length > 0 && (
        <details className="adm-quietlist" data-testid="adm-stale-no-reason">
          <summary className="adm-line adm-quiet">No permanent reason ({noReason.length})</summary>
          <ul className="adm-repairs adm-quietrows">{noReason.map(row(true))}</ul>
        </details>
      )}
    </section>
  );
}
