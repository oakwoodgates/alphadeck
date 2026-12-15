// The steward's company page: its words and small pure helpers (the splitWords.ts idiom). Every sentence a person
// reads here is American English. Quiet unless a function says `loud`: loudness marks what the steward owes a
// decision on, never the rule.

import type {
  PlatformAppliedValueOut,
  PlatformCandidateOut,
  PlatformDecisionOut,
  PlatformExtractValueOut,
  PlatformExtractionAttemptOut,
  PlatformFactType,
  PlatformUserFlagOut,
  PlatformValueOut,
} from "../api/hooks";
import { LIMITS } from "../api/limits";
import { cashSymbol, labelCurrency, storedCurrency } from "../components/currency";

export const FACT_TITLE: Record<PlatformFactType, string> = {
  shares_outstanding: "Share count",
  cash_burn: "Cash and burn",
};

/** A UTC instant or date as the day it falls on: "2026-08-04". */
export const day = (iso: string | null | undefined): string => (iso ? iso.slice(0, 10) : "");

export const fmtInt = (n: number): string => n.toLocaleString("en-US", { maximumFractionDigits: 0 });

/** Money in the statement's own currency symbol, never converted. */
export function fmtMoney(n: number, currency?: string | null): string {
  const sym = cashSymbol(currency);
  return n < 0 ? `-${sym}${fmtInt(-n)}` : `${sym}${fmtInt(n)}`;
}

type Valued = Pick<
  PlatformAppliedValueOut,
  "shares" | "ads_ratio" | "ads_ratio_status" | "cash_usd" | "quarterly_burn_usd" | "investments_usd"
> & { ads_ratio_changes_on?: string | null };

/** The value in words: "52,113,000 shares", "ADS ratio 2", "$890,000,000 cash, quarterly burn $314,678,000"; a
 *  stored investment part adds "(of which short-term investments $X)" after the cash (none recorded: no split). */
export function valueWords(
  factType: string,
  v: Valued,
  currency?: string | null,
): string {
  if (factType === "shares_outstanding") {
    if (v.shares == null) return "no share count";
    let out = `${fmtInt(v.shares)} shares`;
    if (v.ads_ratio_status === "known" && v.ads_ratio != null) {
      out += `, ADS ratio ${v.ads_ratio}`;
      if (v.ads_ratio_changes_on) out += ` (changes on ${v.ads_ratio_changes_on})`;
    } else if (v.ads_ratio_status === "unread") out += ", ADS ratio unread";
    else if (v.ads_ratio_status === "terminated")
      out += `, ADR program ended${v.ads_ratio_changes_on ? ` on ${v.ads_ratio_changes_on}` : ""}`;
    return out;
  }
  const parts: string[] = [];
  if (v.cash_usd != null) {
    const split =
      v.investments_usd != null ? ` (of which short-term investments ${fmtMoney(v.investments_usd, currency)})` : "";
    parts.push(`${fmtMoney(v.cash_usd, currency)} cash${split}`);
  }
  if (v.quarterly_burn_usd != null) {
    parts.push(
      `quarterly burn ${fmtMoney(v.quarterly_burn_usd, currency)}${v.quarterly_burn_usd <= 0 ? " (cash-generative)" : ""}`,
    );
  }
  return parts.length ? parts.join(", ") : "no cash or burn value";
}

/** The source an annual foreign filer's cover count carries (a 20-F or 40-F; the machine applies one whose only
 *  flags are the annual ones, up to 400 days old). */
export const ANNUAL_COVER_SOURCE = "annual-cover";

/** An annual count's words: "annual figure from the 20-F or 40-F cover, as of 2025-12-31". A cover is dated at
 *  the fiscal year end, so the value can be most of a year old; this says so plainly (quiet, never a badge).
 *  `null` for any other source. */
export function annualWords(source: string | null | undefined, validFrom: string): string | null {
  return source === ANNUAL_COVER_SOURCE
    ? `annual figure from the 20-F or 40-F cover, as of ${day(validFrom)}`
    : null;
}

