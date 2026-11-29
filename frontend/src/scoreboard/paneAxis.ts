// The right-axis words beside the shared chart's stacked panes (PriceSparkline's optional pane props), pure.
//
// lightweight-charts 4.2 has one right price axis for the whole chart, and it prints the PRICE scale's ticks all the
// way down, so beside a pane it would print extrapolated prices (negative ones too). With panes on, the chart's
// price formatter returns an empty string for any tick whose height sits in a pane band (`priceAxisLabel`), and each
// pane prints its own quiet labels in HTML (`paneAxisMarks`): its guide levels, or its top and bottom values. Every
// height comes from the chart's own price-to-coordinate mapping at the moment it is asked; nothing here reads pixels.

/** Half a 10 px axis label's height: a label centered closer than this to a pane's top would draw into the pane. */
export const LABEL_HALF = 6;

/** A number in the axis's own form: fixed decimals and a typographic minus (lightweight-charts' default price format
 *  writes "−25.00", not "-25.00"). */
export function axisText(value: number, decimals: number): string {
  const sign = value < 0 ? "−" : "";
  return sign + Math.abs(value).toFixed(decimals);
}

/** The price axis's text for one tick: as the default price format writes it (two decimals) inside the price area,
 *  and empty, so nothing is drawn, when the tick's height `y` sits at or below the first pane's top (less half a
 *  label). `y` or `firstPaneTop` unknown: the tick prints as it does today. */
export function priceAxisLabel(price: number, y: number | null, firstPaneTop: number | null): string {
  if (firstPaneTop != null && y != null && y > firstPaneTop - LABEL_HALF) return "";
  return axisText(price, 2);
}

export interface PaneAxisMark {
  /** Pixels from the chart's top: the label's vertical middle. */
  y: number;
  text: string;
}

/** One pane's axis labels. With guide levels: one label per level, at its height, written as the level is ("30").
 *  Without: the values at the top and bottom of the band its lines draw in, at `decimals`; one label when the two
 *  would read the same or overlap. A level or value the chart cannot place (its mapping returns null, as it does when
 *  no value of the pane is in view) gets no label: a label is never guessed. */
export function paneAxisMarks(opts: {
  guides: readonly number[];
  /** The band the pane's values draw in, pixels from the chart's top. */
  top: number;
  bottom: number;
  toY: (value: number) => number | null;
  toValue: (y: number) => number | null;
  decimals: number;
}): PaneAxisMark[] {
  const { guides, top, bottom, toY, toValue, decimals } = opts;
  if (!(bottom > top)) return [];
  if (guides.length > 0) {
    const marks: PaneAxisMark[] = [];
    for (const g of guides) {
      const y = toY(g);
      if (y == null || !Number.isFinite(y) || y < top - 0.5 || y > bottom + 0.5) continue;
      marks.push({ y, text: String(g) });
    }
    return marks.sort((a, b) => a.y - b.y);
  }
  const hi = toValue(top);
  const lo = toValue(bottom);
  const marks: PaneAxisMark[] = [];
  if (hi != null && Number.isFinite(hi)) marks.push({ y: top, text: axisText(hi, decimals) });
  if (lo != null && Number.isFinite(lo)) {
    const near = marks.length > 0 && bottom - top < 2 * LABEL_HALF + 2;
    const same = marks.length > 0 && marks[0].text === axisText(lo, decimals);
    if (!near && !same) marks.push({ y: bottom, text: axisText(lo, decimals) });
  }
  return marks;
}

/** The decimals a pane's own axis labels use: the read's decimals, at most the price axis's two (an axis label marks
 *  where the scale sits; the legend prints the read's value at its full decimals). */
export const paneAxisDecimals = (decimals: number): number => Math.max(0, Math.min(decimals, 2));
