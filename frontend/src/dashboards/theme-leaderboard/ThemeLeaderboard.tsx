import { memo, useCallback, useMemo, useState, type ReactNode } from "react";

import { FlaggedNote, flaggedRule } from "../FlaggedNote";
import type { DashboardProps } from "../registry";
import "./theme-leaderboard.css";
import {
  CAP_TIERS,
  DEFAULT_FILTERS,
  DEFAULT_SORT,
  FORMULA,
  FRAMING,
  LIMITS,
  STATE_LABEL,
  above200Cell,
  adoptionCell,
  armedCell,
  breadthCell,
  capCell,
  cardMatches,
  filterControls,
  filtersActive,
  hasScoredFilter,
  insidersCell,
  keysCell,
  namesCell,
  nextSort,
  plural,
  ret7Cell,
  rsCell,
  scoreText,
  scoreTitle,
  sortCards,
  noStateTitle,
  stateOf,
  tapeCell,
  workLines,
  type Cell,
  type Ctx,
  type Filters,
  type Sort,
  type SortKey,
  type StateKey,
} from "./boardView";
import { PARTS, scoreByKey, type Score } from "./score";
import { useThemeLeaderboard, type LeaderboardCardOut } from "./useThemeLeaderboard";
import { RecordStartNote } from "../RecordStartNote";

// Theme Leaderboard (docs/dashboards/theme-leaderboard.md): every counted card ranked by a stated composite of its
// tape, breadth, keys, adoption curve and insiders, the five parts beside the score. A tape, not a document: dense
// rows, tabular numerals in the mono font, a sticky header, no cards and no chrome. Display only. Every figure is
// computed server-side from the display members, the calls log and the term-mention table; this page filters the
// cards, recomputes the score among the cards it shows (score.ts), sorts and words them. Loudness marks the
// exception: the sign tone only on the signed tape figures, the Board's state color only on a state chip, no accent
// (this page has no exception to mark).

type Column = { key: SortKey; label: string; title: string; num?: boolean; part?: boolean; gstart?: boolean; card?: boolean };

const COLUMNS: readonly Column[] = [
  { key: "card", label: "Card", title: "Sort by the card's name. Click a name to open the card", card: true },
  { key: "state", label: "State", title: "The state of the card's recorded call in effect at the as-of (R: a night rebuilt by the backfill)" },
  { key: "score", label: "Score (stated formula)", title: "Sort by score: the mean of five percentiles among the cards shown", num: true },
  { key: "tape", label: "30D vs IWM", title: "Tape: the median 30-day return of the card's priced counting names minus IWM's, in percentage points", num: true, part: true, gstart: true },
  { key: "breadth", label: "Above 50d", title: "Breadth: the counting names above their 50-day average, x/n", num: true, part: true },
  { key: "above200", label: "Above 200d", title: "The counting names above their 200-day average, x/n (beside the breadth part, not one of the five)", num: true },
  { key: "keys", label: "Keys", title: "Keys: how many of the two keys the recorded call has turned (Managing counts as 2)", num: true, part: true },
  { key: "adoption", label: "Adoption", title: "Adoption: the slope of the documents mentioning the card's SIGNAL terms, the last three closed months against the three before", num: true, part: true },
  { key: "insiders", label: "Buyers 30d", title: "Insiders: distinct open-market buyers in the last 30 days, summed across the counting names", num: true, part: true },
  { key: "names", label: "Names", title: "Names priced / counting (Context and Bench never count); flagged price histories are left out of every price reading", num: true, gstart: true },
  { key: "ret7", label: "7D", title: "The median 7-day return of the priced counting names", num: true },
  { key: "rs", label: "RS leaders", title: "Counting names whose relative strength is at a 13-week high, of those with a reading", num: true },
  { key: "nano", label: "nano", title: "Counting names in the nano band (approximate cap under $50M)", num: true, gstart: true },
  { key: "micro", label: "micro", title: "Counting names in the micro band (approximate cap $50M to $300M)", num: true },
  { key: "small", label: "small", title: "Counting names in the small band (approximate cap $300M to $2B)", num: true },
  { key: "mid", label: "mid", title: "Counting names in the mid band (approximate cap $2B to $10B)", num: true },
  { key: "large", label: "large", title: "Counting names in the large band (approximate cap $10B or more)", num: true },
  { key: "armed", label: "Armed", title: "The armed names on the recorded call, for an Armed card", num: true, gstart: true },
];

