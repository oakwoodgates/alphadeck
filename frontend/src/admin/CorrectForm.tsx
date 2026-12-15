import { useState } from "react";

import type { PlatformCandidateOut, PlatformCorrectIn, PlatformFactType } from "../api/hooks";
import { cashSymbol, labelCurrency, storedCurrency } from "../components/currency";
import { LIMITS } from "../api/limits";
import { DECISION_NOTE_HELP, FILING_NOT_ON_FILE_WORDS, filingWords, noteReady } from "./factWords";

// The steward's "Fix" form (S15: the button reads "Fix…", never "Correct…", which read as "mark as correct"; the
// route and the decision's action key stay `correct`): the value they type, the filing it comes from, and the date
// the filing states the value as of. It starts from the candidate (when one waits), the value shown, or an undone
// fix's set-aside version ("Fix again"), and refuses to send a blank value, a blank filing URL, a blank date or a note
// under LIMITS.decisionNoteMin characters (the note is required: the filing, the sentence that decides it, the second
// source; it is stored on the decision and shown wherever the decision is). The
// server judges the rest (a date older than the value shown is refused with its own sentence, shown beside the form
// by the block). A cash/burn value also takes its statement currency (an ISO code, e.g. CNY; blank = not recorded,
// never assumed USD) and the part of the cash that is short-term investments (blank = no split recorded; never
// negative, never above the cash).
//
// S14: the date is the value's AS-OF date (a cover's "As of November 02, 2026"), not the filing date. A share count
// shows the filing beside it when one is known (the prefilled candidate's or value's acceptance), else that none is
// on file: the server then dates the count by a filing on file that states it on that date, or by the save.
//
// A share count's ADS ratio is the ordinary shares per ADS ON THE COUNT'S DATE, a fraction allowed (0.1 = an ADS
// of one-tenth of a share); its date is a ratio change after the count (with "known") or the day the ADR
// program ended ("terminated", required). Migration 0229: the day the ratio was read (the filing date of the filing
// that stated it, "known" only), and the share basis the count is stated on (a filing made after a split often states
// a count dated before it on the post-split basis; the count's own date says pre-split). Blank = not stated.

export interface CorrectInit {
  shares: string;
  adsStatus: AdsStatus;
  adsRatio: string;
  /** A ratio change after the count's date (known) or the ADR termination (terminated); blank = none. */
  adsChangesOn?: string;
  /** The filing date of the filing that stated the ratio (known); blank = not stated. */
  adsReadOn?: string;
  /** The day whose share basis the count is stated on; blank = the count's own date. */
  countBasis?: string;
  cash: string;
  burn: string;
  sourceRef: string;
  eventDate: string;
  note: string;
  candidateId?: string;
  /** The label the figures are shown in before a code is typed ("?" for an unread currency, null = "$"). */
  currency?: string | null;
  /** The ISO code the fix states (blank = not recorded). */
  currencyCode?: string;
  /** The short-term-investment part of the cash (blank = no split recorded). */
  investments?: string;
  /** Display only, never sent: the filing the prefilled share count was found in (its accession and acceptance). */
  filingAccession?: string | null;
  filingAccepted?: string | null;
}

const str = (n: number | null | undefined) => (n == null ? "" : String(n));
type AdsStatus = "" | "known" | "unread" | "terminated";
const adsStatusOf = (s: string | null | undefined): AdsStatus =>
  s === "known" || s === "unread" || s === "terminated" ? s : "";

export const blankInit: CorrectInit = {
  shares: "",
  adsStatus: "",
  adsRatio: "",
  adsChangesOn: "",
  adsReadOn: "",
  countBasis: "",
  cash: "",
  burn: "",
  sourceRef: "",
  eventDate: "",
  note: "",
};

/** Prefill from a stored candidate: its own values, filing and date; the fix closes it. */
export function initFromCandidate(c: PlatformCandidateOut): CorrectInit {
  return {
    shares: str(c.shares),
    adsStatus: adsStatusOf(c.ads_ratio_status),
    adsRatio: str(c.ads_ratio),
    adsChangesOn: c.ads_ratio_changes_on ?? "",
    adsReadOn: c.ads_ratio_read_on ?? "",
    countBasis: c.count_basis_date ?? "",
    cash: str(c.cash_usd),
    burn: str(c.quarterly_burn_usd),
    sourceRef: c.source_ref ?? "",
    eventDate: c.event_date ?? "",
    note: "",
    candidateId: c.id,
    currency: labelCurrency(c.statement_currency, c.flags),
    currencyCode: c.statement_currency ?? "",
    investments: str(c.investments_usd),
    filingAccession: c.filing_accession ?? null,
    filingAccepted: c.filing_accepted ?? null,
  };
}