/** Why a value is missing, in words (the Q7 table). `null` reason reads as not extracted. */
const NO_VALUE_WORDS: Record<string, string> = {
  "not-extracted": "No value yet: not extracted",
  "no-annual-filing": "No value yet: no 10-K, 10-Q, 20-F or 40-F on EDGAR",
  "cover-not-located": "No value yet: the cover count could not be read",
  "no-candidate": "No value yet: the latest filing gave no value of this kind",
  dismissed: "No value yet: you dismissed the last candidate",
  "cash-generative": "Runway does not apply: the company is cash-generative",
  "financials-in-exhibit": "No value yet: the statements were in an exhibit we did not read",
  "exhibit-ambiguous": "No value yet: the statements were in more than one exhibit",
  "statements-not-located": "No value yet: the statements were not found",
  "not-shown": "No value shown, though a decision stands. Report this.",
};

export interface StatusWords {
  /** The status line's first words. */
  label: string;
  /** True only where the steward owes a decision or something is wrong. */
  loud: boolean;
}

/** The status line of a value: its state in words. Loud: awaiting the steward, and the defensive not-shown. */
export function statusWords(v: Pick<PlatformValueOut, "state" | "ratifier" | "reason">): StatusWords {
  switch (v.state) {
    case "awaiting_steward":
      return { label: "Awaiting you", loud: true };
    case "from_filing":
      return { label: "From the filing", loud: false };
    case "verified":
      return {
        label: v.ratifier === "carried" ? "Verified (carried over from V1)" : "Verified",
        loud: false,
      };
    default: {
      const reason = v.reason ?? "not-extracted";
      return {
        label: NO_VALUE_WORDS[reason] ?? `No value yet: ${reason}`,
        loud: reason === "not-shown",
      };
    }
  }
}

/** Who set a stored value: the machine, a V1 carry-over, or a steward's email. */
export function whoWords(ratifiedBy: string | null | undefined): string {
  if (!ratifiedBy || ratifiedBy === "auto") return "applied by the machine";
  if (ratifiedBy === "operator") return "marked operator before V2";
  return `by ${ratifiedBy}`;
}

/** "applied by the machine on 2026-08-04" / "by steward@x on 2026-11-14" / "marked operator before V2". */
export function setWords(ratifiedBy: string | null | undefined, recordedAt: string): string {
  if (ratifiedBy === "operator") return "marked operator before V2";
  return `${whoWords(ratifiedBy)} on ${day(recordedAt)}`;
}

/** An instant as SEC's clock reads it: "2026-11-09 23:59 ET" (Eastern time, 24-hour). */
export function etWhen(instant: string): string {
  const d = new Date(instant);
  if (Number.isNaN(d.getTime())) return instant;
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "America/New_York",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(d);
  const get = (t: string) => parts.find((p) => p.type === t)?.value ?? "";
  return `${get("year")}-${get("month")}-${get("day")} ${get("hour")}:${get("minute")} ET`;
}

/** The filing a share count was found in, as the Fix form shows it beside the as-of date: "accepted 2026-11-09 23:59
 *  ET · 0001868275-26-000119", or null when no filing on file states the count on its date. */
export function filingWords(
  accession: string | null | undefined,
  accepted: string | null | undefined,
): string | null {
  if (!accepted) return null;
  return `accepted ${etWhen(accepted)}${accession ? ` · ${accession}` : ""}`;
}

export const FILING_NOT_ON_FILE_WORDS =
  "not on file: the value counts from when you save it, unless a filing on file states this count on this date";

/** When a stored SHARE COUNT counts from on history views (S13, invariant #1): its filing's acceptance, or the save.
 *  Cash and burn always counts from the save, so it says nothing (a line true of every row is noise). */
export function countsFromWords(
  factType: string,
  x: Pick<PlatformAppliedValueOut, "filing_accession" | "filing_accepted">,
): string | null {
  if (factType !== "shares_outstanding") return null;
  if (x.filing_accepted) {
    return `counts from ${etWhen(x.filing_accepted)}${x.filing_accession ? ` (filing ${x.filing_accession})` : ""}`;
  }
  return "counts from when it was saved (no filing on file states this count on this date)";
}

/** The flag that says a clean value was held back because the company is pinned. */
export const PINNED_FLAG = "pinned";
export const PINNED_HELD_WORDS =
  "Held because you pinned this company: a clean value from the filing";

// ---------------------------------------------------------------------------------------------------------------
// Who pinned a value, when and why: the company read's newest pin event (`pin`).
export type PlatformPinEvent = NonNullable<PlatformValueOut["pin"]>;

export function pinEventOf(v: PlatformValueOut): PlatformPinEvent | null {
  const pin = v.pin;
  return pin && pin.action === "pin" ? pin : null;
}

