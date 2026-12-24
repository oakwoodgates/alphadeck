import { useState, type ReactNode } from "react";
import { useSearchParams } from "react-router";

import { usePlaybooks } from "../api/buildHooks";
import {
  useRadarLifecycle,
  useRadarSendToInbox,
  useRadarSpac,
  useSpacAttach,
  useSpacCatalyst,
  type SpacEventOut,
} from "../api/hooks";
import { errText } from "../workbench/format";
import { ExternalLink } from "../components/ExternalLink";
import { FundLaunches } from "./FundLaunches";
import { TermBadges } from "./fundParts";
import { LifecycleAlerts } from "./LifecycleAlerts";
import { loadLine } from "./loadLine";
import { NewIpos } from "./NewIpos";

interface Props {
  header?: ReactNode;
}

type RadarTab = "spac" | "funds" | "ipos" | "lifecycle";

function parseTab(raw: string | null): RadarTab {
  if (raw === "funds" || raw === "ipos" || raw === "lifecycle") return raw;
  return "spac";
}

// The deal-state chip copy — the honest frame (Rev 2): a DA is a LEAD to watch, not a live name.
// "searching" is the quiet default and renders plain; the three transitions get labeled chips.
const STATE_LABEL: Record<SpacEventOut["deal_state"], string> = {
  searching: "searching",
  announced: "deal announced",
  terminated: "deal terminated",
  completed: "combination completed",
};

/** Radar V2 (/radar): quiet, pull-only (#7) cross-card discovery & maintenance tapes — SPAC,
 *  Fund launches, New IPOs, and Lifecycle alerts — with a workspace Playbook filter (?playbook=).
 *  Every match is a recommendation (#10); every write is operator-clicked and reversible (WB#1). */
export function Radar({ header }: Props) {
  const [searchParams, setSearchParams] = useSearchParams();
  const tab = parseTab(searchParams.get("tab"));
  const selectedPlaybookId = searchParams.get("playbook");

  const playbooksQ = usePlaybooks({ includeArchived: false });
  const playbooks = playbooksQ.data ?? [];
  const activePlaybook = playbooks.find((p) => p.id === selectedPlaybookId) ?? null;
  const allowedThesisIds = activePlaybook
    ? new Set((activePlaybook.cards ?? []).map((c) => c.thesis_id))
    : null;

  const lifecycleQ = useRadarLifecycle(90);
  const lifecycleCount = (lifecycleQ.data?.alerts ?? []).filter(
    (a) => !allowedThesisIds || allowedThesisIds.has(a.thesis_id),
  ).length;

  const setTab = (t: RadarTab) =>
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        if (t === "spac") next.delete("tab");
        else next.set("tab", t);
        return next;
      },
      { replace: true },
    );

  const setPlaybook = (id: string | null) =>
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        if (id) next.set("playbook", id);
        else next.delete("playbook");
        return next;
      },
      { replace: true },
    );

  return (
    <div className="board-shell adm-shell">
      {header}

      <main className="radar-main">
        {playbooks.length > 0 && (
          <div className="radar-pb-wrap">
            <div className="board-pb-bar radar-pb-bar" aria-label="Filter radar by Playbook">
              <span className="board-pb-lbl">Playbook</span>
              <button
                type="button"
                className={`board-pb-pill${!activePlaybook ? " on" : ""}`}
                aria-pressed={!activePlaybook}
                onClick={() => setPlaybook(null)}
              >
                All cards
              </button>
              {playbooks.map((pb) => {
                const active = activePlaybook?.id === pb.id;
                return (
                  <button
                    key={pb.id}
                    type="button"
                    className={`board-pb-pill${active ? " on" : ""}`}
                    aria-pressed={active}
                    onClick={() => setPlaybook(active ? null : pb.id)}
                  >
                    {pb.name}
                  </button>
                );
              })}
            </div>
            {activePlaybook && (
              <div className="note radar-pb-note">
                Filtered to Playbook <strong>{activePlaybook.name}</strong> (
                {(activePlaybook.cards ?? []).length} card
                {(activePlaybook.cards ?? []).length === 1 ? "" : "s"})
                {" · "}
                <button
                  type="button"
                  className="wb-mini ghost"
                  onClick={() => setPlaybook(null)}
                >
                  Clear
                </button>
              </div>
            )}
          </div>
        )}

        <div className="radar-tabs" role="tablist" aria-label="radar tapes">
          <button
            type="button"
            role="tab"
            aria-selected={tab === "spac"}
            className={`radar-tab${tab === "spac" ? " on" : ""}`}
            onClick={() => setTab("spac")}
          >
            SPAC
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === "funds"}
            className={`radar-tab${tab === "funds" ? " on" : ""}`}
            onClick={() => setTab("funds")}
          >
            Fund launches
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === "ipos"}
            className={`radar-tab${tab === "ipos" ? " on" : ""}`}
            onClick={() => setTab("ipos")}
          >
            New IPOs
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === "lifecycle"}
            className={`radar-tab${tab === "lifecycle" ? " on" : ""}`}
            onClick={() => setTab("lifecycle")}
          >
            Lifecycle alerts
            {lifecycleCount > 0 && <span className="radar-tab-n">{lifecycleCount}</span>}
          </button>
        </div>

        {tab === "funds" ? (
          <FundLaunches allowedThesisIds={allowedThesisIds} />
        ) : tab === "ipos" ? (
          <NewIpos allowedThesisIds={allowedThesisIds} />
        ) : tab === "lifecycle" ? (
          <LifecycleAlerts allowedThesisIds={allowedThesisIds} />
        ) : (
          <SpacTape allowedThesisIds={allowedThesisIds} />
        )}
      </main>
    </div>
  );
}

