import { useState } from "react";

import type { IndicatorParam } from "./useTickerLookup";
import { parseParam, rowChanged, rowNumbers, type NumberOverrides, type NumberRow } from "./indicatorView";

// The chart's "Numbers" disclosure (docs/dashboards/ticker-lookup.md): one row per drawn indicator, one small
// number input per catalog parameter, bounded by the catalog (its `range` text is the input's title). A number is
// applied on Enter or blur and only when the catalog allows it; otherwise nothing is sent and the row prints the
// catalog's range in fine print. What the catalog cannot express, the route refuses, and its own sentence is
// printed on the row that changed. "Reset to defaults" shows only on a row whose numbers differ (WB#1, WB#3).

function NumberInput({
  param,
  value,
  onApply,
  onBad,
}: {
  param: IndicatorParam;
  value: number;
  onApply: (v: number) => void;
  onBad: (bad: boolean) => void;
}) {
  const [text, setText] = useState(String(value));
  const commit = () => {
    const parsed = parseParam(param, text);
    onBad(!parsed.ok);
    if (parsed.ok && parsed.value !== value) onApply(parsed.value);
  };
  return (
    <label className="tl-num-field">
      <span className="tl-num-label">{param.label}</span>
      <input
        className="tl-num-input"
        type="text"
        inputMode={param.integer ? "numeric" : "decimal"}
        value={text}
        title={param.range}
        aria-label={`${param.label} number`}
        onChange={(e) => setText(e.currentTarget.value)}
        onBlur={commit}
        onKeyDown={(e) => {
          if (e.key === "Enter") commit();
        }}
      />
    </label>
  );
}

function NumbersRow({
  row,
  label,
  nums,
  refusal,
  onApply,
  onReset,
}: {
  row: NumberRow;
  /** The row's label at its applied numbers (`rowLabels`); its defaults when absent. */
  label: string | undefined;
  nums: NumberOverrides;
  /** The route's sentence when it refused this row's numbers. */
  refusal: string | null;
  onApply: (key: string, values: readonly number[]) => void;
  onReset: (key: string) => void;
}) {
  const values = rowNumbers(row, nums);
  const [bad, setBad] = useState<Record<string, boolean>>({});
  const badParams = row.entry.params.filter((p) => bad[p.key]);
  const changed = rowChanged(row, nums);
  return (
    <div className="tl-num-row" data-testid={`tl-num-row-${row.key}`}>
      <span className="tl-num-name" data-testid="tl-num-name">
        {label ?? `${row.entry.label}(${row.defaults.join(",")})`}
      </span>
      {row.entry.params.map((p, i) => (
        // keyed by the applied number, so a reset or an applied number redraws the field at its value
        <NumberInput
          key={`${p.key}-${values[i]}`}
          param={p}
          value={values[i]}
          onApply={(v) => {
            const next = [...values];
            next[i] = v;
            onApply(row.key, next);
          }}
          onBad={(b) => setBad((cur) => ({ ...cur, [p.key]: b }))}
        />
      ))}
      {changed && (
        <button
          type="button"
          className="tl-seg-btn tl-num-reset"
          onClick={() => {
            setBad({});
            onReset(row.key);
          }}
        >
          Reset to defaults
        </button>
      )}
      {badParams.map((p) => (
        <span key={p.key} className="tl-spark-cap tl-num-note" data-testid="tl-num-range">
          {p.range}
        </span>
      ))}
      {refusal && (
        <span className="tl-spark-cap tl-num-note" data-testid="tl-num-refusal">
          {refusal}
        </span>
      )}
    </div>
  );
}

export function IndicatorNumbers({
  rows,
  labels,
  nums,
  refusal,
  refusedRows,
  note,
  onApply,
  onReset,
}: {
  rows: readonly NumberRow[];
  /** Each row's label at its applied numbers, by row key (`rowLabels`). */
  labels?: Readonly<Record<string, string>>;
  nums: NumberOverrides;
  /** The route's sentence for the read it refused, or null. */
  refusal: string | null;
  /** The row keys whose numbers changed since the last good read: where the refusal is printed. */
  refusedRows: readonly string[];
  note: string | null;
  onApply: (key: string, values: readonly number[]) => void;
  onReset: (key: string) => void;
}) {
  const [open, setOpen] = useState(false);
  if (rows.length === 0) return null;
  const onRow = refusal != null && refusedRows.length > 0;
  return (
    <details className="tl-numbers" data-testid="tl-numbers" open={open}>
      <summary
        className="tl-numbers-sum"
        onClick={(e) => {
          e.preventDefault();
          setOpen(!open);
        }}
      >
        Numbers
      </summary>
      {open && (
        <div className="tl-numbers-body">
          {rows.map((r) => (
            <NumbersRow
              key={r.key}
              row={r}
              label={labels?.[r.key]}
              nums={nums}
              refusal={onRow && refusedRows.includes(r.key) ? refusal : null}
              onApply={onApply}
              onReset={onReset}
            />
          ))}
          {note && <div className="tl-spark-cap tl-num-note">{note}</div>}
          {refusal != null && !onRow && (
            <div className="tl-spark-cap tl-num-note" data-testid="tl-num-refusal">
              {refusal}
            </div>
          )}
        </div>
      )}
      {!open && refusal != null && (
        <div className="tl-spark-cap tl-num-note" data-testid="tl-num-refusal">
          {refusal}
        </div>
      )}
    </details>
  );
}