/** "by steward@x on 2026-11-12: restated twice" */
export function pinWords(p: PlatformPinEvent): string {
  return `by ${p.decided_by} on ${day(p.recorded_at)}${p.note?.trim() ? `: ${p.note.trim()}` : ""}`;
}
// ---------------------------------------------------------------------------------------------------------------

/** A standing decision is one no later undo names, and an undo itself never stands as something to undo. */
export const isStanding = (d: PlatformDecisionOut): boolean => d.action !== "undo" && !d.undone;

/** The undo that undid `d` (the one whose `revokes` names it), if the list carries it. */
export function undoOf(d: PlatformDecisionOut, all: PlatformDecisionOut[]): PlatformDecisionOut | undefined {
  return all.find((x) => x.action === "undo" && x.revokes === d.id);
}

const ACTION_PAST: Record<string, string> = {
  approve: "Approved",
  correct: "Fixed", // the action key stays `correct` (the wire); the page calls it Fix (S15)
  dismiss: "Dismissed",
  undo: "Undid",
};

// The steward's note on an Approve or a Fix (and on an audit finding's close): required, at least
// LIMITS.decisionNoteMin characters, so a later reader can check why the value was chosen. The server refuses a
// shorter one with its own sentence.
export const DECISION_NOTE_HELP =
  "The filing and the sentence that decides it, and the second source. No card names.";
export const NO_NOTE_WORDS = "no note recorded";

/** Whether a typed decision note is long enough to send (the server's floor, after the trim). */
export const noteReady = (text: string): boolean => text.trim().length >= LIMITS.decisionNoteMin;

/** "Approved by steward@x on 2026-11-14" (+ ": reason"). An approve or fix made before the note was required says
 *  "no note recorded": nothing is invented for it. */
export function decisionWords(d: PlatformDecisionOut): string {
  const note = decisionNote(d);
  return note ? `${decisionHead(d)}: ${note}` : decisionHead(d);
}

/** "Approved by steward@x on 2026-11-14": who decided what, and when, without the note. */
export function decisionHead(d: PlatformDecisionOut): string {
  const what = d.action === "undo" ? "Undid a decision" : (ACTION_PAST[d.action] ?? d.action);
  return `${what} by ${d.decided_by} on ${day(d.recorded_at)}`;
}

/** The decision's note as the steward wrote it, "no note recorded" for an approve or fix made without one, else
 *  null (a dismiss always has its reason; an undo's is optional). */
export function decisionNote(d: PlatformDecisionOut): string | null {
  if (d.reason?.trim()) return d.reason.trim();
  return d.action === "approve" || d.action === "correct" ? NO_NOTE_WORDS : null;
}

export const lowerFirst = (s: string): string => s.charAt(0).toLowerCase() + s.slice(1);

export const UNDO_OF_UNDO_WORDS = "An undo cannot be undone. Make the decision again instead.";

/** A candidate is open when no decision closes it. */
export const isOpen = (c: PlatformCandidateOut): boolean => c.decision == null;

/** Whether a candidate carries a complete value to approve: a share count, or both a cash and a quarterly burn (the
 *  server's own rule: approve refuses a candidate missing one, 422 `no_value`). Steward W1: a multi-class share count
 *  whose class economics the filing does not state arrives with no value (rule zero). */
export function offersValue(c: PlatformCandidateOut): boolean {
  if (c.fact_type === "shares_outstanding") return c.shares != null;
  return c.cash_usd != null && c.quarterly_burn_usd != null;
}

export const NO_VALUE_OFFERED_WORDS = "No value offered: enter one with Fix…";

/** The flags that hold a share count for its basis (`platform_values.basis.BASIS_HOLDS`): the server refuses its
 *  Approve, 422 `no_basis`, whatever its filing acceptance; a Fix that sets the count basis is the way through. */
const BASIS_HOLDS = new Set(["count-basis-unread", "count-basis-open"]);

export const BASIS_NOT_SETTLED_WORDS = "Share basis not settled: set the count basis with Fix…";

/** Why a candidate cannot be approved as it stands, in the page's words, else null (it can be). */
export function approveRefusal(c: PlatformCandidateOut): string | null {
  if (!offersValue(c)) return NO_VALUE_OFFERED_WORDS;
  if (c.fact_type === "shares_outstanding" && (c.flags ?? []).some((f) => BASIS_HOLDS.has(f))) {
    return BASIS_NOT_SETTLED_WORDS;
  }
  return null;
}

