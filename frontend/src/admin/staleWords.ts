// The words of the Stale companies tab (docs/STALE_COMPANIES.md). Pure: no request, no clock.
import type { StaleCompanyOut, StaleRowOut } from "../api/hooks";

export type StaleReason = "deregistered" | "delisted" | "wound_down" | "succeeded" | "late_filer" | "rare_reporter";
export type StaleAction = "reason" | "keep" | "withhold" | "successor";

export const PERMANENT_REASONS: readonly StaleReason[] = ["deregistered", "delisted", "wound_down", "succeeded"];
export const TEMPORARY_REASONS: readonly StaleReason[] = ["late_filer", "rare_reporter"];

export const REASON_WORDS: Record<StaleReason, string> = {
  deregistered: "deregistered (Form 15 or 15F)",
  delisted: "delisted (Form 25)",
  wound_down: "wound down or bankrupt",
  succeeded: "replaced by a successor",
  late_filer: "late filer",
  rare_reporter: "reports counts rarely",
};

export const ACTION_WORDS: Record<StaleAction, string> = {
  reason: "Record the reason",
  keep: "Keep as final",
  withhold: "Withhold",
  successor: "Point to successor",
};

/** What each decision does, said before the steward confirms it. */
export const ACTION_HINT: Record<StaleAction, string> = {
  reason:
    "Records the reason only. A permanent one lists the company under To decide; a temporary one labels it in the share-count queue.",
  keep: "The count stays shown and the company leaves the share-count queue.",
  withhold:
    "Users see no count and no market cap from it: the values block, the Workbench, the dashboards and Build Studio leave both blank, and the share-count queue no longer lists it. A view of a past date is unchanged, and so is Track Record's market-cap tier at a past arm date. Admin still shows it, labeled Withheld.",
  successor: "Records that the line was replaced and names the successor. Prices, cards and facts stay where they are.",
};

export const NOTE_MAX = 2000;

export function reasonWords(r: string | null | undefined): string {
  return r && r in REASON_WORDS ? REASON_WORDS[r as StaleReason] : (r ?? "no reason");
}

export function isPermanent(r: string | null | undefined): boolean {
  return !!r && (PERMANENT_REASONS as readonly string[]).includes(r);
}

const fmtInt = (n: number) => Math.round(n).toLocaleString("en-US");

/** The count line: "12,000,000 shares as of 2024-03-31, 700 days old" (or "no current SEC count"). */
export function countWords(c: StaleCompanyOut): string {
  if (c.no_count || c.shares == null || !c.shares_date) return "no current SEC count";
  const age = c.age_days != null ? `, ${c.age_days} days old` : "";
  return `${fmtInt(c.shares)} shares as of ${c.shares_date}${age}${c.withheld ? " (withheld: not shown)" : ""}`;
}

/** The cash line: the cash figure's date and age, or none on file. */
export function cashWords(c: StaleCompanyOut): string {
  if (!c.cash_date) return "no cash figure on file";
  return `cash figure dated ${c.cash_date}${c.cash_age_days != null ? `, ${c.cash_age_days} days old` : ""}`;
}

/** The successor as recorded: its ticker and CIK, and whether the master matched it exactly. */
export function successorWords(r: StaleRowOut): string {
  const named = [r.successor_ticker, r.successor_cik ? `CIK ${r.successor_cik}` : null].filter(Boolean).join(", ");
  return `${named || "a successor"}${r.successor_security_id ? "" : " (not matched in the company list)"}`;
}

/** One stale-company row in words: "Kept as final: deregistered (Form 15 or 15F). <note> — by, day". */
export function rowWords(r: StaleRowOut): string {
  const head: Record<string, string> = {
    reason: "Reason recorded",
    keep: "Kept as final",
    withhold: "Withheld",
    successor: "Pointed to a successor",
    reopen: "Reopened",
  };
  const parts = [head[r.action] ?? r.action];
  if (r.reason) parts[0] += `: ${reasonWords(r.reason)}`;
  if (r.action === "successor") parts.push(successorWords(r));
  if (r.note) parts.push(r.note);
  return `${parts.join(". ")} (${r.decided_by}, ${r.recorded_at.slice(0, 10)})`;
}

/** What Reopen does, said before the steward confirms it: the row before the standing one stands again. */
export function reopenWords(c: StaleCompanyOut): string {
  const label = c.ticker ?? c.security_id;
  const history = c.history ?? [];
  const reopened = new Set(history.filter((r) => r.action === "reopen").map((r) => r.revokes));
  // the row that stands again: the next older row that is not a reopen, was not reopened and was made on the same count
  const idx = history.findIndex((r) => r.id === c.standing?.id);
  const prior = history
    .slice(idx + 1)
    .find((r) => r.action !== "reopen" && !reopened.has(r.id) && r.count_valid_from === c.standing?.count_valid_from);
  const before = prior?.action === "reason" ? ` The reason recorded before it (${reasonWords(prior.reason)}) stands again.` : "";
  const back = c.withheld ? " The values block shows the count to users again." : "";
  if (c.standing?.action === "reason") {
    return `Reopen ${label}: the recorded reason (${reasonWords(c.standing.reason)}) is withdrawn.${before}`;
  }
  return `Reopen ${label}: the decision is withdrawn and the company returns to the share-count queue.${before}${back}`;
}

/** Can a decision be sent? A permanent reason and a note for keep / withhold / successor; a ticker or CIK for
 *  successor. */
export function draftReady(d: { action: StaleAction; reason: string; note: string; ticker: string; cik: string }): boolean {
  if (!d.reason) return false;
  if (d.note.trim().length > NOTE_MAX) return false;
  if (d.action === "reason") return true;
  if (!isPermanent(d.reason) || !d.note.trim()) return false;
  if (d.action === "successor") return d.reason === "succeeded" && !!(d.ticker.trim() || d.cik.trim());
  return true;
}