/** Prefill from a stored value (the value shown, or a set-aside version): same fields, no candidate. */
export function initFromValue(v: {
  shares?: number | null;
  ads_ratio?: number | null;
  ads_ratio_status?: string | null;
  ads_ratio_changes_on?: string | null;
  ads_ratio_read_on?: string | null;
  count_basis_date?: string | null;
  cash_usd?: number | null;
  quarterly_burn_usd?: number | null;
  currency?: string | null;
  investments_usd?: number | null;
  source?: string | null;
  source_ref?: string | null;
  valid_from: string;
  filing_accession?: string | null;
  filing_accepted?: string | null;
}): CorrectInit {
  return {
    shares: str(v.shares),
    adsStatus: adsStatusOf(v.ads_ratio_status),
    adsRatio: str(v.ads_ratio),
    adsChangesOn: v.ads_ratio_changes_on ?? "",
    adsReadOn: v.ads_ratio_read_on ?? "",
    countBasis: v.count_basis_date ?? "",
    cash: str(v.cash_usd),
    burn: str(v.quarterly_burn_usd),
    sourceRef: v.source_ref ?? "",
    eventDate: v.valid_from,
    note: "",
    currency: storedCurrency(v),
    currencyCode: v.currency ?? "",
    investments: str(v.investments_usd),
    filingAccession: v.filing_accession ?? null,
    filingAccepted: v.filing_accepted ?? null,
  };
}

/** An ISO currency code: three capital letters (the server's rule, `domain/text_types.CURRENCY_CODE_PATTERN`). */
export const CURRENCY_CODE = /^[A-Z]{3}$/;

/** A plain decimal number, as a number input would hold it: digits, at most one point with a digit after it, an
 * optional leading minus. No exponent ("1e3"), hex ("0x10"), plus sign, thousands separator or stray letter. */
const PLAIN_NUMBER = /^-?(\d+(\.\d+)?|\.\d+)$/;

/** A typed number that is really one: blank is not zero, and space around it is ignored. The number fields are plain
 * text inputs (a number input's stepper, wheel and arrow keys can nudge a typed share count by one), so this is the
 * only check on what was typed. A pasted "410,568,229" is refused, never read with its commas dropped. */
const isNum = (s: string) => PLAIN_NUMBER.test(s.trim());

/** The request body for the value type, or null while the form is not ready to send. */
export function correctBody(factType: PlatformFactType, f: CorrectInit): PlatformCorrectIn | null {
  const sourceRef = f.sourceRef.trim();
  if (!sourceRef || !f.eventDate || !noteReady(f.note)) return null;
  const common = {
    source_ref: sourceRef,
    event_date: f.eventDate,
    note: f.note.trim(),
    ...(f.candidateId ? { candidate_id: f.candidateId } : {}),
  };
  if (factType === "shares_outstanding") {
    if (!isNum(f.shares)) return null;
    if (f.adsStatus === "known" && !(isNum(f.adsRatio) && Number(f.adsRatio) > 0)) return null;
    const changesOn = (f.adsChangesOn ?? "").trim();
    if (f.adsStatus === "terminated" && !changesOn) return null;
    const readOn = (f.adsReadOn ?? "").trim();
    const basis = (f.countBasis ?? "").trim();
    // the server refuses a basis before the count's date (ISO dates compare as text)
    if (basis && basis < f.eventDate) return null;
    return {
      fact_type: "shares_outstanding",
      shares: Number(f.shares),
      ...(f.adsStatus === "known" ? { ads_ratio: Number(f.adsRatio), ads_ratio_status: "known" as const } : {}),
      ...(f.adsStatus === "unread" ? { ads_ratio_status: "unread" as const } : {}),
      ...(f.adsStatus === "terminated" ? { ads_ratio_status: "terminated" as const } : {}),
      ...((f.adsStatus === "known" || f.adsStatus === "terminated") && changesOn
        ? { ads_ratio_changes_on: changesOn }
        : {}),
      ...(f.adsStatus === "known" && readOn ? { ads_ratio_read_on: readOn } : {}),
      ...(basis ? { count_basis_date: basis } : {}),
      ...common,
    };
  }
  if (!isNum(f.cash) || !isNum(f.burn)) return null;
  const code = (f.currencyCode ?? "").trim();
  if (code && !CURRENCY_CODE.test(code)) return null;
  const part = (f.investments ?? "").trim();
  if (part && (!isNum(part) || Number(part) < 0 || Number(part) > Number(f.cash))) return null;
  return {
    fact_type: "cash_burn",
    cash_usd: Number(f.cash),
    quarterly_burn_usd: Number(f.burn),
    ...(code ? { currency: code } : {}),
    ...(part ? { investments_usd: Number(part) } : {}),
    ...common,
  };
}

