import type { EditionCutNoticeOut, ScoreboardEditionOut } from "../api/hooks";
import { fmtDate } from "../util/format";

// Scoreboard EDITIONS (S4) — pure helpers for the header's quiet label + switcher. Edition 0 is the original
// record: the calls log, what the platform actually said each night. Edition N >= 1 is a stored re-run of
// today's rules from each company's join date, judged on the public clock and frozen at its cut. A re-run has
// no reconstructed or late rows and no ingest history, so the page hides those lines, their
// toggles and the INGEST badge for it (`isRerun`). Copy lives here so it is testable on its own.
//
// A re-run's stored label can run to a paragraph (every repair and rule it was cut for), so the page shows it
// ONCE, on the label line under the switcher: the buttons name the edition and its cut day, the hover leads
// with the label, and the cut notice is built from its own fields. The stored label itself never changes.

type EditionLike = Pick<ScoreboardEditionOut, "number" | "label" | "cut">;

/** Past this many characters a label is long: its line clamps to two lines behind a "show all" toggle. */
export const LONG_LABEL_CHARS = 160;

/** True for a stored re-run edition (N >= 1); the record (0) and an unknown edition read as the record. */
export function isRerun(edition: number | null | undefined): boolean {
  return edition != null && edition >= 1;
}

/** The cut's MARKET day ("Oct 22") — the same calendar the backend's drawer caption dates it on. */
export function cutDay(cut: string | null | undefined): string | null {
  if (!cut) return null;
  const t = Date.parse(cut);
  if (Number.isNaN(t)) return null;
  return new Date(t).toLocaleDateString("en-US", {
    month: "short",
    day: "numeric",
    timeZone: "America/New_York",
  });
}

/** A switcher button: "Edition 0 · the original record" (its label is short) / "Edition 1 · cut Oct 22" (a
 *  re-run's label is on the label line, once). */
export function editionLabel(e: EditionLike): string {
  if (!isRerun(e.number)) return `Edition ${e.number} · ${e.label}`;
  const day = cutDay(e.cut);
  return day ? `Edition ${e.number} · cut ${day}` : `Edition ${e.number}`;
}

/** The served edition's label for the line under the switcher: a re-run's only (Edition 0's is on its button). */
export function editionLabelLine(e: EditionLike | null | undefined): string | null {
  return e && isRerun(e.number) && e.label ? e.label : null;
}

/** True when a label needs the clamp and its "show all" toggle. */
export function isLongLabel(label: string): boolean {
  return label.length > LONG_LABEL_CHARS;
}

/** The cut notice, from its own fields: "Edition 2 was cut Oct 23 · 37 company-nights changed", plus
 *  " · unexplained change" when no declared rule explains it. (The wire's `line` repeats the label; Admin,
 *  Slack and the CLI read that one.) */
export function cutNoticeLine(
  n: Pick<EditionCutNoticeOut, "number" | "published_at" | "n_company_nights_changed" | "unexplained">,
): string {
  const day = cutDay(n.published_at);
  const count = n.n_company_nights_changed ?? 0;
  const changed = `${count} company-night${count === 1 ? "" : "s"} changed`;
  const line = `Edition ${n.number} was cut${day ? ` ${day}` : ""} · ${changed}`;
  return n.unexplained ? `${line} · unexplained change` : line;
}

/** The hover on a switcher button / the label: a re-run's label first, then what the edition IS, its nights,
 *  its join dates. */
export function editionTitle(e: ScoreboardEditionOut): string {
  const nights =
    e.first_night && e.last_night ? `nights ${fmtDate(e.first_night)} – ${fmtDate(e.last_night)}` : "no nights yet";
  if (!isRerun(e.number)) {
    return `the calls log: what the platform actually said each night · ${nights}`;
  }
  const joins =
    e.n_entries != null && e.n_entries_estimated != null
      ? ` · ${e.n_entries_estimated} of ${e.n_entries} join dates estimated`
      : "";
  const causes = e.causes.length ? ` · cut for: ${e.causes.join(", ")}` : "";
  const label = e.label ? `${e.label} · ` : "";
  return (
    `${label}today's rules re-run from each company's join date, judged on the public clock, frozen at its cut` +
    ` · ${nights}${joins}${causes}`
  );
}

/** The quiet line under the switcher for a re-run: its nights and how many join dates are estimates. */
export function editionNote(e: ScoreboardEditionOut | null | undefined): string | null {
  if (!e || !isRerun(e.number)) return null;
  const parts = [] as string[];
  if (e.first_night && e.last_night) parts.push(`nights ${fmtDate(e.first_night)} – ${fmtDate(e.last_night)}`);
  if (e.n_entries != null && e.n_entries_estimated != null && e.n_entries_estimated > 0) {
    parts.push(`${e.n_entries_estimated} of ${e.n_entries} join dates estimated`);
  }
  parts.push("no reconstructed or late nights in a re-run");
  return parts.join(" · ");
}
