import {
  useEffect,
  useRef,
  type KeyboardEvent,
  type MouseEvent,
  type RefObject,
} from "react";

import { COMPANY, FROM } from "../nav";
import { isCardKey, useAdminParams, type CardKey } from "./queueView";

// The company editor in a side panel beside the Facts & flags lists, like the Cockpit's name panel. The selection
// lives in the URL (?company=<security_id>&from=<card>, nav.ts) and REPLACES the history entry: a selection, not a
// navigation. A row click (or Enter / Space on a focused row) opens the panel on that company, and on the open row
// closes it. ↑ / ↓ on a focused row move to the previous / next row of the SAME list, and the panel follows when it
// is open on that list; past the last row of a page they step onto the next page's first row (and back), and at the
// ends of the whole list they do nothing. The search opens the panel with no `from`, so nothing steps.

export function usePanel() {
  const [sp, write] = useAdminParams();
  const company = sp.get(COMPANY) || null;
  const rawFrom = sp.get(FROM);
  const from: CardKey | null = isCardKey(rawFrom) ? rawFrom : null;
  const open = (card: CardKey | null, securityId: string) =>
    write([
      [COMPANY, securityId],
      [FROM, card],
    ]);
  const close = () =>
    write([
      [COMPANY, null],
      [FROM, null],
    ]);
  return { company, from, open, close };
}

/** The keyboard and click wiring for one list's rows. `ids` are the rows in the order shown; `page` is the list's
 *  pager state, so ↓ on the last row can step onto the next page. */
export function useRowNav({
  card,
  ids,
  viewKey,
  seeded,
  page,
}: {
  card: CardKey;
  ids: string[];
  /** changes with the list's view, so a step onto another page knows when that page has arrived */
  viewKey: string;
  /** the list shows this view's own rows (not another view's kept on screen while it loads) */
  seeded: boolean;
  page: { offset: number; size: number; total: number; onOffset: (offset: number) => void };
}) {
  const panel = usePanel();
  const tableRef = useRef<HTMLTableElement>(null);
  const openHere = panel.company != null && panel.from === card;
  // a step past the page's edge waits for the next page to arrive, then lands on its first (or last) row
  const pending = useRef<{ fromKey: string; edge: "first" | "last"; select: boolean } | null>(null);

  const focusRow = (id: string) => {
    const rows = tableRef.current?.querySelectorAll<HTMLElement>("tr[data-sid]") ?? [];
    const el = Array.from(rows).find((r) => r.dataset.sid === id);
    el?.focus({ preventScroll: true });
    el?.scrollIntoView?.({ block: "nearest" });
  };

  useEffect(() => {
    const p = pending.current;
    if (!p || p.fromKey === viewKey || !seeded || ids.length === 0) return;
    pending.current = null;
    const id = p.edge === "first" ? ids[0] : ids[ids.length - 1];
    focusRow(id);
    if (p.select) panel.open(card, id);
    // panel.open writes the URL; it is rebuilt each render, so it is left out on purpose
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [viewKey, seeded, ids, card]);

  const toggle = (id: string) => {
    if (openHere && panel.company === id) panel.close();
    else panel.open(card, id);
  };

  const step = (e: KeyboardEvent<HTMLTableRowElement>, id: string, dir: 1 | -1) => {
    if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey || e.target !== e.currentTarget) return;
    e.preventDefault(); // the row owns the arrow: the page must not also scroll
    const to = ids[ids.indexOf(id) + dir];
    if (to) {
      focusRow(to);
      if (openHere) panel.open(card, to);
      return;
    }
    const { offset, size, total, onOffset } = page;
    if (dir === 1 && offset + size < total) {
      pending.current = { fromKey: viewKey, edge: "first", select: openHere };
      onOffset(offset + size);
    } else if (dir === -1 && offset > 0) {
      pending.current = { fromKey: viewKey, edge: "last", select: openHere };
      onOffset(Math.max(0, offset - size));
    }
  };

  /** Whether the panel is open on this list's row `id`. */
  const isSelected = (id: string) => openHere && panel.company === id;

  /** The props of one row: focusable, marked when the panel is open on it, click and keys wired. */
  const rowProps = (id: string) => {
    return {
      tabIndex: 0,
      "aria-selected": isSelected(id),
      "data-sid": id,
      onClick: (e: MouseEvent<HTMLTableRowElement>) => {
        // a modified click on the company link opens the full page in a new tab; the row leaves it alone
        if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
        toggle(id);
      },
      onKeyDown: (e: KeyboardEvent<HTMLTableRowElement>) => {
        if (e.target !== e.currentTarget) return;
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          toggle(id);
        } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
          step(e, id, e.key === "ArrowDown" ? 1 : -1);
        }
      },
    };
  };

  return { rowProps, isSelected, tableRef: tableRef as RefObject<HTMLTableElement>, panel };
}

/** A plain left click on a company link opens the panel (the row's click does it) instead of the full page; a
 *  modified click keeps the link's own behavior (a new tab). */
export function panelLinkClick(e: MouseEvent<HTMLAnchorElement>) {
  if (e.button === 0 && !e.metaKey && !e.ctrlKey && !e.shiftKey && !e.altKey) e.preventDefault();
}

/** The props `useRowNav` puts on a row element. */
export type RowNavProps = ReturnType<ReturnType<typeof useRowNav>["rowProps"]>;