const SLOW =
  "Reading every counted card's names and recorded call, one breadth read per card and the term-mention months: the first load after a run or a basket edit can take a moment.";

function SortTh({ col, sort, onSort }: { col: Column; sort: Sort; onSort: (key: SortKey) => void }) {
  const on = sort.key === col.key;
  const cls = [
    col.num ? "tlb-num" : "",
    col.card ? "tlb-th-card" : "",
    col.part ? "tlb-th-part" : "",
    col.gstart ? "tlb-gstart" : "",
  ]
    .filter(Boolean)
    .join(" ") || undefined;
  return (
    <th className={cls} aria-sort={on ? (sort.dir === "asc" ? "ascending" : "descending") : "none"}>
      <button type="button" className={`tlb-sort${on ? " on" : ""}`} title={col.title} onClick={() => onSort(col.key)}>
        {col.label}
        {on && (
          <span className="tlb-arrow" aria-hidden="true">
            {sort.dir === "asc" ? " ↑" : " ↓"}
          </span>
        )}
      </button>
    </th>
  );
}

/** Five-bar neutral equalizer for the five score percentiles (tape, breadth, keys, adoption, insiders); zero text nodes. */
function ScoreEq({ score }: { score: Score }) {
  return (
    <span className="tlb-eq" aria-hidden="true">
      {PARTS.map((p) => {
        const v = score[p];
        const pct = v == null ? 0 : Math.max(12, Math.round(v * 100));
        return (
          <span key={p} className="tlb-eq-slot">
            <span className={`tlb-eq-bar${v == null ? " blank" : ""}`} style={{ height: `${pct}%` }} />
          </span>
        );
      })}
    </span>
  );
}

/** Two quiet pips showing conviction + confirmation keys turned (zero text nodes). */
function KeyPips({ c }: { c: LeaderboardCardOut }) {
  if (c.keys.turned === null) return null;
  const managing = c.state === "managing";
  const conv = managing || c.keys.conviction;
  const conf = managing || c.keys.confirmation;
  return (
    <span className="tlb-pips" aria-hidden="true">
      <span className={`tlb-pip${conv ? " on" : ""}`} />
      <span className={`tlb-pip${conf ? " on" : ""}`} />
    </span>
  );
}

function CellTd({
  cell,
  label,
  part,
  gstart,
  ratio,
  prefix,
}: {
  cell: Cell;
  label: string;
  part?: boolean;
  gstart?: boolean;
  ratio?: number | null;
  prefix?: ReactNode;
}) {
  const cls = ["tlb-cell", cell.tone ?? "", cell.gray ? "gray" : ""].filter(Boolean).join(" ");
  const tdCls = ["tlb-num", part ? "tlb-part" : "", gstart ? "tlb-gstart" : ""].filter(Boolean).join(" ");
  return (
    <td className={tdCls} data-label={label}>
      {prefix}
      <span className={cls} title={cell.title}>
        {cell.text}
      </span>
      {ratio != null && (
        <span className="tlb-ratio" aria-hidden="true">
          <span className="tlb-ratio-fill" style={{ width: `${Math.max(0, Math.min(100, Math.round(ratio * 100)))}%` }} />
        </span>
      )}
      {cell.note && (
        <>
          {" "}
          <span className="tlb-note" title={cell.title}>
            {cell.note}
          </span>
        </>
      )}
    </td>
  );
}

type RowProps = {
  c: LeaderboardCardOut;
  score: Score | undefined;
  ctx: Ctx;
  onSelectThesis: DashboardProps["onSelectThesis"];
};

