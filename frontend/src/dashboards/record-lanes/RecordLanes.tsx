import { useMemo, useState, type KeyboardEvent } from "react";
import { Link, useInRouterContext } from "react-router";

import { Drawer } from "../../components/Drawer";
import { dashboardPath } from "../../nav";
import { EpisodeScorecard } from "../../scoreboard/EpisodeScorecard";
import { episodeBadges, fmtReturn, operatorLine, returnLabel } from "../../scoreboard/rows";
import { noForwardBar } from "../../scoreboard/scorecard";
import { CompanyDrawer, type CompanyDrawerSelection } from "../CompanyDrawer";
import type { DashboardProps } from "../registry";
import { RecordStartNote } from "../RecordStartNote";
import {
  buildLanes,
  flatten,
  groupByThesis,
  phaseOf,
  trackOf,
  type LaneRow,
} from "./lanes";
import "./record-lanes.css";
import { useRecordLanes } from "./useRecordLanes";

// Record Lanes (docs/dashboards/record-lanes.md): the Scoreboard's episodes regrouped by lifecycle phase.
// Trading-set look; one accent, for live arms only (invariant 7). Display only: it computes nothing.

// Only the rare exceptions keep a badge; OPEN, MATURED and the close reason are the phase word now.
const KEPT_BADGES = new Set(["CENSORED", "INGEST", "TAPE ENDS"]);

const TRACK_W = 96;
const TRACK_H = 14;
const PAD = 3;

function Track({ row, asof }: { row: LaneRow; asof: string }) {
  const t = trackOf(row.ep, asof);
  const x = (f: number) => PAD + f * (TRACK_W - 2 * PAD);
  const mid = TRACK_H / 2;
  const tick = (f: number | null, cls: string) =>
    f === null ? null : <line className={cls} x1={x(f)} x2={x(f)} y1={mid - 3} y2={mid + 3} />;
  return (
    <svg
      className="rl-track"
      width={TRACK_W}
      height={TRACK_H}
      viewBox={`0 0 ${TRACK_W} ${TRACK_H}`}
      role="img"
      aria-label="arm, entry window end and exit-by on one axis, with the as-of"
      data-testid="rl-track"
    >
      <line className="rl-track-axis" x1={x(t.arm)} x2={x(t.exit ?? t.until ?? t.asof)} y1={mid} y2={mid} />
      {tick(t.arm, "rl-tick")}
      {tick(t.until, "rl-tick")}
      {tick(t.exit, "rl-tick")}
      <circle className="rl-asof" cx={x(t.asof)} cy={mid} r={2.5} />
    </svg>
  );
}

function Row({ row, asof, muted, onOpen }: { row: LaneRow; asof: string; muted: boolean; onOpen: (r: LaneRow) => void }) {
  const e = row.ep;
  const phase = phaseOf(e, asof);
  const ret = fmtReturn(noForwardBar(e) ? null : e.forward_return);
  const dec = operatorLine(e);
  const badges = episodeBadges(e).filter((b) => KEPT_BADGES.has(b.label));
  const open = () => onOpen(row);
  const onKey = (ev: KeyboardEvent) => {
    if (ev.key === "Enter" || ev.key === " ") {
      ev.preventDefault();
      open();
    }
  };
  return (
    <div
      className={`rl-row${muted ? " rl-muted" : ""}`}
      role="button"
      tabIndex={0}
      data-testid="rl-row"
      onClick={open}
      onKeyDown={onKey}
    >
      <span className="rl-ticker">{e.ticker ?? "—"}</span>
      <span className="rl-thesis">
        {row.thesisName}
        {row.archived && <span className="rl-archived"> archived</span>}
      </span>
      <span className={`rl-phase${phase.live ? " rl-live" : ""}`} title={phase.title}>
        <span className="rl-word">{phase.word}</span> {phase.clock}
      </span>
      <Track row={row} asof={asof} />
      <span className="rl-ret">
        <span className={`rl-num ${ret.cls}`}>{ret.text}</span> <span className="rl-retword">{returnLabel(e)}</span>
      </span>
      <span className="rl-dec" title={dec.kind === "none" ? undefined : dec.text}>
        {dec.text}
        {dec.ret && dec.ret.text !== "—" && <span className={`rl-num ${dec.ret.cls}`}> {dec.ret.text}</span>}
      </span>
      <span className="rl-badges">
        {badges.map((b) => (
          <span key={b.label} className="rl-badge" title={b.title}>
            {b.label}
          </span>
        ))}
      </span>
    </div>
  );
}

function FoldHead({ label, n, open, onToggle, id }: { label: string; n: number; open: boolean; onToggle: () => void; id: string }) {
  return (
    <button type="button" className="rl-fold" aria-expanded={open} aria-controls={id} onClick={onToggle}>
      <span className="rl-lane-name">{label}</span> <span className="rl-n">{n}</span>
      <span className="rl-fold-hint">{open ? "hide" : "show"}</span>
    </button>
  );
}