export function CorrectForm({
  factType,
  init,
  busy,
  onSave,
  onCancel,
}: {
  factType: PlatformFactType;
  init: CorrectInit;
  busy: boolean;
  onSave: (body: PlatformCorrectIn) => void;
  onCancel: () => void;
}) {
  const [f, setF] = useState<CorrectInit>(init);
  const set = <K extends keyof CorrectInit>(k: K, v: CorrectInit[K]) => setF((p) => ({ ...p, [k]: v }));
  const body = correctBody(factType, f);
  const code = (f.currencyCode ?? "").trim();
  const sym = cashSymbol(CURRENCY_CODE.test(code) ? code : f.currency);
  return (
    <form
      className="cf-form"
      onSubmit={(e) => {
        e.preventDefault();
        if (body && !busy) onSave(body);
      }}
    >
      {factType === "shares_outstanding" ? (
        <>
          <label className="cf-field">
            Share count
            <input type="text" inputMode="decimal" value={f.shares} onChange={(e) => set("shares", e.target.value)} />
          </label>
          <label className="cf-field">
            ADS ratio status
            <select value={f.adsStatus} onChange={(e) => set("adsStatus", e.target.value as CorrectInit["adsStatus"])}>
              <option value="">not an ADS</option>
              <option value="known">known</option>
              <option value="unread">unread</option>
              <option value="terminated">ADR program ended</option>
            </select>
          </label>
          {f.adsStatus === "known" && (
            <label className="cf-field">
              ADS ratio
              <input
                type="text"
                inputMode="decimal"
                placeholder="ordinary shares per ADS; 0.1 = one-tenth of a share"
                value={f.adsRatio}
                onChange={(e) => set("adsRatio", e.target.value)}
              />
            </label>
          )}
          {(f.adsStatus === "known" || f.adsStatus === "terminated") && (
            <label className="cf-field">
              {f.adsStatus === "terminated" ? "ADR program ended on" : "Ratio changes on (blank = no change after the count)"}
              <input type="date" value={f.adsChangesOn ?? ""} onChange={(e) => set("adsChangesOn", e.target.value)} />
            </label>
          )}
          {f.adsStatus === "known" && (
            <label className="cf-field">
              Ratio read on (the filing date of the filing that states it)
              <input type="date" value={f.adsReadOn ?? ""} onChange={(e) => set("adsReadOn", e.target.value)} />
            </label>
          )}
          <label className="cf-field">
            Share basis of (blank = the count&apos;s own date; required when a split falls after the count&apos;s date
            and no filing on file dates the count: the count&apos;s own date if pre-split, the split&apos;s listed date
            on Splits (its first trading session, not the filing&apos;s legal date) or later if post-split)
            <input type="date" value={f.countBasis ?? ""} onChange={(e) => set("countBasis", e.target.value)} />
          </label>
        </>
      ) : (
        <>
          <label className="cf-field">
            Cash ({sym})
            <input type="text" inputMode="decimal" value={f.cash} onChange={(e) => set("cash", e.target.value)} />
          </label>
          <label className="cf-field">
            Quarterly burn ({sym})
            <input type="text" inputMode="decimal" value={f.burn} onChange={(e) => set("burn", e.target.value)} />
          </label>
          <label className="cf-field">
            Currency (ISO code)
            <input
              type="text"
              maxLength={3}
              placeholder="blank = not recorded"
              value={f.currencyCode ?? ""}
              onChange={(e) => set("currencyCode", e.target.value.toUpperCase())}
            />
          </label>
          <label className="cf-field">
            Of which short-term investments ({sym})
            <input
              type="text"
              inputMode="decimal"
              placeholder="blank = no split"
              value={f.investments ?? ""}
              onChange={(e) => set("investments", e.target.value)}
            />
          </label>
        </>
      )}
      <label className="cf-field wide">
        Filing URL
        <input type="text" value={f.sourceRef} onChange={(e) => set("sourceRef", e.target.value)} />
      </label>
      <label className="cf-field">
        As of (the date the filing states)
        <input type="date" value={f.eventDate} onChange={(e) => set("eventDate", e.target.value)} />
      </label>
      {factType === "shares_outstanding" && (
        <div className="cf-field cf-quiet" data-testid="cf-form-filing">
          Filing:{" "}
          {/* the prefilled filing dates only the prefilled count, date and ADS reading */}
          {(f.shares === init.shares &&
          f.eventDate === init.eventDate &&
          f.adsStatus === init.adsStatus &&
          f.adsRatio === init.adsRatio &&
          (f.adsChangesOn ?? "") === (init.adsChangesOn ?? "") &&
          (f.adsReadOn ?? "") === (init.adsReadOn ?? "") &&
          (f.countBasis ?? "") === (init.countBasis ?? "")
            ? filingWords(init.filingAccession, init.filingAccepted)
            : null) ?? FILING_NOT_ON_FILE_WORDS}
        </div>
      )}
      <label className="cf-field wide">
        Fix note (required)
        <textarea rows={2} maxLength={LIMITS.prose} value={f.note} onChange={(e) => set("note", e.target.value)} />
      </label>
      <div className="cf-field wide cf-quiet">{DECISION_NOTE_HELP}</div>
      <div className="cf-row">
        <button type="submit" className="adm-minibtn primary" disabled={!body || busy}>
          Save fix
        </button>
        <button type="button" className="adm-minibtn adm-ghost" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}
