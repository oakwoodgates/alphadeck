import { useState } from "react";

import {
  useFundAttach,
  useRadarFunds,
  useRadarSendToInbox,
  type FundAttachOut,
  type FundFilingOut,
  type FundMatchOut,
  type FundOut,
} from "../api/hooks";
import { errText } from "../workbench/format";
import { MatchLine, StageChips } from "./fundParts";
import { ExternalLink } from "../components/ExternalLink";

const NOT_IN_LIST = "This fund is not in the company list yet. A steward can add it.";
const LOADING_NOW = "Added. Its prices and filings are loading now; the price appears in a few minutes.";
const LOADING_LATER =
  "Added. Its prices and filings load in the background outside the nightly window; until then it shows no price.";

function loadLine(r: FundAttachOut): string | null {
  if (!r.added) return null;
  if (r.ingest) return LOADING_NOW;
  if (r.onboarding) return LOADING_LATER;
  return null;
}

function filterFilingByPlaybook(
  f: FundFilingOut,
  allowedThesisIds: Set<string> | null | undefined,
): FundFilingOut | null {
  if (!allowedThesisIds) return f;
  const funds = f.funds.map((fund) => ({
    ...fund,
    matches: (fund.matches ?? []).filter((m) => allowedThesisIds.has(m.thesis_id)),
  }));
  if (!funds.some((fund) => fund.matches.length > 0)) return null;
  return { ...f, funds };
}

/** The fund launch tape (docs/FUND_RADAR.md): one row per FILING, newest first. Display only, pull-only (#7), every
 *  row links its filing (#6). Defaults keep it quiet: filings with a fund that fits a live card, with the rest one
 *  click away and COUNTED (keep-it-visible), and old confidential filings SEC released held back and counted. A
 *  batch filing (dozens of single-stock wrappers) is one collapsed row, opened on click.
 *  Matched rows offer reversible 1-click Add/Remove from ETFs (when tickered) and Send to Build Studio (Tier 3A). */
export function FundLaunches({
  allowedThesisIds = null,
}: {
  allowedThesisIds?: Set<string> | null;
}) {
  const [showAll, setShowAll] = useState(false);
  const [includePrivate, setIncludePrivate] = useState(false);
  const [loadMsg, setLoadMsg] = useState<string | null>(null);
  const q = useRadarFunds({ days: 90, includePrivate, matchedOnly: !showAll });
  const attach = useFundAttach();
  const sendInbox = useRadarSendToInbox();
  const d = q.data;
  const counts = d?.counts;

  const filings = (d?.filings ?? [])
    .map((f) => filterFilingByPlaybook(f, allowedThesisIds))
    .filter((f): f is FundFilingOut => f !== null);

  return (
    <div className="sect">
      <div className="sect-h">
        Fund launches{" "}
        <em>
          · new fund filings on EDGAR, the night they go public — a recommendation to look, never a signal
        </em>
      </div>
      {d && counts && (
        <div className="note">
          {counts.filings} filings · {counts.funds} funds in the last {d.window_days} days ·{" "}
          {counts.matched_funds} fit a live card · stages are the nights we first saw each fact
        </div>
      )}
      {d && counts && (
        <div className="fl-toggles">
          {!allowedThesisIds && (
            <label>
              <input type="checkbox" checked={showAll} onChange={(e) => setShowAll(e.target.checked)} />{" "}
              show all ({counts.unmatched_funds} unmatched)
            </label>
          )}
          {(counts.private_held_back_filings > 0 || includePrivate) && (
            <label>
              <input
                type="checkbox"
                checked={includePrivate}
                onChange={(e) => setIncludePrivate(e.target.checked)}
              />{" "}
              include old filings SEC released ({counts.private_held_back_funds})
            </label>
          )}
        </div>
      )}
      {q.isLoading && <div className="note">Loading…</div>}
      {q.error != null && <div className="note err">fund tape unreachable: {errText(q.error)}</div>}
      {attach.error != null &&
        (errText(attach.error) === NOT_IN_LIST ? (
          <div className="note err">{NOT_IN_LIST}</div>
        ) : (
          <div className="note err">add/remove ETFs failed: {errText(attach.error)}</div>
        ))}
      {sendInbox.error != null && (
        <div className="note err">send to Build Studio failed: {errText(sendInbox.error)}</div>
      )}
      {loadMsg && <div className="note">{loadMsg}</div>}
      {d && filings.length === 0 && (
        <div className="note">
          {allowedThesisIds
            ? "No fund launch in the window matches a card in this Playbook."
            : showAll
              ? "No fund filings in the window yet — the tape fills as the nightly scan runs."
              : "No filing in the window has a fund that fits a live card."}
        </div>
      )}
      <div className="radar-tape">
        {filings.map((f) => (
          <FilingRow
            key={f.accession}
            f={f}
            attach={attach}
            sendInbox={sendInbox}
            onLoadMsg={setLoadMsg}
          />
        ))}
      </div>
    </div>
  );
}

/** The cards a filing's funds fit, best first, for the collapsed batch row: cards with a theme read first (signal
 *  tier, then broad), then by how many of the filing's funds hit them, then by name. */
export function rankCards(f: FundFilingOut): string[] {
  const stat = new Map<string, { tier: number; funds: number }>();
  for (const fund of f.funds) {
    for (const m of fund.matches ?? []) {
      const tier = m.tier === "signal" ? 0 : m.tier === "broad" ? 1 : 2;
      const s = stat.get(m.thesis_name) ?? { tier: 2, funds: 0 };
      stat.set(m.thesis_name, { tier: Math.min(s.tier, tier), funds: s.funds + 1 });
    }
  }
  return [...stat.entries()]
    .sort((a, b) => a[1].tier - b[1].tier || b[1].funds - a[1].funds || a[0].localeCompare(b[0]))
    .map(([name]) => name);
}

