import { capText, type CapGap } from "./format";

/** A market cap: the number, or "withheld" with the owner's reason (never a blank, never the number). In a table
 *  cell the reason rides the hover; `inline` writes it out. A missing input shows "—" with its reason on hover. */
export function CapText({
  value,
  gap,
  inline = false,
}: {
  value: number | null | undefined;
  gap: CapGap | null;
  inline?: boolean;
}) {
  if (!gap) return <>{capText(value, null)}</>;
  if (gap.withheld && inline && gap.note) return <span className="muted cap-withheld">{gap.note}</span>;
  return (
    <span className={gap.withheld ? "muted cap-withheld" : "muted"} title={gap.note ?? undefined}>
      {capText(value, gap)}
    </span>
  );
}
