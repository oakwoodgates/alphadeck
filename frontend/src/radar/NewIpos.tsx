import { useState } from "react";

import {
  useRadarIpos,
  useRadarSendToInbox,
  type IpoEventOut,
} from "../api/hooks";
import { ExternalLink } from "../components/ExternalLink";
import { errText } from "../workbench/format";
import { TermBadges } from "./fundParts";

/** New IPOs Radar tab (?tab=ipos): stored S-1 / S-1/A / F-1 / F-1/A filings with secondary-offering
 *  suppression (no prior 10-K/20-F/10-Q) and blank-check/ETF exclusion. Display-only, pull-only (#7);
 *  operator-clicked reversible Send to Build Studio (Tier 2B · New IPO). */
export function NewIpos({
  allowedThesisIds = null,
}: {
  allowedThesisIds?: Set<string> | null;
}) {
  const [showAll, setShowAll] = useState(false);
  const [signalOnly, setSignalOnly] = useState(false);
  const q = useRadarIpos({ days: 90, matchedOnly: !showAll });
  const sendInbox = useRadarSendToInbox();
  const d = q.data;
  const counts = d?.counts;

  const playbookScoped = (d?.events ?? [])
    .map((e) => ({
      ...e,
      matches: allowedThesisIds
        ? (e.matches ?? []).filter((m) => allowedThesisIds.has(m.thesis_id))
        : (e.matches ?? []),
    }))
    .filter((e) => (!allowedThesisIds ? true : e.matches.length > 0));

  const events = signalOnly
    ? playbookScoped
        .map((e) => ({
          ...e,
          matches: e.matches.filter((m) => (m.signal_terms ?? []).length > 0),
        }))
        .filter((e) => e.matches.length > 0)
    : playbookScoped;

  const wholeBroadOnlyCount = Math.max(0, (counts?.matched ?? 0) - (counts?.signal_matched ?? 0));
  const matchedCount = allowedThesisIds
    ? playbookScoped.filter((e) => e.matches.length > 0).length
    : (counts?.matched ?? 0);
  const signalCount = allowedThesisIds
    ? playbookScoped.filter((e) => e.matches.some((m) => (m.signal_terms ?? []).length > 0)).length
    : (counts?.signal_matched ?? 0);
  const broadOnlyCount = Math.max(0, matchedCount - signalCount);

  return (
    <div className="sect">
      <div className="sect-h">
        New IPOs{" "}
        <em>
          · S-1 and F-1 registration filings (secondary offerings, blank checks, and ETFs suppressed)
          — a lead to review in Build Studio, never a signal
        </em>
      </div>
      {d && counts && (
        <div className="note">
          {counts.total} IPOs in the last {d.window_days} days · {counts.matched} matched (
          {counts.signal_matched} signal · {wholeBroadOnlyCount} broad-only) · {counts.unmatched}{" "}
          unmatched
        </div>
      )}
      {d && counts && (
        <div className="fl-toggles">
          <label>
            <input
              type="checkbox"
              checked={signalOnly}
              onChange={(e) => setSignalOnly(e.target.checked)}
            />{" "}
            Signal matches only ({signalCount} signal · {broadOnlyCount} broad-only)
          </label>
          {!allowedThesisIds && !signalOnly && (
            <label>
              <input
                type="checkbox"
                checked={showAll}
                onChange={(e) => setShowAll(e.target.checked)}
              />{" "}
              Show all ({counts.unmatched} unmatched)
            </label>
          )}
        </div>
      )}
      {q.isLoading && <div className="note">Loading…</div>}
      {q.error != null && <div className="note err">IPO tape unreachable: {errText(q.error)}</div>}
      {sendInbox.error != null && (
        <div className="note err">send to Build Studio failed: {errText(sendInbox.error)}</div>
      )}
      {d && events.length === 0 && (
        <div className="note">
          {allowedThesisIds
            ? "No new IPO in the window matches a card in this Playbook."
            : signalOnly
              ? "No new IPO in the window hit a SIGNAL term."
              : showAll
                ? "No new IPO filings in the window yet."
                : "No new IPO in the window matches a live card."}
        </div>
      )}
      <div className="radar-tape">
        {events.map((e) => (
          <IpoRow key={e.accession} e={e} sendInbox={sendInbox} />
        ))}
      </div>
    </div>
  );
}

function IpoRow({
  e,
  sendInbox,
}: {
  e: IpoEventOut;
  sendInbox: ReturnType<typeof useRadarSendToInbox>;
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
        {e.sector && <span className="fl-trust">{e.sector}</span>}
        <span className="idchip" title="the registration form type">
          {e.form}
        </span>
        <ExternalLink className="radar-link" href={e.url}>
          filing ↗
        </ExternalLink>
      </div>
      {e.snippet && <div className="radar-snippet">{e.snippet}</div>}
      {matches.length > 0 && (
        <div className="radar-matches">
          {matches.map((m) => {
            const inBasket = holders.includes(m.thesis_id);
            const queued = inInbox.includes(m.thesis_id);
            return (
              <div className="radar-match" key={m.thesis_id}>
                <span className="rm-th">matches {m.thesis_name}</span>
                <TermBadges signalTerms={m.signal_terms} broadTerms={m.broad_terms} />
                {inBasket ? (
                  <span className="idchip" title={`already in ${m.thesis_name}'s basket`}>
                    ✓ in basket
                  </span>
                ) : (
                  <button
                    type="button"
                    className="wb-mini"
                    disabled={sendInbox.isPending}
                    title={
                      queued
                        ? `remove from ${m.thesis_name}'s Build Studio Inbox (reversible)`
                        : `queue in ${m.thesis_name}'s Build Studio Inbox (Tier 2B · New IPO) without mutating the live basket`
                    }
                    onClick={() =>
                      sendInbox.mutate({
                        thesis_id: m.thesis_id,
                        source: "ipo",
                        security_id: e.security_id,
                        cik: e.cik ?? null,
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
                    {queued ? "✓ in Build Studio — undo" : "Send to Build Studio (Tier 2B · New IPO)"}
                  </button>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
