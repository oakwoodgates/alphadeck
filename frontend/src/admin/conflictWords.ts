// The Company list conflicts card in PLAIN ENGLISH (S28): what each unapplied change was, who holds the ticker, and
// what its reading means for the steward. Pure words over the status read's `master_refresh.conflicts`
// (backend: app/company_list_conflicts.py) — never a different decision, only how it is explained. A reading is a
// label from exact identifiers, never a verdict.
import type {
  AdminConflictAckOut,
  AdminConflictHolderOut,
  AdminMasterConflictOut,
  AdminTickerChangeOut,
} from "../api/hooks";

/** The chip over each row, per reading. */
export const READING_LABEL: Record<string, string> = {
  possible_successor: "possible successor",
  holder_renamed_away: "holder renamed away",
  listed_twice: "listed twice",
  held_by_basket_row: "held by a basket row",
  held_by_delisted_row: "held by a delisted row",
  held: "held",
};

export const readingLabel = (c: AdminMasterConflictOut) => READING_LABEL[c.reading ?? "held"] ?? c.reading;

const cards = (n: number | undefined) => (n ? `, a member of ${n} card${n === 1 ? "" : "s"}` : "");

/** "CIK 0001990036 (Example Therapeutics), a member of 1 card" — or SEC's file when no row of ours holds it. */
export function holderText(h: AdminConflictHolderOut): string {
  if (!h.security_id) return `CIK ${h.cik ?? "none"} in SEC's file`;
  return `CIK ${h.cik ?? "none"}${h.name ? ` (${h.name})` : ""}${cards(h.cards)}`;
}

/** What the refresh left undone, with the company it was for: "IXPH → SXPN — CIK … not renamed". */
export function changeText(c: AdminMasterConflictOut): { head: string; what: string } {
  const who = `CIK ${c.cik}${c.name ? ` (${c.name})` : ""}`;
  switch (c.kind) {
    case "rename":
      return { head: `${c.old_ticker ?? "?"} → ${c.ticker}`, what: `${who} not renamed` };
    case "new_company":
      return { head: c.ticker, what: `new company ${who} not added` };
    case "new_primary":
      return { head: c.ticker, what: `new primary line on ${who} not added` };
    default:
      return { head: c.ticker, what: `new line on ${who} not added` };
  }
}

/** "seen on 3 refreshes since 2026-11-14" / "new 2026-11-28"; nothing for a run written before the counts. */
export function seenText(c: AdminMasterConflictOut): string | null {
  if (!c.refreshes_seen || !c.first_seen) return null;
  return c.refreshes_seen === 1 ? `new ${c.first_seen}` : `seen on ${c.refreshes_seen} refreshes since ${c.first_seen}`;
}

/** What settles the row, honestly: the successor Adopt where the scan names this CIK, else what happens next. */
export function nextText(c: AdminMasterConflictOut): string {
  const s = c.successor;
  switch (c.reading) {
    case "possible_successor":
      return s?.state === "adopted"
        ? `CIK ${c.cik} is adopted for ${s.holder_ticker ?? "the member"} on Price feed repairs; this conflict clears at the next refresh`
        : `the nightly successor scan recommends CIK ${c.cik} for ${s?.holder_ticker ?? "the member"}: Adopt it on Price feed repairs › Successor CIK (with its exact Undo there); this conflict clears at the next refresh`;
    case "holder_renamed_away":
      return "the same refresh renamed the holder off this ticker; it clears at the next refresh";
    case "listed_twice":
      return "SEC's file lists this ticker under both CIKs; the row stays as it is while it does";
    case "held_by_basket_row":
      return "a live card holds the other company's row, and the nightly successor scan does not name this CIK for it; nothing on Admin adds the company yet";
    case "held_by_delisted_row":
      return c.rename_offer
        ? "the holder's CIK is out of SEC's file and the refresh never touches such a row, so this repeats every week: Apply rename gives our row the ticker too (exact Undo), or Acknowledge keeps it as it is"
        : "the holder's CIK is out of SEC's file and the refresh never touches such a row, so this repeats every week; no rename is offered while a check fails (the holder's tape is live, or a row moved since), so Acknowledge keeps it as it is";
    default:
      return "kept as it is; Acknowledge marks it seen";
  }
}

/** One holder's evidence: what SEC's file said of its CIK on that run, and the row now. */
export function holderEvidence(h: AdminConflictHolderOut, ticker: string): string {
  const file =
    h.listed_in_file == null
      ? "SEC's file not recorded on that run"
      : h.listed_in_file
        ? `in SEC's file${h.lists_ticker ? `, which lists ${ticker} under it too` : ""}`
        : "out of SEC's file";
  if (!h.security_id) return `CIK ${h.cik ?? "none"}: ${file}`;
  const now =
    h.current_ticker != null ? `row now ${h.current_ticker} on CIK ${h.current_cik ?? "none"}` : "row not found now";
  return `CIK ${h.cik ?? "none"}: ${file} · ${now} · last bar ${h.last_bar ?? "never"}`;
}

const day = (iso: string) => iso.slice(0, 10);

/** "acknowledged by steward@x on 2026-12-01: “reason” (the company list is unchanged)": a flag, never a write. */
export function ackText(a: AdminConflictAckOut): string {
  return `acknowledged by ${a.actor} on ${day(a.created_at)}: “${a.reason}” (the company list is unchanged)`;
}

/** "IXPH → SXPN on CIK … renamed by steward@x on 2026-12-01 (price feed pinned to IXPH)". */
export function renamedText(r: AdminTickerChangeOut): string {
  const pin = r.pinned ? ` (price feed pinned to ${r.old_ticker})` : "";
  const now = r.current_ticker && r.current_ticker !== r.new_ticker ? `; the row is now ${r.current_ticker}` : "";
  return `${r.old_ticker} → ${r.new_ticker} on CIK ${r.cik ?? "?"} renamed by ${r.actor} on ${day(r.created_at)}${pin}${now}`;
}

/** The confirm step's exact words: what the rename writes and what it leaves alone (invariant 10). */
export function renameConfirmText(c: AdminMasterConflictOut): string {
  const holders = (c.holders ?? []).map((h) => `CIK ${h.cik ?? "none"}`).join(", ") || "the holder";
  const pin = c.last_bar
    ? ` If it has no price symbol, its stored bars stay on ${c.old_ticker}: the price feed is pinned to ${c.old_ticker} until the nightly probe verifies ${c.ticker}.`
    : ` It has no stored bars, so it prices under ${c.ticker} from the next pass.`;
  return (
    `Renames our row for CIK ${c.cik} from ${c.old_ticker} to ${c.ticker}, with the name and exchange from SEC's file.` +
    ` The row of ${holders} is not touched and keeps ${c.ticker} too; a lookup of ${c.ticker} answers our row.` +
    pin +
    " Undo restores every value exactly."
  );
}
