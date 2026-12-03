import type { DataFlagOut, DataFlagsResponse, MemberDataFlagsOut } from "../api/hooks";

/** The shared "is this real?" data flag (split plan S3) on the FE — pure helpers over the wire
 *  (`GET /theses/{id}/data-flags`, `GET /data-flags`). A flag is computed on read server-side and is
 *  display-only: it grays (in doubt) or blanks (known wrong) ONLY the cells it names, the row carries a
 *  quiet mark only when some cell is reached (WB#3), and nothing here can reach the call (#4/#7). */

export type FlagLevel = "in_doubt" | "known_wrong";

/** One cell's flag state: the worst level among the flags that reach it, and every such flag's reason. */
export interface CellFlag {
  level: FlagLevel;
  reason: string;
}

/** The Cockpit cell keys a flag can name (the server's `domain/data_flags.py` vocabulary). */
export const CELL_LABEL: Record<string, string> = {
  sma: "SMA",
  ret_1d: "1d",
  ret_7d: "7d",
  ret_30d: "30d",
  ret_90d: "90d",
  ret_1y: "1Y",
  path: "Path",
  rvol8: "RVOL 8D",
  rvol20: "RVOL 20D",
  ins_30d: "Ins 30d",
  ins_90d: "Ins 90d",
  mktcap: "Mkt cap",
};

export const LEVEL_WORD: Record<FlagLevel, string> = {
  in_doubt: "in doubt",
  known_wrong: "known wrong",
};

/** security_id → the member's flags (a member absent from the map has none). */
export function flagsBySid(
  resp: DataFlagsResponse | null | undefined,
): Map<string, MemberDataFlagsOut> {
  return new Map((resp?.members ?? []).map((m) => [m.security_id, m]));
}

function oneLine(f: DataFlagOut): string {
  return f.reason;
}

/** The flag state of ONE cell on a row: null when no flag reaches it. Known wrong beats in doubt (the
 *  number is then not shown at all); the hover carries every reaching flag's reason. */
export function cellFlag(
  member: MemberDataFlagsOut | null | undefined,
  cell: string,
  /** flag kinds to leave out of this read (a derived cell that a kind does not make wrong — see `DERIVED_CELL_SKIPS`) */
  skipKinds: readonly string[] = [],
): CellFlag | null {
  const hits = (member?.flags ?? []).filter(
    (f) => (f.columns ?? []).includes(cell) && !skipKinds.includes(f.kind),
  );
  if (hits.length === 0) return null;
  const level: FlagLevel = hits.some((f) => f.level === "known_wrong") ? "known_wrong" : "in_doubt";
  return { level, reason: hits.map(oneLine).join("\n") };
}

/** Cells the Cockpit draws that the server's flag vocabulary does not name (`domain/data_flags.py`'s
 *  `CELLS_BY_GROUP`; widening it moves the engine fingerprint, so these ride the frontend instead). Each takes
 *  the flag state of the NAMED cells whose bar window contains its own, so a flag that could reach the number
 *  never leaves it ungrayed — and none can be flagged unless a named cell on the row is, so the row mark stays
 *  truthful. Conservative by construction, with one named limit:
 *    off52w — the 52-week closing high reads every bar within 380 calendar days (~262 bars). `ret_1y` covers
 *             252, so a step in the oldest ~10 bars reaches this cell and no proxy; the long-run fix is to
 *             name the cell server-side.
 *    adv    — the 20-bar mean of close × volume: a price flag (`ret_30d`'s 30 bars) and a volume flag
 *             (`rvol20`'s 20) both reach it.
 *    tapeShort — the Tape marks that read a short window: a coil (60 bars + its 50d line) and RS at a 13-week
 *             high (~65 bars), both inside `ret_90d`'s 90.
 *    tapeLong — a golden / death cross, which reads back through the 200d line from the cross date: inside
 *             `ret_1y`'s 252 for a cross within the Tape's 30-day recency.
 *    last   — the newest close: the one bar `ret_1d`'s window also reads. */
export const DERIVED_CELL_REACH = {
  off52w: ["ret_1y"],
  adv: ["ret_30d", "rvol20"],
  tapeShort: ["ret_90d"],
  tapeLong: ["ret_1y"],
  last: ["ret_1d"],
} as const;

export type DerivedCell = keyof typeof DERIVED_CELL_REACH;

/** Flag kinds a derived cell does NOT inherit. A stopped price feed makes every RETURN wrong (the tape ended
 *  before the window did), but the newest close is still the last real print — that is exactly what a "last
 *  known price" is for, so it is shown with its date (see `stoppedFeedReason`), not blanked. */
export const DERIVED_CELL_SKIPS: Partial<Record<DerivedCell, readonly string[]>> = {
  last: ["price_feed_stopped"],
};

/** The flag state of a derived cell: the worst level among its proxy cells' flags (known wrong beats in
 *  doubt), every distinct reason on the hover. Null when no proxy cell is flagged. */