export default function RecordLanes({ asof, onSelectThesis }: DashboardProps) {
  const { data, isLoading, error } = useRecordLanes(asof);
  const inRouter = useInRouterContext();
  const [openKey, setOpenKey] = useState<string | null>(null);
  const [companySel, setCompanySel] = useState<CompanyDrawerSelection | null>(null);
  const [foldFinal, setFoldFinal] = useState(false);
  const [foldNotScored, setFoldNotScored] = useState(false);

  const rows = useMemo(() => flatten(data?.theses ?? []), [data]);
  const lanes = useMemo(() => buildLanes(rows, asof), [rows, asof]);
  const finalGroups = useMemo(() => groupByThesis(lanes.final), [lanes.final]);
  const openRow = openKey ? (rows.find((r) => r.key === openKey) ?? null) : null;
  const openEp = openRow?.ep ?? null;
  const open = (r: LaneRow) => setOpenKey(r.key);

  if (isLoading && !data) return <div className="rl rl-quiet">Loading the record…</div>;
  if (error) return <div className="rl rl-quiet">The record could not be loaded.</div>;

  const nowHead = <span className="rl-lane-name">Now</span>;

  return (
    <div className="rl" data-testid="rl">
      <RecordStartNote empty={rows.length === 0} />
      <div className="rl-work" data-testid="rl-work">
        The Scoreboard&apos;s episodes at {asof}, one lane each by phase. Now is ordered by the soonest-closing entry
        window; days are calendar days from the as-of. Folds hide rows, they never drop them.
      </div>

      <section className="rl-lane rl-lane-now" aria-label="Now">
        <h2 className="rl-head">
          {inRouter ? (
            <Link className="rl-headlink" to={dashboardPath("hot-board", asof)} title="Open the Hot Board">
              {nowHead}
            </Link>
          ) : (
            nowHead
          )}{" "}
          <span className="rl-n" data-testid="rl-count-now">{lanes.now.length}</span>
          <span className="rl-sub">armed at the record edge, and positions you still hold</span>
        </h2>
        {lanes.now.length === 0 ? (
          <div className="rl-quiet">Nothing armed or held at this as-of.</div>
        ) : (
          lanes.now.map((r) => <Row key={r.key} row={r} asof={asof} muted={false} onOpen={open} />)
        )}
      </section>

      <section className="rl-lane" aria-label="Cooling">
        <h2 className="rl-head">
          <span className="rl-lane-name">Cooling</span> <span className="rl-n" data-testid="rl-count-cooling">{lanes.cooling.length}</span>
          <span className="rl-sub">no longer armed, return still counting until exit-by</span>
        </h2>
        {lanes.cooling.length === 0 ? (
          <div className="rl-quiet">None at this as-of.</div>
        ) : (
          lanes.cooling.map((r) => <Row key={r.key} row={r} asof={asof} muted={false} onOpen={open} />)
        )}
      </section>

      <section className="rl-lane" aria-label="Final">
        <h2 className="rl-head rl-head-fold" data-testid="rl-count-final" data-n={lanes.final.length}>
          <FoldHead label="Final" n={lanes.final.length} open={foldFinal} onToggle={() => setFoldFinal((v) => !v)} id="rl-final" />
          <span className="rl-sub">matured, grouped by thesis</span>
        </h2>
        {foldFinal && (
          <div id="rl-final">
            {finalGroups.length === 0 && <div className="rl-quiet">None at this as-of.</div>}
            {finalGroups.map((g) => (
              <div key={g.thesisId} className="rl-group">
                <div className="rl-group-head">
                  {g.name}
                  {g.archived && <span className="rl-archived"> archived</span>} <span className="rl-n">{g.rows.length}</span>
                </div>
                {g.rows.map((r) => (
                  <Row key={r.key} row={r} asof={asof} muted onOpen={open} />
                ))}
              </div>
            ))}
          </div>
        )}
      </section>

      <section className="rl-lane" aria-label="Not scored">
        <h2 className="rl-head rl-head-fold" data-testid="rl-count-notscored" data-n={lanes.notScored.length}>
          <FoldHead label="Not scored" n={lanes.notScored.length} open={foldNotScored} onToggle={() => setFoldNotScored((v) => !v)} id="rl-notscored" />
          <span className="rl-sub">closed, censored or ingest-flagged</span>
        </h2>
        {foldNotScored && (
          <div id="rl-notscored">
            {lanes.notScored.length === 0 && <div className="rl-quiet">None at this as-of.</div>}
            {lanes.notScored.map((r) => (
              <Row key={r.key} row={r} asof={asof} muted onOpen={open} />
            ))}
          </div>
        )}
      </section>

      <Drawer
        open={openEp != null}
        onClose={() => setOpenKey(null)}
        title={
          openEp ? (
            <>
              {openEp.ticker ?? "—"} <span className="sc-sub">scorecard</span>
            </>
          ) : undefined
        }
        actions={
          openEp ? (
            <>
              {openEp.security_id && (
                <button
                  type="button"
                  className="cd-cockpit cd-action-quiet"
                  title="Open the full Company View dossier"
                  onClick={() => {
                    const sel = { thesisId: openEp.thesis_id, nameKey: openEp.security_id };
                    setOpenKey(null);
                    setCompanySel(sel);
                  }}
                >
                  Company view
                </button>
              )}
              <button
                type="button"
                className="cd-cockpit"
                title="Open this company in the Cockpit"
                onClick={() => {
                  setOpenKey(null);
                  onSelectThesis(openEp.thesis_id, openEp.ticker ?? openEp.security_id ?? undefined);
                }}
              >
                Open in Cockpit ↗
              </button>
            </>
          ) : undefined
        }
      >
        {openEp && openRow && (
          <EpisodeScorecard
            key={openRow.key}
            ep={openEp}
            thesisName={openRow.thesisName}
            asof={asof}
            edition={data?.edition.number ?? null}
          />
        )}
      </Drawer>

      {companySel && (
        <CompanyDrawer
          selection={companySel}
          asof={asof}
          onClose={() => setCompanySel(null)}
          onSwitchCard={(thesisId, nameKey) => setCompanySel({ thesisId, nameKey })}
          onOpenCockpit={(thesisId, nameKey) => {
            setCompanySel(null);
            onSelectThesis(thesisId, nameKey ?? undefined);
          }}
        />
      )}
    </div>
  );
}
