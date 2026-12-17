import type { ScoredFigureOut } from "../api/hooks";
import { DILUTION_READ_SHORT, dilutionRead } from "./format";

interface Props {
  label: string;
  figure: ScoredFigureOut;
  /** The risk axis (dilution): a PRESSURE meter — more pips = worse. Rendered ember + tinted label so
   *  a full dilution meter never reads at a glance like a full goodness meter. The fill stays honest
   *  left-to-right (we do NOT invert: an inverted severe meter would render empty, colliding with the
   *  "—" no-data state and lying about the pip count). */
  risk?: boolean;
  /** The hover words (the runway's "at last quarter's pace" and its year-to-date pace); none by default. */
  title?: string;
  /** Plain words in place of the "—" no-data mark when the meter does not apply to this company (the runway of a
   *  bank or a fund trust: "n/a", V2 C1); its reason is the `title`. Quiet, never a warning. */
  notApplicable?: string;
}

const SLOTS = [0, 1, 2, 3];

/** A 0-4 pip meter. `pips == null` is NO DATA — a bare "—", structurally distinct (no pip track) from
 *  a measured zero (four empty slots). That distinction is the no-fake-zeros rule made visual. A blank
 *  dilution meter says which blank it is ("no data", "none live", "not measured"), its sentence on hover. */
export function Meter({ label, figure, risk, title, notApplicable }: Props) {
  const pips = figure.pips;
  const dilution = pips == null && !notApplicable ? dilutionRead(figure) : null;
  return (
    <div
      className={`wb-meter${risk ? " risk" : ""}`}
      title={title ?? dilution?.words}
      data-testid={`wb-meter-${label}`}
    >
      <span className="ml">{label}</span>
      {pips == null && notApplicable ? (
        <span className="wb-nodata">{notApplicable}</span>
      ) : dilution ? (
        <span className="wb-nodata" data-testid="wb-dilution-read">
          {DILUTION_READ_SHORT[dilution.status]}
        </span>
      ) : pips == null ? (
        <span className="wb-nodata" title="no data">
          —
        </span>
      ) : (
        <span className="wb-pips">
          {SLOTS.map((i) => (
            <span key={i} className={`wb-pip${i < pips ? " on" : ""}${risk ? " risk" : ""}`} />
          ))}
        </span>
      )}
    </div>
  );
}