/** The candidate in the extractor's shape, for the explain route (which explains only a FLAG). `value` is the
 *  share count; the stored candidate's own basis rides as `source` ("extractor" when none was stored). */
export function explainBody(c: PlatformCandidateOut) {
  return {
    fact_type: c.fact_type,
    tier: "flag" as const,
    source: c.source ?? "extractor",
    source_ref: c.source_ref ?? "",
    event_date: c.event_date ?? "",
    note: c.note ?? "",
    value: c.shares ?? null,
    cash_usd: c.cash_usd ?? null,
    quarterly_burn_usd: c.quarterly_burn_usd ?? null,
    statement_currency: c.statement_currency ?? null,
    flags: c.flags ?? [],
    located_passages: c.located_passages ?? [],
    ads_ratio: c.ads_ratio ?? null,
    ads_ratio_status: c.ads_ratio_status ?? null,
  };
}

// ---------------------------------------------------------------------------------------------------------------
// Extract now (W4d) and the recent extraction attempts.

/** The honest note beside the button: what a click reads and what it can change. */
export const EXTRACT_NOTE =
  "Reads this company's latest SEC filings. A clean value from a newer filing replaces the one shown, unless that " +
  "value is pinned; a flagged value waits for you; anything else changes nothing.";

const DECIDED_WORDS: Record<string, string> = {
  approve: "approved",
  correct: "fixed",
  dismiss: "dismissed",
};

/** A repeated reading a standing decision closes: THIS reading is not queued again (another flag may still wait,
 *  so never "nothing awaits"), and the way back is named (WB#1). */
function decidedWords(decided: string): string {
  const done = DECIDED_WORDS[decided] ?? "decided";
  return `you already ${done} this same reading, so it is not queued again; undo that decision to queue it`;
}

/** What the machine writer did with one value type, in words (no closing period: a status line). Shared by the
 *  answer of a click (`outcome`, `written`, `reason`, `decided`: the standing decision that closes the same
 *  reading when nothing was written) and an attempt row (its stored reason only). */
export function machineWords(
  outcome: string,
  written = true,
  reason?: string | null,
  decided?: string | null,
): string {
  if (!written && decided && (outcome === "flagged" || outcome === "pinned")) return decidedWords(decided);
  switch (outcome) {
    case "applied":
      return "a newer value from the filing was applied";
    case "flagged":
      return written ? "a flagged value from the filing now awaits you" : "the same flagged value already awaits you";
    case "pinned":
      return written
        ? "a clean value now awaits you because this value is pinned"
        : "the same held value already awaits you because this value is pinned";
    case "nothing_found":
      return reason ? `the filings gave no value (${reason})` : "the filings gave no value";
    case "already_on_file":
      return "already on file, nothing changed";
    case "older_than_on_file":
      return "the filing is not newer than the value shown, nothing changed";
    case "after_today":
      return "the filing is dated after today, nothing written";
    case "failed":
      return reason ? `failed: ${reason}` : "failed";
    case "skipped":
      return reason ? `skipped: ${reason}` : "skipped";
    default:
      return outcome;
  }
}

/** One value's line after a click: "Share count: a newer value from the filing was applied". */
export function extractLine(factType: PlatformFactType, v: PlatformExtractValueOut): string {
  return `${FACT_TITLE[factType]}: ${machineWords(v.outcome, v.written ?? true, v.reason, v.decided_action)}`;
}

const RUN_KIND_WORDS: Record<string, string> = {
  nightly: "nightly run",
  onboarding: "onboarding",
  backfill: "backfill",
  steward: "Extract now",
  get_data: "get-data",
};

/** One attempt row for ONE value type: "2026-11-15 · nightly run · failed: SEC timed out". The server's error
 *  line is shown as given. */
export function attemptWords(a: PlatformExtractionAttemptOut, factType: PlatformFactType): string {
  const head = `${day(a.recorded_at)} · ${RUN_KIND_WORDS[a.run_kind] ?? a.run_kind}`;
  let what: string;
  if (a.status === "error") what = `failed: ${a.error ?? "no reason recorded"}`;
  else if (a.status === "busy") what = "busy: another writer held the company, nothing written";
  else if (a.status === "skipped") what = `skipped: ${a.detail ?? "nothing could be read"}`;
  else {
    const reason = factType === "shares_outstanding" ? a.shares_reason : a.cash_reason;
    what = reason ? machineWords(reason) : "no outcome recorded";
  }
  return `${head} · ${what}`;
}

