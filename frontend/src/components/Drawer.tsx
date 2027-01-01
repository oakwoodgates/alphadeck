import { useEffect, useId, useRef, useState, type ReactNode } from "react";

// A panel that slides in from the right over the page. It frames whatever content the caller passes: the Scoreboard's
// episode scorecard and the CompanyDrawer both use it. By default it is modal, with a backdrop that dims the page
// behind it. With `nonModal` there is no backdrop and the page stays usable, until the user expands the panel to full
// width, which makes it modal. The ✕, Escape and a click on the backdrop each close it (WB#1). Closing changes nothing
// on the page underneath, because the caller owns the content and its state.

interface Props {
  open: boolean;
  onClose: () => void;
  /** Rendered in the header; when a string, also names the dialog for a11y. */
  title?: ReactNode;
  /** Optional header controls rendered beside the expand and close buttons. */
  actions?: ReactNode;
  /** When true and collapsed, omits the dimming backdrop and keeps focus on the underlying page
   *  (used by the Cockpit so basket rows remain clickable and arrow-key stepping keeps working).
   *  Expanding to full width switches to a modal dialog automatically. */
  nonModal?: boolean;
  /** When true, Escape pressed while focus is in a field INSIDE the panel (an input, textarea, select or editable
   *  text) only leaves that field (blurs it) and keeps the panel open; a second Escape closes. For a panel that holds
   *  a form (the steward's company editor), so a habitual Escape does not throw away a half-typed value. Opt-in:
   *  every other drawer closes on the first Escape, as before. */
  escapeLeavesFields?: boolean;
  children: ReactNode;
}

const isField = (el: Element | null): el is HTMLElement =>
  el instanceof HTMLElement &&
  (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.tagName === "SELECT" || el.isContentEditable);

export function Drawer({
  open,
  onClose,
  title,
  actions,
  nonModal = false,
  escapeLeavesFields = false,
  children,
}: Props) {
  // Expand-to-full-width is LOCAL to the drawer and resets each time it opens (no browser storage,
  // no leak across episodes). Default ≈ the Cockpit panel width; expanded near-full for a chart.
  const [expanded, setExpanded] = useState(false);
  const closeRef = useRef<HTMLButtonElement>(null);
  const openerRef = useRef<HTMLElement | null>(null);
  const panelRef = useRef<HTMLElement>(null);
  const titleId = useId();
  const isModal = !nonModal || expanded;

  // On open: reset width; in modal mode remember the opener and move focus into the panel so
  // closing returns focus (non-modal Cockpit mode leaves focus on the basket row for ↑/↓ stepping).
  useEffect(() => {
    if (!open) return;
    setExpanded(false);
    if (nonModal) return;
    openerRef.current = document.activeElement as HTMLElement | null;
    closeRef.current?.focus();
    return () => openerRef.current?.focus?.();
  }, [open, nonModal]);

  // Escape closes (only while open — no dangling global listener otherwise). Capture phase +
  // stopPropagation keeps underlying pages with their own Escape handler (e.g. MarketMap unzoom)
  // untouched when closing the drawer. A non-modal drawer yields to an open menu (e.g. Dashboards ▾)
  // so Escape closes the menu first.
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        if (!isModal && document.querySelector('[role="menu"]')) return;
        e.stopPropagation();
        const active = document.activeElement;
        if (escapeLeavesFields && isField(active) && panelRef.current?.contains(active)) {
          active.blur();
          return;
        }
        onClose();
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [open, onClose, escapeLeavesFields, isModal]);

  if (!open) return null;

  return (
    <div className={`drawer-overlay${isModal ? "" : " non-modal"}`}>
      {/* the backdrop dims the page behind and closes on click (never destroys — reversible) */}
      {isModal && <div className="drawer-backdrop" aria-hidden="true" onClick={onClose} />}
      <aside
        ref={panelRef}
        className={`drawer-panel${expanded ? " expanded" : ""}`}
        role={isModal ? "dialog" : "complementary"}
        aria-modal={isModal ? "true" : undefined}
        aria-labelledby={title != null ? titleId : undefined}
        aria-label={title == null ? "drawer" : undefined}
      >
        <div className="drawer-head">
          {title != null && (
            <div className="drawer-title" id={titleId}>
              {title}
            </div>
          )}
          <div className="drawer-controls">
            {actions}
            <button
              type="button"
              className="drawer-expand"
              aria-label={expanded ? "collapse drawer" : "expand drawer to full width"}
              aria-pressed={expanded}
              title={expanded ? "collapse" : "expand"}
              onClick={() => setExpanded((v) => !v)}
            >
              ⤢
            </button>
            <button
              ref={closeRef}
              type="button"
              className="drawer-close"
              aria-label="close drawer"
              title="close (Esc)"
              onClick={onClose}
            >
              ✕
            </button>
          </div>
        </div>
        <div className="drawer-body">{children}</div>
      </aside>
    </div>
  );
}
