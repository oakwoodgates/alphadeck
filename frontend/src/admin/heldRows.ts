import { useRef, useState } from "react";

import { useRecentCompanyWrites } from "../api/hooks";

// Decided rows stay (WB#2, keep it visible). A steward write refreshes the queue, and a company the write settled
// drops out of the server's page; left alone, the list would shift under the steward and ↓ would land on the wrong
// row. So each list HOLDS its rows as first shown, in that order, until the steward changes the view (page, sort,
// filter or page size), and a row that left the page stays in place, grayed and still clickable, with a quiet word:
// "decided just now" when the steward wrote on that company since the rows were first shown (in flight or done), else
// "moved off this page" (another change shifted it). A company that comes back (an Undo) loses the gray. A company
// that slid into the page (from the next page, or new) is appended at the bottom, so Next skips nothing. Counts stay
// the server's. The hold lives in the list's own state: a remount (leaving the page) or a view change starts over.

export type LeftReason = "decided" | "moved";

export interface Held {
  /** the view the rows were held for (pen, section, flag, sort, order, page, size) */
  viewKey: string;
  /** when the held rows were first shown (epoch ms); null until the view's first answer arrives */
  seededAt: number | null;
  /** the held rows' ids, in the order shown */
  order: string[];
  /** the held rows no longer on the server's page, and why */
  left: Record<string, LeftReason>;
}

export interface Write {
  securityId: string;
  at: number;
}

/** The next hold, or `prev` itself when nothing changed (so a caller can compare by identity). `fresh` is the
 *  server's page for `viewKey` (ids in its order), or null while there is no answer for it yet (loading, or another
 *  view's rows kept on screen meanwhile). Pure. */
export function mergeHeld(
  prev: Held | null,
  viewKey: string,
  fresh: string[] | null,
  writes: readonly Write[],
  now: number,
): Held {
  if (!prev || prev.viewKey !== viewKey) {
    return fresh
      ? { viewKey, seededAt: now, order: [...fresh], left: {} }
      : { viewKey, seededAt: null, order: [], left: {} };
  }
  if (!fresh) return prev;
  if (prev.seededAt == null) return { viewKey, seededAt: now, order: [...fresh], left: {} };

  const seededAt = prev.seededAt;
  const onPage = new Set(fresh);
  const held = new Set(prev.order);
  const left: Record<string, LeftReason> = { ...prev.left };
  let changed = false;
  for (const id of prev.order) {
    if (onPage.has(id)) {
      if (left[id]) {
        delete left[id];
        changed = true;
      }
    } else if (!left[id]) {
      left[id] = writes.some((w) => w.securityId === id && w.at >= seededAt) ? "decided" : "moved";
      changed = true;
    }
  }
  const appended = fresh.filter((id) => !held.has(id));
  if (appended.length) changed = true;
  return changed ? { viewKey, seededAt, order: [...prev.order, ...appended], left } : prev;
}

export interface HeldRow<T> {
  item: T;
  /** why the row is no longer on the server's page; null while it is */
  left: LeftReason | null;
}

/** The rows a list shows for `viewKey`: held as described above. `items` is the query's data and `fresh` says it is
 *  this view's own answer (not another view's rows kept on screen while it loads). */
export function useHeldRows<T extends { security_id: string }>(
  viewKey: string,
  items: T[] | undefined,
  fresh: boolean,
): { rows: HeldRow<T>[]; seeded: boolean } {
  const writes = useRecentCompanyWrites();
  // the newest data of every row shown under this view, so a row that left keeps the words it had
  const seen = useRef<{ key: string; items: Map<string, T> }>({ key: viewKey, items: new Map() });
  if (seen.current.key !== viewKey) seen.current = { key: viewKey, items: new Map() };
  const answer = fresh && items ? items : null;
  if (answer) for (const it of answer) seen.current.items.set(it.security_id, it);

  const [held, setHeld] = useState<Held | null>(null);
  const next = mergeHeld(
    held,
    viewKey,
    answer ? answer.map((i) => i.security_id) : null,
    writes,
    Date.now(),
  );
  if (next !== held) setHeld(next);

  if (next.seededAt == null) {
    return { rows: (items ?? []).map((item) => ({ item, left: null })), seeded: false };
  }
  const now = new Map((answer ?? []).map((i) => [i.security_id, i]));
  const rows: HeldRow<T>[] = [];
  for (const id of next.order) {
    const item = now.get(id) ?? seen.current.items.get(id);
    if (item) rows.push({ item, left: next.left[id] ?? null });
  }
  return { rows, seeded: true };
}

/** The quiet words for a row that left the page. */
export function leftWords(reason: LeftReason): string {
  return reason === "decided" ? "decided just now" : "moved off this page";
}