function FundMatchActions({
  filing,
  fund,
  m,
  attach,
  sendInbox,
  onLoadMsg,
}: {
  filing: FundFilingOut;
  fund: FundOut;
  m: FundMatchOut;
  attach: ReturnType<typeof useFundAttach>;
  sendInbox: ReturnType<typeof useRadarSendToInbox>;
  onLoadMsg: (msg: string | null) => void;
}) {
  const symbol = (fund.symbols ?? [])[0];
  const inEtfs = Boolean(m.in_etfs);
  const inInbox = Boolean(m.in_inbox);

  return (
    <span className="radar-actions">
      {symbol && (
        <button
          type="button"
          className="wb-mini"
          disabled={attach.isPending}
          title={
            inEtfs
              ? `remove ${symbol} from ${m.thesis_name}'s ETFs link (reversible)`
              : `add ${symbol} to ${m.thesis_name}'s ETFs link (a silent link: never counts toward the call)`
          }
          onClick={() => {
            if (inEtfs) {
              onLoadMsg(null);
              attach.mutate({ thesis_id: m.thesis_id, symbol, detach: true });
            } else {
              attach.mutate(
                { thesis_id: m.thesis_id, symbol, detach: false },
                { onSuccess: (r) => onLoadMsg(loadLine(r)) },
              );
            }
          }}
        >
          {inEtfs ? "✓ in ETFs — remove" : `+ add ${symbol} to ETFs`}
        </button>
      )}
      {(!inEtfs || inInbox) && (
        <button
          type="button"
          className="wb-mini ghost"
          disabled={sendInbox.isPending}
          title={
            inInbox
              ? `remove from ${m.thesis_name}'s Build Studio Inbox (reversible)`
              : `queue in ${m.thesis_name}'s Build Studio Inbox (Tier 3A · Fund Launch) without changing the live basket`
          }
          onClick={() =>
            sendInbox.mutate({
              thesis_id: m.thesis_id,
              source: "fund",
              ticker: symbol ?? null,
              company_name: fund.name,
              accession: filing.accession,
              form: filing.form,
              filed: filing.public_date,
              url: filing.url ?? null,
              signal_terms: m.signal_terms ?? [],
              broad_terms: m.broad_terms ?? [],
              remove: inInbox,
            })
          }
        >
          {inInbox ? "✓ in Build Studio — undo" : "Send to Build Studio (Tier 3A)"}
        </button>
      )}
    </span>
  );
}

function FilingRow({
  f,
  attach,
  sendInbox,
  onLoadMsg,
}: {
  f: FundFilingOut;
  attach: ReturnType<typeof useFundAttach>;
  sendInbox: ReturnType<typeof useRadarSendToInbox>;
  onLoadMsg: (msg: string | null) => void;
}) {
  const [open, setOpen] = useState(false);
  const batch = f.funds.length > 1;
  const single = f.funds[0];
  const cardNames = rankCards(f);
  const SHOWN = 5;
  return (
    <div className="radar-row fl-row">
      <div className="radar-top">
        <span className="radar-date">{f.public_date}</span>
        {batch ? (
          <button
            type="button"
            className="fl-batch"
            aria-expanded={open}
            onClick={() => setOpen((o) => !o)}
            title="a batch filing — open to list its funds"
          >
            {open ? "▾" : "▸"} {f.funds.length} funds
          </button>
        ) : (
          <>
            {single.symbols?.[0] && (
              <span className="radar-ticker">{single.symbols[0]}</span>
            )}
            <span className="radar-co">{single.name}</span>
          </>
        )}
        <span className="fl-trust">{f.trust}</span>
        <span className="idchip" title="the filing's form type">
          {f.form}
        </span>
        {f.private_to_public && (
          <span className="fl-old" title="an old confidential filing SEC released; counted from its release day">
            released
          </span>
        )}
        {!batch && <StageChips stage={single.stage} />}
        <ExternalLink className="radar-link" href={f.url}>
          filing ↗
        </ExternalLink>
      </div>
      {!batch && (single.matches ?? []).length > 0 && (
        <div className="radar-matches">
          {(single.matches ?? []).map((m) => (
            <MatchLine
              key={m.thesis_id}
              m={m}
              actions={
                <FundMatchActions
                  filing={f}
                  fund={single}
                  m={m}
                  attach={attach}
                  sendInbox={sendInbox}
                  onLoadMsg={onLoadMsg}
                />
              }
            />
          ))}
        </div>
      )}
      {batch && !open && cardNames.length > 0 && (
        <div className="fl-fits">
          fits {cardNames.slice(0, SHOWN).join(" · ")}
          {cardNames.length > SHOWN && (
            <span className="fl-more"> · +{cardNames.length - SHOWN} more cards</span>
          )}
        </div>
      )}
      {batch && open && (
        <div className="fl-funds">
          {f.funds.map((fund) => (
            <div className="fl-fund" key={fund.key}>
              <div className="fl-fund-top">
                {fund.symbols?.[0] && (
                  <span className="radar-ticker">{fund.symbols[0]}</span>
                )}
                <span className="radar-co">{fund.name}</span>
                <StageChips stage={fund.stage} />
              </div>
              {(fund.matches ?? []).map((m) => (
                <MatchLine
                  key={m.thesis_id}
                  m={m}
                  actions={
                    <FundMatchActions
                      filing={f}
                      fund={fund}
                      m={m}
                      attach={attach}
                      sendInbox={sendInbox}
                      onLoadMsg={onLoadMsg}
                    />
                  }
                />
              ))}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
