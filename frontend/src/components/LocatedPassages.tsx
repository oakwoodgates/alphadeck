import { useLayoutEffect, useRef, useState } from "react";

import type { components } from "../api/types.gen";
import { ExternalLink } from "./ExternalLink";

// The located-passage display, shared by the Workbench's Facts panel and the steward's company page. It was the
// block inside FactsPanel's RatifyRow, moved here with its two small helpers. A located passage is a deterministically
// retrieved filing excerpt (never a model's reading): the evidence behind a value, shown readable inline because
// reading it IS the decision.

type LocatedPassage = components["schemas"]["LocatedPassage"];

/** Fallback character threshold when layout metrics are unavailable (e.g., jsdom tests where scrollHeight/clientHeight
 *  are both 0). Real browsers measure actual visual clipping against the CSS max-height window instead. */
const FALLBACK_CLAMP_CHARS = 420;

/** Missing-data flags — "can't compute" is a gray AUTHORING state (the value is None by design; the
 *  operator writes it from the located statements), not a warm alarm. The loud ⚠ is reserved for the
 *  judgment exceptions (one-time, stale, raw-YTD, dual-class) — honest loudness: a flag that alarms
 *  on a mere data gap drowns the flags that mark real composition risk. */
export const MISSING_FLAGS = new Set([
  "no-companyfacts",
  "no-cashflow-column",
  "no-cash-instant",
  "no-current-sec-count",
]);

function sameBooleans(a: boolean[], b: boolean[]): boolean {
  return a.length === b.length && a.every((v, i) => v === b[i]);
}

/** The passages themselves, clamped to a scannable window (a raw segment table arrives as a wall of collapsed
 *  text) with one expand toggle when any passage actually overflows its clamped height, plus the filing link on each.
 *  `show` false renders nothing but keeps the expand state, so a parent that toggles the block (the Workbench's AUTO
 *  source toggle) loses nothing. */
export function LocatedPassages({ passages, show = true }: { passages: LocatedPassage[]; show?: boolean }) {
  const [expanded, setExpanded] = useState(false);
  const [overflows, setOverflows] = useState<boolean[]>([]);
  const excerptRefs = useRef<(HTMLDivElement | null)[]>([]);
  const showPassages = passages.length > 0 && show;

  useLayoutEffect(() => {
    if (!showPassages || expanded) return;

    const measure = () => {
      const next = passages.map((p, i) => {
        const el = excerptRefs.current[i];
        if (!el) return p.excerpt.length > FALLBACK_CLAMP_CHARS;
        // jsdom has no layout engine (both metrics are 0): fall back to the character heuristic
        if (el.scrollHeight === 0 && el.clientHeight === 0) {
          return p.excerpt.length > FALLBACK_CLAMP_CHARS;
        }
        return el.scrollHeight > el.clientHeight + 1;
      });
      setOverflows((prev) => (sameBooleans(prev, next) ? prev : next));
    };

    measure();
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(measure);
    for (let i = 0; i < passages.length; i++) {
      const el = excerptRefs.current[i];
      if (el) ro.observe(el);
    }
    return () => ro.disconnect();
  }, [passages, showPassages, expanded]);

  const anyOverflow = overflows.some(Boolean);
  // Keep the toggle visible while expanded so the user can always collapse back (WB#1).
  const showToggle = showPassages && (expanded || anyOverflow);

  return (
    <>
      {showPassages &&
        passages.map((p, i) => {
          const isOverflowing = !expanded && Boolean(overflows[i]);
          const cls = expanded ? "excerpt" : isOverflowing ? "excerpt capped clamped" : "excerpt capped";
          return (
            <div className="located" key={i}>
              <ExternalLink className="chip" href={p.source_ref} title={p.source_ref}>
                {p.kind} · {p.anchor} ↗
              </ExternalLink>
              {/* cap height silently while collapsed so real overflow can be measured; apply the fade mask only when clipped */}
              <div
                ref={(el) => {
                  excerptRefs.current[i] = el;
                }}
                className={cls}
              >
                {p.excerpt}
              </div>
            </div>
          );
        })}
      {showToggle && (
        <button type="button" className="wb-mini ghost located-toggle" onClick={() => setExpanded((v) => !v)}>
          {expanded ? "− collapse the passage" : "+ show the full passage"}
        </button>
      )}
    </>
  );
}
