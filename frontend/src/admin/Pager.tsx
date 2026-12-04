import { PAGE_SIZES } from "./queueView";

// The one pager under every list on Admin /admin/facts-flags (the three queue cards, the Discovered-pen list and Fact
// coverage): plain pages, "◀ Prev · 26–50 of 120 · Next ▶", and a page-size picker (25, 50 or 100 rows). The range
// is the server's page and the server's total; the page and size live in the URL (queueView.ts). Absent while the
// whole list fits in the smallest page.

export function Pager({
  offset,
  size,
  total,
  shown,
  onPage,
  onSize,
  testId,
}: {
  offset: number;
  size: number;
  total: number;
  /** the rows the server sent for this page */
  shown: number;
  /** the new offset */
  onPage: (offset: number) => void;
  onSize: (size: number) => void;
  /** prefix of the range's test id ("sf", "fc") */
  testId: string;
}) {
  if (total <= PAGE_SIZES[0] && offset === 0) return null;
  const first = shown > 0 ? offset + 1 : Math.min(offset, total);
  const last = offset + shown;
  return (
    <div className="sf-pager" data-testid={`${testId}-pager`}>
      <button
        type="button"
        className="adm-minibtn"
        aria-label="Previous page"
        disabled={offset <= 0}
        onClick={() => onPage(Math.max(0, offset - size))}
      >
        ◀ Prev
      </button>
      <span className="adm-sub" data-testid={`${testId}-range`}>
        {first}–{last} of {total}
      </span>
      <button
        type="button"
        className="adm-minibtn"
        aria-label="Next page"
        disabled={offset + size >= total}
        onClick={() => onPage(offset + size)}
      >
        Next ▶
      </button>
      <label className="adm-sub sf-size">
        rows per page{" "}
        <select value={size} onChange={(e) => onSize(Number(e.target.value))} data-testid={`${testId}-size`}>
          {PAGE_SIZES.map((n) => (
            <option key={n} value={n}>
              {n}
            </option>
          ))}
        </select>
      </label>
    </div>
  );
}
