import { type ReactNode, useState } from "react";

import { useBacktestRun, useBacktestRuns, useBacktestSweep, useBacktestSweeps } from "../api/hooks";
import { errText } from "../workbench/format";
import { BacktestLabels } from "./BacktestLabels";
import { ManifestCard } from "./ManifestCard";
import { PooledPanel } from "./PooledPanel";
import { RunLedger } from "./RunLedger";
import { RunPicker } from "./RunPicker";
import { SweepCurve } from "./SweepCurve";
import { type CurveSelection, SweepPicker } from "./SweepPicker";

// THE BACKTEST — a research surface, and nothing on it is ever the record.
//
// It is available BY DATA AVAILABILITY, with no build flag anywhere: a run is written by a CLI that
// needs the `.[replay]` extra, a stack with no store mounted (dev and sig mount the live one, prod a
// frozen archive) has no run directory, and this page then says one quiet line. The nav tab always
// renders — the `available:false` idiom hides SECTIONS, not tabs, and gating the tab would cost a
// request on every page load to answer a question this page answers itself.
//
// READING ORDER IS THE DESIGN. The five permanent labels first (what this surface is and is not), then
// the run and what produced it, then the POOLED view — the algorithm as the unit — and only then, folded
// away, the per-thesis rows. Per-thesis outcomes are the leaderboard trap: the platform is opinionated
// about timing and deferential about the idea (#4), so the thesis rows are a drill-down a reader has to
// go and get, never the headline.
//
// Nothing here writes, nothing here notifies, and no surface links INTO it: Board, Cockpit and
// Scoreboard do not know it exists. A simulated call has never been near `calls`.

type Props = {
  header?: ReactNode;
  /** The selected run, from ?run= — so a run is a shareable link. */
  runId: string | null;
  onSelectRun: (runId: string) => void;
  /** The ↗ jump from a ledger row to that name's Cockpit. */
  onSelect: (thesisId: string, nameKey?: string) => void;
};