function SpacTape({ allowedThesisIds }: { allowedThesisIds: Set<string> | null }) {
  const [signalOnly, setSignalOnly] = useState(false);
  const q = useRadarSpac(90);
  const attach = useSpacAttach();
  const sendInbox = useRadarSendToInbox();
  const catalyst = useSpacCatalyst();
  const rawEvents = q.data?.events ?? [];

  const playbookScoped = rawEvents
    .map((e) => ({
      ...e,
      matches: allowedThesisIds
        ? (e.matches ?? []).filter((m) => allowedThesisIds.has(m.thesis_id))
        : (e.matches ?? []),
    }))
    .filter((e) => (!allowedThesisIds ? true : e.matches.length > 0));

  const matchedCount = playbookScoped.filter((e) => e.matches.length > 0).length;
  const signalCount = playbookScoped.filter((e) =>
    e.matches.some((m) => (m.signal_terms ?? []).length > 0),
  ).length;
  const broadOnlyCount = matchedCount - signalCount;

  const events = signalOnly
    ? playbookScoped
        .map((e) => ({
          ...e,
          matches: e.matches.filter((m) => (m.signal_terms ?? []).length > 0),
        }))
        .filter((e) => e.matches.length > 0)
    : playbookScoped;

  return (
    <div>
      <div className="sect">
        <div className="sect-h">
          SPAC Radar{" "}
          <em>
            · blank-check transition filings — a deal announcement is a lead to watch, not a live
            name (pre-liquidity target; deals can die before close)
          </em>
        </div>
        {q.data && (
          <div className="note">
            {q.data.shells_known} shells known · filings from the last {q.data.window_days} days ·
            fed nightly by the cron (backfill: <code>python -m pipeline.spac_radar --days 30</code>)
          </div>
        )}
        {q.data && (matchedCount > 0 || signalOnly) && (
          <div className="fl-toggles">
            <label>
              <input
                type="checkbox"
                checked={signalOnly}
                onChange={(e) => setSignalOnly(e.target.checked)}
              />{" "}
              Signal matches only ({matchedCount} matched · {signalCount} signal · {broadOnlyCount}{" "}
              broad-only)
            </label>
          </div>
        )}
        {q.isLoading && <div className="note">Loading…</div>}
        {q.error != null && <div className="note err">radar unreachable: {errText(q.error)}</div>}
        {!q.isLoading && !q.error && events.length === 0 && (
          <div className="note">
            {allowedThesisIds
              ? "No SPAC transition filing in the window matches a card in this Playbook."
              : signalOnly
                ? "No SPAC filing in the window hit a SIGNAL term."
                : "No transition filings in the window yet — the tape fills as the nightly scan runs."}
          </div>
        )}
        {attach.data?.onboarding?.not_started && (
          <div className="note">{loadLine(attach.data)}</div>
        )}
        {attach.error != null && (
          <div className="note err">add/remove failed: {errText(attach.error)}</div>
        )}
        {sendInbox.error != null && (
          <div className="note err">send to Build Studio failed: {errText(sendInbox.error)}</div>
        )}
        {catalyst.error != null && (
          <div className="note err">catalyst prefill failed: {errText(catalyst.error)}</div>
        )}
        <div className="radar-tape">
          {events.map((e) => (
            <RadarRow
              key={e.accession}
              e={e}
              attach={attach}
              sendInbox={sendInbox}
              catalyst={catalyst}
            />
          ))}
        </div>
      </div>
    </div>
  );
}