const Row = memo(function Row({ c, score, ctx, onSelectThesis }: RowProps) {
  const state = stateOf(c);
  const total = score?.score ?? null;
  const breadth50Ratio = c.breadth.counted > 0 && c.breadth.pct != null ? c.breadth.above / c.breadth.counted : null;
  const breadth200Ratio = c.breadth.n_200 > 0 ? c.breadth.above_200 / c.breadth.n_200 : null;
  const rsRatio = c.rs_n > 0 ? c.rs_leaders / c.rs_n : null;
  return (
    <tr data-testid="tlb-row" className="tlb-row">
      <td className="tlb-td-card" data-label="Card">
        <button type="button" className="tlb-card" title={`Open ${c.thesis_name}`} onClick={() => onSelectThesis(c.thesis_id)}>
          {c.thesis_name}
        </button>
      </td>
      <td className="tlb-td-state" data-label="State">
        <span
          className={`tlb-state ${state}`}
          title={c.recorded_asof ? `Recorded call in effect: the night of ${c.recorded_asof}` : noStateTitle(c)}
        >
          {STATE_LABEL[state]}
        </span>
        {c.reconstructed && (
          <span className="tlb-mark" title="This night was rebuilt by the backfill: reported, never scored">
            R
          </span>
        )}
      </td>
      <td className="tlb-num tlb-td-score" data-label="Score">
        <span className="tlb-score" title={scoreTitle(score)}>
          {total !== null && <span className="tlb-score-bar" style={{ width: `${Math.max(0, Math.min(100, total))}%` }} />}
          {total !== null && score && <ScoreEq score={score} />}
          <span className={`tlb-score-n${total === null ? " gray" : ""}`}>{scoreText(score)}</span>
        </span>
      </td>
      <CellTd label="30D vs IWM" cell={tapeCell(c, ctx)} part gstart />
      <CellTd label="Above 50d" cell={breadthCell(c)} part ratio={breadth50Ratio} />
      <CellTd label="Above 200d" cell={above200Cell(c)} ratio={breadth200Ratio} />
      <CellTd label="Keys" cell={keysCell(c)} part prefix={<KeyPips c={c} />} />
      <CellTd label="Adoption" cell={adoptionCell(c, ctx)} part />
      <CellTd label="Buyers 30d" cell={insidersCell(c)} part />
      <CellTd label="Names" cell={namesCell(c)} gstart />
      <CellTd label="7D" cell={ret7Cell(c, ctx)} />
      <CellTd label="RS leaders" cell={rsCell(c)} ratio={rsRatio} />
      {CAP_TIERS.map((tier, idx) => (
        <CellTd key={tier} label={tier} cell={capCell(c, tier)} gstart={idx === 0} />
      ))}
      <CellTd label="Armed" cell={armedCell(c)} gstart />
    </tr>
  );
});