export function derivedCellFlag(
  member: MemberDataFlagsOut | null | undefined,
  cell: DerivedCell,
): CellFlag | null {
  const hits = DERIVED_CELL_REACH[cell]
    .map((c) => cellFlag(member, c, DERIVED_CELL_SKIPS[cell]))
    .filter((f): f is CellFlag => f != null);
  if (hits.length === 0) return null;
  const level: FlagLevel = hits.some((h) => h.level === "known_wrong") ? "known_wrong" : "in_doubt";
  return { level, reason: [...new Set(hits.flatMap((h) => h.reason.split("\n")))].join("\n") };
}

/** The reason a name's price feed is flagged stopped (renamed, closed or a gap), or null. The last-close cell
 *  shows its number WITH the bar's date and this reason on hover, rather than blanking it. */
export function stoppedFeedReason(member: MemberDataFlagsOut | null | undefined): string | null {
  return (member?.flags ?? []).find((f) => f.kind === "price_feed_stopped")?.reason ?? null;
}

/** The flags that reach a cell on the row (the ones the row mark speaks for). */
export function rowFlags(member: MemberDataFlagsOut | null | undefined): DataFlagOut[] {
  return (member?.flags ?? []).filter((f) => (f.columns ?? []).length > 0);
}

/** The row mark's level: known wrong when any reaching flag is, else in doubt; null = no mark. */
export function rowLevel(member: MemberDataFlagsOut | null | undefined): FlagLevel | null {
  const fs = rowFlags(member);
  if (fs.length === 0) return null;
  return fs.some((f) => f.level === "known_wrong") ? "known_wrong" : "in_doubt";
}

/** The row mark's hover: one line per reaching flag — its label, level and the cells it touches. */
export function markTitle(member: MemberDataFlagsOut | null | undefined): string {
  return rowFlags(member)
    .map(
      (f) =>
        `${f.label} (${LEVEL_WORD[f.level]}): ${f.reason} — affects ${(f.columns ?? [])
          .map((c) => CELL_LABEL[c] ?? c)
          .join(", ")}`,
    )
    .join("\n");
}

/** A split's price factor in the operator's words: "×16" (reverse), "÷2" (a 2-for-1 forward split). */
export function factorWords(factor: number): string {
  if (!Number.isFinite(factor) || factor <= 0) return "";
  if (factor >= 1) return `×${fmtNum(factor)}`;
  return `÷${fmtNum(1 / factor)}`;
}

function fmtNum(x: number): string {
  return Number.isInteger(x) ? String(x) : String(Math.round(x * 1000) / 1000);
}

// --- the steward's insider history flag (kind `insider_history_mixed`, backend `domain/insider_history_flag.py`) ---
// One SEC filer with several listed stocks (tracking stocks): its insider rows dated before the steward's cutoff
// (`until`) may be another of its stocks' trades. Every reader of that history labels the rows before the cutoff
// and never hides them (WB#2); a row on or after it reads as before (WB#3).

export const INSIDER_HISTORY_KIND = "insider_history_mixed";
/** The short label a row before the cutoff carries (the filings rows' server tag reads the same words). */
export const MIXED_HISTORY_TAG = "may include another security's trade";

/** The cutoff of a member's insider history flag (rows dated before it are in doubt), or null. */
export function insiderHistoryCutoff(
  member: Pick<MemberDataFlagsOut, "flags"> | null | undefined,
): string | null {
  return (member?.flags ?? []).find((f) => f.kind === INSIDER_HISTORY_KIND)?.until ?? null;
}

/** Each flagged member's cutoff by ticker (the call card's trigger rows carry a ticker, not an id). */
export function insiderHistoryByTicker(resp: DataFlagsResponse | null | undefined): Map<string, string> {
  const out = new Map<string, string>();
  for (const m of resp?.members ?? []) {
    const cutoff = insiderHistoryCutoff(m);
    if (cutoff != null && m.ticker) out.set(m.ticker, cutoff);
  }
  return out;
}

/** Is a row dated `d` before the cutoff? (The one rule; an undated row or no cutoff: no.) */
export function beforeCutoff(d: string | null | undefined, cutoff: string | null | undefined): boolean {
  return d != null && cutoff != null && d < cutoff;
}

/** Does a trigger rest on insider history before the cutoff? A Form 4-sourced trigger fired before it. */
export function triggerReadsMixedHistory(
  t: { event_date?: string | null; sources?: readonly { source: string }[] | null },
  cutoff: string | null | undefined,
): boolean {
  return (t.sources ?? []).some((s) => s.source === "form4") && beforeCutoff(t.event_date, cutoff);
}

/** The hover sentence behind the tag. */
export function mixedHistoryTitle(cutoff: string): string {
  return (
    `The steward flagged this company's insider history: rows dated before ${cutoff} may include trades in ` +
    "other securities of the same issuer (one SEC filer, several listed stocks)."
  );
}