/** A cash-and-burn value's year-to-date pace in words (V2 extractor correctness PR 3), from the steward read's
 *  `pace` (the stored pace, 0209), in the value's own currency (`currency`, through `fmtMoney`): "year-to-date pace:
 *  quarterly burn $69,943,025 (2.2 months of runway)",
 *  or "year-to-date pace: cash-generative, $1,524,448,759 a quarter". `null` when the value carries no pace. The
 *  caveat sentence is the pace's own `caveat` (shown quietly, only when set). */
export function paceWords(
  pace: PlatformAppliedValueOut["pace"] | undefined,
  currency?: string | null,
): string | null {
  if (!pace) return null;
  const q = pace.ytd_quarterly_burn_usd;
  if (q <= 0) return `year-to-date pace: cash-generative, ${fmtMoney(-q, currency)} a quarter`;
  const months = pace.ytd_runway_months != null ? ` (${pace.ytd_runway_months} months of runway)` : "";
  return `year-to-date pace: quarterly burn ${fmtMoney(q, currency)}${months}`;
}

// ---------------------------------------------------------------------------------------------------------------
// Flags from users (W5f). Everything a user wrote (email, note) and the steward's outcome note are returned to the
// screen as plain strings and rendered as text nodes only.

export const FLAGS_HEADING = "Flags from users";
export const KEPT_NOTE_HINT = "The user reads this note.";
export const KEPT_NOTE_REQUIRED = "Closing a flag as kept needs a note for the user.";
export const FIXED_NEEDS_CORRECTION =
  "No fix since this flag was raised: fix the value first, then close the flag as fixed, or close it as kept.";
export const LINKED_UNDONE_WORDS = "linked fix since undone";

/** The queue row's mark: a count only, never whose or what note. */
export function flagCountWords(n: number): string {
  return n === 1 ? "1 flag from a user" : `${n} flags from users`;
}

// Audit findings (0228): what the share-count audit raised, filed under the steward who ran it. No user reads one,
// so none of a user flag's words ("from", "the user reads this note") apply.
export const FINDINGS_HEADING = "Audit findings";
export const FINDING_KEPT_NOTE_HINT =
  "The next audit shows this note and does not raise this value again unless the value or a finding changes.";
export const FINDING_KEPT_NOTE_REQUIRED = `Closing a finding needs a note for the record of at least ${LIMITS.decisionNoteMin} characters.`;
export const FINDING_FIXED_NEEDS_CORRECTION =
  "No fix since this finding was raised: fix the value first, then close the finding as fixed, or close it as kept.";

/** A queue or coverage row's mark for audit findings: a count only. */
export function findingCountWords(n: number): string {
  return n === 1 ? "1 audit finding" : `${n} audit findings`;
}

export type FlagOrigin = "user" | "audit";

/** The words of the flag blocks on the company page, per origin: a user's flag, or an audit finding. */
export interface OriginWords {
  heading: string;
  keptHint: string;
  keptRequired: string;
  fixedNeedsCorrection: string;
  noteLabelKept: string;
  noteLabelFixed: string;
  currentWhen: string;
  noteLead: string;
  historyNoteLead: string;
  outcomeNoteLead: string;
  closedNoun: string;
}

export const ORIGIN_WORDS: Record<FlagOrigin, OriginWords> = {
  user: {
    heading: FLAGS_HEADING,
    keptHint: KEPT_NOTE_HINT,
    keptRequired: KEPT_NOTE_REQUIRED,
    fixedNeedsCorrection: FIXED_NEEDS_CORRECTION,
    noteLabelKept: "Note to the user (required)",
    noteLabelFixed: "Note to the user (optional)",
    currentWhen: "Current when flagged",
    noteLead: "Note: ",
    historyNoteLead: "Flag note: ",
    outcomeNoteLead: "Note to the user: ",
    closedNoun: "closed flags",
  },
  audit: {
    heading: FINDINGS_HEADING,
    keptHint: FINDING_KEPT_NOTE_HINT,
    keptRequired: FINDING_KEPT_NOTE_REQUIRED,
    fixedNeedsCorrection: FINDING_FIXED_NEEDS_CORRECTION,
    noteLabelKept: "Note for the record (required)",
    noteLabelFixed: "Note for the record (required)",
    currentWhen: "Current when raised",
    noteLead: "Findings: ",
    historyNoteLead: "Findings: ",
    outcomeNoteLead: "Steward's note: ",
    closedNoun: "closed findings",
  },
};