export default function ThemeLeaderboard({ asof, onSelectThesis }: DashboardProps) {
  const [filters, setFilters] = useState<Filters>(DEFAULT_FILTERS);
  const [sort, setSort] = useState<Sort>(DEFAULT_SORT);
  const q = useThemeLeaderboard(asof);
  const data = q.data;

  const controls = useMemo(() => filterControls(data?.cards ?? []), [data]);
  const showScoredFilter = useMemo(() => hasScoredFilter(data?.cards ?? []), [data]);
  const shown = useMemo(() => (data?.cards ?? []).filter((c) => cardMatches(c, filters)), [data, filters]);
  // the score is among the cards SHOWN: a filter changes it
  const scores = useMemo(() => scoreByKey(shown), [shown]);
  const sorted = useMemo(() => sortCards(shown, sort, scores), [shown, sort, scores]);

  const onSort = useCallback((key: SortKey) => setSort((s) => nextSort(s, key)), []);
  const flip = <T,>(list: readonly T[], v: T): T[] => (list.includes(v) ? list.filter((x) => x !== v) : [...list, v]);

  if (q.isLoading || (!data && q.isFetching)) return <div className="dash-note">{SLOW}</div>;
  if (q.error && !data) return <div className="dash-note">Could not load the Theme Leaderboard.</div>;
  if (!data) return <div className="dash-note">{SLOW}</div>;

  const filtering = filtersActive(filters);
  const stale = q.isFetching && data.asof !== asof;
  const lines = workLines(data, shown, scores);

  return (
    <div className="tlb">
      <RecordStartNote empty={data.cards.every((c) => stateOf(c) === "none")} />
      <div className="dash-note tlb-framing" data-testid="tlb-framing">
        {FRAMING}
      </div>

      <div className="tlb-controls">
        {controls.states.length > 0 && (
          <span className="tlb-field" role="group" aria-label="State">
            <span className="tlb-seg-label">State</span>
            {controls.states.map((s: StateKey) => (
              <button
                key={s}
                type="button"
                className={`tlb-chip${filters.states.includes(s) ? " on" : ""}`}
                aria-pressed={filters.states.includes(s)}
                onClick={() => setFilters((f) => ({ ...f, states: flip(f.states, s) }))}
              >
                {STATE_LABEL[s]}
              </button>
            ))}
          </span>
        )}
        {controls.adoption && (
          <label className="tlb-check" title="Only cards with a SIGNAL term whose six closed months of counts are stored, so the adoption part is counted">
            <input
              type="checkbox"
              checked={filters.adoptionOnly}
              onChange={(e) => setFilters((f) => ({ ...f, adoptionOnly: e.target.checked }))}
            />
            has adoption months
          </label>
        )}
        {showScoredFilter && (
          <label className="tlb-check" title="Only cards with all five score inputs present">
            <input
              type="checkbox"
              checked={Boolean(filters.scoredOnly)}
              onChange={(e) => setFilters((f) => ({ ...f, scoredOnly: e.target.checked }))}
            />
            scored only
          </label>
        )}
        {controls.search && (
          <input
            type="search"
            className="tlb-search"
            aria-label="Search cards"
            placeholder="Search cards"
            value={filters.search}
            onChange={(e) => setFilters((f) => ({ ...f, search: e.target.value }))}
          />
        )}
        {filtering && (
          <button type="button" className="tlb-clear" onClick={() => setFilters(DEFAULT_FILTERS)}>
            clear filters
          </button>
        )}
        {(sort.key !== DEFAULT_SORT.key || sort.dir !== DEFAULT_SORT.dir) && (
          <button type="button" className="tlb-clear" onClick={() => setSort(DEFAULT_SORT)}>
            back to score
          </button>
        )}
        {(q.isFetching || stale) && <span className="dash-note">{stale ? SLOW : "updating…"}</span>}
      </div>

      <div className="dash-note tlb-work" data-testid="tlb-count">
        {plural(shown.length, "card", "cards")}
        {shown.length !== data.cards.length ? ` of ${data.cards.length.toLocaleString("en-US")}` : ""}
        {filtering ? " after the filters" : ""} · the score is among the cards shown
      </div>

      {data.cards.length === 0 ? (
        <div className="dash-note tlb-empty">
          No card is counted at this as-of ({data.live_cards} live, {data.cards_not_yet_created} created after it).
        </div>
      ) : shown.length === 0 ? (
        <div className="dash-note tlb-empty">No card passes the filters.</div>
      ) : (
        <div className="tlb-scroll">
          <table className="tlb-table">
            <thead>
              <tr className="tlb-grp-row" aria-hidden="true">
                <td className="tlb-grp tlb-grp-card">Card</td>
                <td className="tlb-grp" colSpan={2}>State &amp; score</td>
                <td className="tlb-grp tlb-gstart" colSpan={6}>Five formula parts (+ 200d)</td>
                <td className="tlb-grp tlb-gstart" colSpan={3}>Tape context</td>
                <td className="tlb-grp tlb-gstart" colSpan={5}>Cap mix (display slice)</td>
                <td className="tlb-grp tlb-gstart">Calls</td>
              </tr>
              <tr>
                {COLUMNS.map((c) => (
                  <SortTh key={c.key} col={c} sort={sort} onSort={onSort} />
                ))}
              </tr>
            </thead>
            <tbody>
              {sorted.map((c) => (
                <Row key={c.thesis_id} c={c} score={scores.get(c.thesis_id)} ctx={data} onSelectThesis={onSelectThesis} />
              ))}
            </tbody>
          </table>
        </div>
      )}

      <div className="dash-note tlb-formula" data-testid="tlb-formula">
        {FORMULA}
      </div>
      {lines.map((line, i) => (
        <div key={i} className="dash-note tlb-work">
          {line}
        </div>
      ))}
      <FlaggedNote flagged={data.flagged} title={flaggedRule("they are left out of every tape reading on this page (tape, 7D, breadth, relative strength, cap). Their Form 4 count stays.")} />
      <ul className="dash-note tlb-limits">
        {LIMITS.map((l) => (
          <li key={l}>{l}</li>
        ))}
        <li>
          Cap mix counts the counting names by approximate cap band at the as-of (nano under $50M, micro $50M to $300M,
          small $300M to $2B, mid $2B to $10B, large $10B or more): a display slice, never an input.
        </li>
      </ul>
    </div>
  );
}
