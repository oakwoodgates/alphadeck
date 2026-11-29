import type { IndicatorCatalogEntry } from "./useTickerLookup";
import { OVERLAY_TOGGLES, PANE_TOGGLES, toggleLabel, type Timeframe, type ToggleName } from "./indicatorView";

// The chart's quiet control row (docs/dashboards/ticker-lookup.md): a Daily / Weekly toggle, then on/off text
// chips for the price overlays and the panes, each at its catalog default numbers. Every chip is its own inverse
// (WB#1); labels and descriptions come from the catalog route; a chip the catalog does not list does not render.

export function IndicatorControls({
  catalog,
  timeframes,
  tf,
  onTf,
  on,
  onToggle,
  labels,
}: {
  /** Chip labels by catalog name, as the read computed them (a custom number shows); default numbers when absent. */
  labels?: Readonly<Record<string, string>>;
  catalog: readonly IndicatorCatalogEntry[];
  timeframes: readonly Timeframe[];
  tf: Timeframe;
  onTf: (tf: Timeframe) => void;
  on: ReadonlySet<ToggleName>;
  onToggle: (name: ToggleName) => void;
}) {
  const chips = (names: readonly ToggleName[]) =>
    names
      .map((name) => catalog.find((c) => c.name === name))
      .filter((c): c is IndicatorCatalogEntry => c != null)
      .map((c) => {
        const name = c.name as ToggleName;
        const pressed = on.has(name);
        return (
          <button
            key={name}
            type="button"
            className={`tl-seg-btn${pressed ? " on" : ""}`}
            aria-pressed={pressed}
            title={c.description}
            onClick={() => onToggle(name)}
          >
            {labels?.[name] ?? toggleLabel(c)}
          </button>
        );
      });
  const overlays = chips(OVERLAY_TOGGLES);
  const panes = chips(PANE_TOGGLES);
  const showTf = timeframes.includes("daily") && timeframes.includes("weekly");
  return (
    <div className="tl-ind-controls" data-testid="tl-ind-controls">
      {showTf && (
        <div className="tl-seg" role="group" aria-label="Timeframe">
          {(["daily", "weekly"] as const).map((t) => (
            <button
              key={t}
              type="button"
              className={`tl-seg-btn${tf === t ? " on" : ""}`}
              aria-pressed={tf === t}
              onClick={() => onTf(t)}
            >
              {t === "daily" ? "Daily" : "Weekly"}
            </button>
          ))}
        </div>
      )}
      {overlays.length > 0 && (
        <div className="tl-seg" role="group" aria-label="Price overlays">
          {overlays}
        </div>
      )}
      {panes.length > 0 && (
        <div className="tl-seg" role="group" aria-label="Indicator panes">
          {panes}
        </div>
      )}
    </div>
  );
}
