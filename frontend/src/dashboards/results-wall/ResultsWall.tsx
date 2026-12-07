import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router";

import type { ScoreboardThesisOut } from "../../api/hooks";
import { Drawer } from "../../components/Drawer";
import { EpisodeScorecard } from "../../scoreboard/EpisodeScorecard";
import { pathTitle } from "../../scoreboard/rows";
import { fmtDate } from "../../util/format";
import { CompanyDrawer, type CompanyDrawerSelection } from "../CompanyDrawer";
import { RecordStartNote } from "../RecordStartNote";
import type { DashboardProps } from "../registry";
import "./results-wall.css";
import { useResultsWall } from "./useResultsWall";
import {
  CAP,
  FLOOR,
  TILE_H,
  TILE_W,
  axisHalf,
  buildGroups,
  clipOf,
  notHere,
  tilePath,
  tileReturn,
  type Tile,
  type WallSort,
} from "./wall";

// The Results Wall (docs/dashboards/results-wall.md): the Scoreboard's finished arms as small multiples on one
// shared y-scale. Display only; counts, never an aggregate. Trading set look.

const NO_THESES: ScoreboardThesisOut[] = [];
const pctWords = (x: number) => `${Math.round(x * 100)}%`;
const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

function WallTile({ tile, half, onOpen }: { tile: Tile; half: number; onOpen: () => void }) {
  const { ep } = tile;
  const ret = tileReturn(tile);
  const clip = tile.notScored ? null : clipOf(tile, half);
  const geo = tile.noPath == null ? tilePath(tile.pct, half) : null;
  const reason = ep.censored_start ? "censored start" : ep.ingest_flagged ? "ingest-flagged" : null;
  return (
    <button
      type="button"
      className={`rw-tile${tile.notScored ? " rw-unscored" : ""}`}
      title={pathTitle(ep)}
      onClick={onOpen}
      data-testid="rw-tile"
    >
      <span className="rw-tk">{ep.ticker ?? "—"}</span>
      <span className={`rw-ret ${tile.notScored ? "" : ret.cls}`}>{ret.text}</span>
      {geo ? (
        <svg className="rw-svg" width={TILE_W} height={TILE_H} viewBox={`0 0 ${TILE_W} ${TILE_H}`} role="img" aria-label={`path from entry, ${tile.pct.length} bars`}>
          <line className="rw-zero" x1={0} x2={TILE_W} y1={geo.zeroY} y2={geo.zeroY} />
          <path d={geo.d} />
        </svg>
      ) : (
        <span className="rw-nopath" style={{ height: TILE_H }}>
          {tile.noPath}
        </span>
      )}
      <span className="rw-dates">
        {fmtDate(ep.arm_date)} → {fmtDate(ep.exit_date)}
      </span>
      {reason && <span className="rw-flag">not scored: {reason}</span>}
      {clip && (
        <span className="rw-flag" data-testid="rw-clip">
          {clip === "up" ? "clipped above" : clip === "down" ? "clipped below" : "clipped both ways"}
        </span>
      )}
    </button>
  );
}