export function Backtest({ header, runId, onSelectRun, onSelect }: Props) {
  const runsQ = useBacktestRuns();
  // The curve is picked in local state rather than in the URL: the run is the shareable unit here (a
  // curve's points each cite their run), and adding a second query parameter would make two controls
  // fight over one link. Unselected, the sweep is the latest-only file — exactly as before.
  const [curve, setCurve] = useState<CurveSelection | null>(null);
  const [sweepOpen, setSweepOpen] = useState(false);
  const handleSelectCurve = (next: CurveSelection | null) => {
    setCurve(next);
    if (next) setSweepOpen(true);
  };
  const sweepsQ = useBacktestSweeps();
  const sweepQ = useBacktestSweep(curve);
  const runs = runsQ.data?.runs ?? [];
  // No explicit pick → the newest run, which is the registry's own first row. A default rather than an
  // empty state: the operator who just finished a run should land on it.
  const selected = runId ?? runs[0]?.run_id ?? null;
  const runQ = useBacktestRun(selected);
  const run = runQ.data;
  const storeMissing = runsQ.data != null && runsQ.data.available === false;
  // A file that is there and could not be read is said in words: never an empty list, "not here" or "predates".
  const listUnread = runsQ.data?.unreadable ?? false;
  const unread = run?.unread ?? [];
  const curvesUnread = sweepsQ.data?.unreadable ?? 0;
  const curveUnread = sweepQ.data?.available === false ? (sweepQ.data.unreadable ?? 0) : 0;
  // The labels ride every numeric response; whichever is loaded serves them, and they render once.
  const labels = run?.labels?.length ? run.labels : (sweepQ.data?.labels ?? []);

  return (
    <div className="board-shell">
      {header}
      <main className="sb-body bt-body">
        <div className="sect-h">
          Backtest{" "}
          <em>
            · replaying the call algorithm over history — a recompute under chosen dials, never the
            record, never a trade signal
          </em>
        </div>

        <BacktestLabels labels={labels} />

        {runsQ.isLoading && <div className="bt-quiet">Loading…</div>}
        {runsQ.error != null && (
          <div className="note err">backtest unreachable: {errText(runsQ.error)}</div>
        )}

        {/* The normal state on a stack with no store — one quiet line, not an empty shell and not an error. */}
        {storeMissing && (
          <p className="bt-quiet">
            No backtest runs on this stack. Runs are written by the CLI (
            <code>python -m backtest.run --start … --end …</code>) in an environment carrying the
            replay extra, and this stack has no run store.
          </p>
        )}

        {listUnread && (
          <div className="note err" data-testid="bt-runs-unread">
            The run list could not be read, so no run is listed and how many there are is not known.
          </div>
        )}

        {!storeMissing && runsQ.data?.available && !listUnread && runs.length === 0 && (
          <p className="bt-quiet">The run store exists but holds no completed run yet.</p>
        )}

        {runs.length > 0 && (
          <RunPicker runs={runs} selected={selected} onSelect={onSelectRun} />
        )}

        {runQ.error != null && (
          <div className="note err">run unreachable: {errText(runQ.error)}</div>
        )}
        {run?.available === false && unread.includes("manifest") && (
          <div className="note err" data-testid="bt-run-unread">
            This run&apos;s record could not be read, so nothing about it can be shown. The run may not have
            finished, or its file is damaged.
          </div>
        )}
        {run?.available === false && !unread.includes("manifest") && (
          <p className="bt-quiet">
            That run is not on this stack — it may have been written somewhere else, or the link may be
            stale.
          </p>
        )}

        {run?.available && run.manifest && (
          <ManifestCard
            manifest={run.manifest}
            dialTrials={listUnread ? null : (runsQ.data?.dial_trials ?? {})}
          />
        )}

        {/* POOLED FIRST. A run with no pooled view was written before the nulls existed; saying so is
            the honest rendering, because the alternative is showing returns with nothing to read them
            against. */}
        {run?.available &&
          (run.pooled ? (
            <PooledPanel pooled={run.pooled} />
          ) : unread.includes("pooled") ? (
            <div className="note err" data-testid="bt-pooled-unread">
              This run&apos;s pooled view could not be read, so there is nothing on this page to read its
              returns against.
            </div>
          ) : (
            <p className="bt-quiet">
              This run has no pooled view — it predates the null models. Its episodes are below, but
              there is nothing on this page to read their returns against.
            </p>
          ))}

        {run?.available && unread.includes("episodes") && (
          <div className="note err" data-testid="bt-episodes-unread">
            This run&apos;s episode details could not be read, so an opened episode does not say how many
            names armed with it or which signal opened it.
          </div>
        )}
        {run?.available && run.ledger && (
          <RunLedger
            key={selected ?? ""}
            ledger={run.ledger}
            episodes={run.episodes ?? []}
            onSelect={onSelect}
          />
        )}
        {run?.available && !run.ledger && unread.includes("ledger") && (
          <div className="note err" data-testid="bt-ledger-unread">
            This run&apos;s episode ledger could not be read, so its episodes are not listed.
          </div>
        )}
        {run?.available && !run.ledger && !unread.includes("ledger") && (
          <p className="bt-quiet">This run carries no episode ledger — it predates the drill-down.</p>
        )}

        {curvesUnread > 0 && (
          <div className="note err" data-testid="bt-sweeps-unread">
            {curvesUnread} sweep curve file{curvesUnread === 1 ? "" : "s"} could not be read and{" "}
            {curvesUnread === 1 ? "is" : "are"} not listed.
          </div>
        )}
        {(sweepsQ.data?.sweeps ?? []).length > 0 && (
          <SweepPicker
            sweeps={sweepsQ.data?.sweeps ?? []}
            selected={curve}
            onSelect={handleSelectCurve}
          />
        )}
        {sweepQ.data?.available && (
          <SweepCurve
            sweep={sweepQ.data.sweep}
            open={sweepOpen}
            onToggle={() => setSweepOpen((o) => !o)}
            isHistorical={curve !== null}
          />
        )}
        {curveUnread > 0 && (
          <div className="note err" data-testid="bt-sweep-unread">
            {curve === null
              ? "The latest sweep curve could not be read."
              : `That curve was not found, and ${curveUnread} curve file${curveUnread === 1 ? "" : "s"} could not be read, so it may be there and damaged.`}
          </div>
        )}
        {curve != null && sweepQ.data?.available === false && curveUnread === 0 && (
          <p className="bt-quiet">
            That curve is not on this stack — it may have been written somewhere else, or the pass may
            have been pruned. The runs behind it, if they are here, are in the picker above.
          </p>
        )}
      </main>
    </div>
  );
}