function RadarRow({
  e,
  attach,
  sendInbox,
  catalyst,
}: {
  e: SpacEventOut;
  attach: ReturnType<typeof useSpacAttach>;
  sendInbox: ReturnType<typeof useRadarSendToInbox>;
  catalyst: ReturnType<typeof useSpacCatalyst>;
}) {
  const matches = e.matches ?? [];
  const holders = e.in_basket_of ?? [];
  const inInbox = e.in_inbox_of ?? [];
  return (
    <div className="radar-row">
      <div className="radar-top">
        <span className="radar-date">{e.filed}</span>
        <span className="radar-ticker">{e.ticker ?? "—"}</span>
        <span className="radar-co">{e.company_name}</span>
        <span className="idchip" title="the filing's form type (+ 8-K item codes when resolvable)">
          {e.form}
          {e.items && e.items.length > 0 ? ` · ${e.items.join(" ")}` : ""}
        </span>
        <span className={`radar-state ${e.deal_state}`}>{STATE_LABEL[e.deal_state]}</span>
        <ExternalLink className="radar-link" href={e.url}>
          filing ↗
        </ExternalLink>
      </div>
      {/* per-thesis matches — recommendations (#10): visible, act only on a click. Honest loudness:
          rows with no match carry no controls at all. */}
      {matches.length > 0 && (
        <div className="radar-matches">
          {matches.map((m) => {
            const inBasket = holders.includes(m.thesis_id);
            const queued = inInbox.includes(m.thesis_id);
            return (
              <div className="radar-match" key={m.thesis_id}>
                <span className="rm-th">matches {m.thesis_name}</span>
                <TermBadges
                  signalTerms={m.signal_terms}
                  broadTerms={m.broad_terms}
                  truncated={m.truncated}
                />
                {!inBasket && (
                  <button
                    type="button"
                    className="wb-mini"
                    disabled={sendInbox.isPending}
                    title={
                      queued
                        ? `remove from ${m.thesis_name}'s Build Studio Inbox (reversible)`
                        : `queue in ${m.thesis_name}'s Build Studio Inbox (Tier 2A · SPAC DA) without mutating the live basket`
                    }
                    onClick={() =>
                      sendInbox.mutate({
                        thesis_id: m.thesis_id,
                        source: "spac",
                        security_id: e.security_id ?? null,
                        cik: e.cik,
                        ticker: e.ticker ?? null,
                        company_name: e.company_name,
                        accession: e.accession,
                        form: e.form,
                        filed: e.filed,
                        url: e.url ?? null,
                        signal_terms: m.signal_terms ?? [],
                        broad_terms: m.broad_terms ?? [],
                        remove: queued,
                      })
                    }
                  >
                    {queued
                      ? "✓ in Build Studio — undo"
                      : "Send to Build Studio (Tier 2A · SPAC DA)"}
                  </button>
                )}
                {e.security_id != null && (
                  <button
                    type="button"
                    className="wb-mini"
                    disabled={attach.isPending}
                    title={
                      inBasket
                        ? "remove from the basket — returns to the prior state (reversible)"
                        : "add to the thesis basket as an uncharacterized member — the finalize rail characterizes it"
                    }
                    onClick={() =>
                      attach.mutate({ thesis_id: m.thesis_id, cik: e.cik, detach: inBasket })
                    }
                  >
                    {inBasket ? "✓ in basket — remove" : `+ add to ${m.thesis_name}`}
                  </button>
                )}
                <button
                  type="button"
                  className="wb-mini ghost"
                  disabled={catalyst.isPending}
                  title="prefill a display-calendar catalyst (the events you're watching) — never an auto conviction fact"
                  onClick={() =>
                    catalyst.mutate({
                      thesisId: m.thesis_id,
                      label: `${e.ticker ?? e.company_name} combination vote`,
                    })
                  }
                >
                  + vote catalyst
                </button>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