export default function ResultsWall({ asof, onSelectThesis }: DashboardProps) {
  const { data, isLoading, error } = useResultsWall(asof);
  const [sort, setSort] = useState<WallSort>("recent");
  const [openKey, setOpenKey] = useState<{ thesisId: string; securityId: string; armDate: string } | null>(null);
  const [companySel, setCompanySel] = useState<CompanyDrawerSelection | null>(null);

  useEffect(() => {
    setOpenKey(null);
  }, [asof]);

  const theses = data?.theses ?? NO_THESES;
  const groups = useMemo(() => buildGroups(theses, sort), [theses, sort]);
  const half = useMemo(() => axisHalf(groups), [groups]);
  const here = useMemo(() => notHere(theses), [theses]);
  const nTiles = groups.reduce((n, g) => n + g.tiles.length, 0);
  const nNotScored = groups.reduce((n, g) => n + g.nNotScored, 0);
  const nClipped = groups.reduce((n, g) => n + g.tiles.filter((t) => !t.notScored && clipOf(t, half)).length, 0);

  const openEp =
    openKey &&
    (theses
      .find((t) => t.thesis_id === openKey.thesisId)
      ?.episodes.find((e) => e.security_id === openKey.securityId && e.arm_date === openKey.armDate) ??
      null);
  const openThesisName = openKey ? theses.find((t) => t.thesis_id === openKey.thesisId)?.name : undefined;
  const served = data?.edition?.number ?? 0;

  if (isLoading && !data) return <div className="rw"><div className="rw-empty">Reading the record…</div></div>;
  if (error != null && !data) return <div className="rw"><div className="rw-empty">The record is unavailable.</div></div>;

  return (
    <div className="rw">
      <RecordStartNote empty={nTiles === 0} />
      <div className="rw-work">
        <span>
          Finished arms only: return from the entry close to the exit close, drawn as percent from entry on one shared scale
          (±{pctWords(half)} here; never under ±{pctWords(FLOOR)}, never past ±{pctWords(CAP)}; a path beyond it is clipped and marked).
          Each tile's x-axis is its own span, not comparable between tiles.
        </span>
        <span>
          {plural(nTiles, "finished arm")} in {plural(groups.length, "group")}
          {nNotScored > 0 && `; ${nNotScored} not scored (censored start or ingest-flagged), grayed at the end of their group`}
          {nClipped > 0 && `; ${plural(nClipped, "tile")} clipped`}.
        </span>
      </div>
      <div className="rw-controls">
        <span className="rw-seg-label">Sort within a group</span>
        <button type="button" className={`rw-chip${sort === "recent" ? " on" : ""}`} aria-pressed={sort === "recent"} onClick={() => setSort("recent")}>
          newest exit first
        </button>
        <button type="button" className={`rw-chip${sort === "move" ? " on" : ""}`} aria-pressed={sort === "move"} onClick={() => setSort("move")}>
          largest move first
        </button>
        {sort === "move" && <span className="rw-formula">by absolute realized return</span>}
      </div>

      {groups.length === 0 && <div className="rw-empty">No finished arms on the record at this as-of.</div>}
      {groups.map((g) => (
        <section key={g.thesisId} className="rw-group" data-testid="rw-group">
          <h3 className="rw-head">
            <button type="button" className="rw-name" onClick={() => onSelectThesis(g.thesisId)} title="Open this card in the Cockpit">
              {g.name}
            </button>
            <span className="rw-count">
              {plural(g.tiles.length, "finished arm")}
              {g.nNotScored > 0 && `, ${g.nNotScored} not scored`}
              {g.archived && ", archived"}
            </span>
          </h3>
          <div className="rw-grid">
            {g.tiles.map((t) => (
              <WallTile
                key={`${t.ep.security_id}-${t.ep.arm_date}`}
                tile={t}
                half={half}
                onOpen={() => setOpenKey({ thesisId: g.thesisId, securityId: t.ep.security_id, armDate: t.ep.arm_date })}
              />
            ))}
          </div>
        </section>
      ))}

      <div className="rw-foot" data-testid="rw-foot">
        Not on this wall: {plural(here.live, "live arm")} and {plural(here.cooling, "cooling arm")} (closed, not yet matured)
        {here.noFinished > 0 && `; ${plural(here.noFinished, "card")} with no finished arm`}.{" "}
        <Link to={`/dashboards/record-lanes?asof=${asof}`}>Record Lanes</Link> shows them. This wall only counts:
        outcome statistics by market-cap tier live in <Link to={`/dashboards/track-record?asof=${asof}`}>Track Record</Link>.
      </div>

      <Drawer
        open={openEp != null}
        onClose={() => setOpenKey(null)}
        title={openEp ? <>{openEp.ticker ?? "—"} <span className="sc-sub">scorecard</span></> : undefined}
        actions={
          openEp ? (
            <>
              {openEp.security_id && (
                <button
                  type="button"
                  className="cd-cockpit cd-action-quiet"
                  title="Open full Company View dossier (thesis fit, scoring meters, catalysts, and cards)"
                  onClick={() => {
                    setCompanySel({ thesisId: openEp.thesis_id, nameKey: openEp.security_id });
                    setOpenKey(null);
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
                  onSelectThesis(openEp.thesis_id, openEp.ticker ?? openEp.security_id);
                }}
              >
                Open in Cockpit ↗
              </button>
            </>
          ) : undefined
        }
      >
        {openEp && (
          <EpisodeScorecard
            key={`${openEp.thesis_id}-${openEp.security_id}-${openEp.arm_date}-${asof}-${served}`}
            ep={openEp}
            thesisName={openThesisName}
            asof={asof}
            edition={served}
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