/** The decision a "fixed" close of THIS flag names, from the value's decisions (newest first): the newest STANDING
 *  approve or fix (action `correct`) made for the flag, recorded at or after the ORIGINAL flag was raised
 *  (`first_opened_at`, the root of its reopen chain: a reopen is the same report) and not the decision of the value
 *  the flag saw (that value cannot be its own fix). The server's rule (`platform_values.flags`), so "Close as fixed"
 *  is never offered and then refused. None: the flag is closed as kept. */
export function fixingDecision(
  decisions: PlatformDecisionOut[],
  flag: Pick<PlatformUserFlagOut, "first_opened_at" | "seen_value">,
): PlatformDecisionOut | undefined {
  const opened = Date.parse(flag.first_opened_at);
  const seen = flag.seen_value?.id ?? null;
  return decisions.find(
    (d) =>
      (d.action === "approve" || d.action === "correct") &&
      !d.undone &&
      Date.parse(d.recorded_at) >= opened &&
      (seen === null || d.fact_id !== seen),
  );
}

/** What was current when the user flagged, in the page's own words: the stored value (with its filing date), a share
 *  count the steward had withheld from users (the count on file, labeled), the candidate that was awaiting the
 *  steward, or no value yet. */
export function seenWords(f: PlatformUserFlagOut): string {
  if (f.current_when_flagged === "withheld" && f.seen_value) {
    const v = f.seen_value;
    return `withheld from users, so the user saw no count (on file: ${valueWords(f.value_type, v, storedCurrency(v))}, dated ${day(v.valid_from)})`;
  }
  if (f.current_when_flagged === "value" && f.seen_value) {
    const v = f.seen_value;
    return (
      `${valueWords(f.value_type, v, storedCurrency(v))}, dated ${day(v.valid_from)}` +
      (v.set_aside ? " (since undone)" : "")
    );
  }
  if (f.current_when_flagged === "awaiting" && f.seen_candidate) {
    const c = f.seen_candidate;
    return (
      `awaiting you, ${valueWords(f.value_type, c, labelCurrency(c.statement_currency, c.flags))}` +
      (c.event_date ? `, dated ${c.event_date}` : "")
    );
  }
  if (f.current_when_flagged === "none") return "no value yet";
  return "no longer on file";
}

/** A closed flag's first words: "Closed as kept by steward@x on 2026-11-15" / "Withdrawn by the user on ...". */
export function closedWords(f: PlatformUserFlagOut): string {
  const when = day(f.closed_at);
  if (f.outcome === "withdrawn") return `Withdrawn by the user on ${when}`;
  const what = f.outcome === "fixed" || f.outcome === "kept" ? `Closed as ${f.outcome}` : "Closed";
  return `${what} by ${f.closed_by ?? "the steward"} on ${when}`;
}

/** Why a company's market cap is unknown, as the steward reads it (the server's `Gap` key): a short phrase for the
 *  queue's size cell. `market_cap.py` names every key (`unreadable`: the company page's read failed); an unexpected
 *  one prints as itself, never hidden. */
const CAP_GAP_WORDS: Record<string, string> = {
  flagged: "prices or a split held",
  no_price: "no close in the last 14 days",
  no_shares: "no share count",
  withheld: "share count withheld (Stale companies tab)",
  ads_unread: "ADS ratio not read",
  basis_unsettled: "share basis not settled",
  no_cap: "count or close not positive",
  unreadable: "could not be read",
};

/** The gaps where an input is missing (or the read failed): the cap is UNKNOWN. Every other gap means the platform
 *  has the inputs and holds the number back: WITHHELD. */
const CAP_UNKNOWN_GAPS = new Set(["no_price", "no_shares", "unreadable"]);

/** A blank market cap in words: `lead` ("Market cap withheld" when the platform holds the number back, "Market cap
 *  unknown" when an input is missing), `short` the phrase, `full` the phrase and the specific reason the cap rule
 *  gave (`cap_note`), when there is one. Null when nothing says why (known, or not computed). */
export function capUnknownWords(
  gap: string | null | undefined,
  note: string | null | undefined,
): { lead: string; short: string; full: string } | null {
  if (!gap) return null;
  const short = CAP_GAP_WORDS[gap] ?? gap;
  const lead = CAP_UNKNOWN_GAPS.has(gap) ? "Market cap unknown" : "Market cap withheld";
  return { lead, short, full: note ? `${short}: ${note}` : short };
}
