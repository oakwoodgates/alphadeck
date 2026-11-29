import { createContext, useContext, useEffect, useState, type ReactNode } from "react";

// The Admin page's folds (docs/ADMIN.md, "Layout"): an owed item's evidence behind one native <details>, a card
// header's "expand all evidence" toggle over every fold in that card, and the "show all N" cap on a long list.
// Folding hides, it never removes: everything folded stays in the page, one click away (invariant 6, WB#2). Every
// toggle is local state; nothing is stored in the browser.

/** The last "expand all" or "collapse all" a card header asked for, numbered so each click applies again. */
type Command = { open: boolean; seq: number };

const EvidenceCommand = createContext<Command>({ open: false, seq: 0 });

/** One card's evidence scope: wrap the card in `<EvidenceScope value={cmd}>` and put `toggle` in its header.
 *  `show` is false when the card holds no fold, so a toggle that would do nothing does not render (WB#3). */
export function useEvidenceAll(show: boolean) {
  const [cmd, setCmd] = useState<Command>({ open: false, seq: 0 });
  const toggle = show ? (
    <button
      type="button"
      className="adm-linkbtn adm-h-tool"
      data-testid="adm-evidence-all"
      onClick={() => setCmd((c) => ({ open: !c.open, seq: c.seq + 1 }))}
    >
      {cmd.open ? "collapse all evidence" : "expand all evidence"}
    </button>
  ) : null;
  return { cmd, toggle };
}

export const EvidenceScope = EvidenceCommand.Provider;

/** "Evidence · 4 footnotes · 2 rows in this 4/A": what a fold holds, named with its counts. */
export function evidenceSummary(parts: (string | null | false | undefined)[]): string {
  return ["Evidence", ...parts.filter((p): p is string => Boolean(p))].join(" · ");
}

/** "1 footnote" / "4 footnotes". */
export const counted = (n: number, one: string, many: string = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/** One owed item's evidence, folded. It follows its card's last expand/collapse-all, and stays toggleable on its
 *  own after one (the native summary click). */
export function Evidence({ summary, children }: { summary: string; children: ReactNode }) {
  const cmd = useContext(EvidenceCommand);
  // a fold mounted after an "expand all" (a list refreshed under it) opens with the rest
  const [open, setOpen] = useState(cmd.open);
  useEffect(() => {
    if (cmd.seq > 0) setOpen(cmd.open);
  }, [cmd.seq, cmd.open]);
  return (
    <details
      className="adm-evidence"
      data-testid="adm-evidence"
      open={open}
      onToggle={(e) => setOpen(e.currentTarget.open)}
    >
      <summary className="adm-evidence-sum">{summary}</summary>
      <div className="adm-evidence-body">{children}</div>
    </details>
  );
}

/** The cap on a long list: the first `limit` items, then "show all N" / "show fewer". No toggle when the list fits. */
export function useShowAll<T>(items: readonly T[], limit: number, testId = "adm-show-all") {
  const [all, setAll] = useState(false);
  const over = items.length > limit;
  const shown = over && !all ? items.slice(0, limit) : items;
  const toggle = over ? (
    <button
      type="button"
      className="adm-linkbtn"
      aria-expanded={all}
      data-testid={testId}
      onClick={() => setAll((v) => !v)}
    >
      {all ? "show fewer" : `show all ${items.length}`}
    </button>
  ) : null;
  return { shown, toggle };
}

/** The most rows of a list inside an evidence fold shown before "show all N". */
export const EVIDENCE_ROWS_SHOWN = 10;
