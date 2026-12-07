import { useLayoutEffect, useMemo, useRef, useState } from "react";

import { Drawer } from "../../components/Drawer";
import { EpisodeScorecard } from "../../scoreboard/EpisodeScorecard";
import { fmtReturn } from "../../scoreboard/rows";
import { noForwardBar } from "../../scoreboard/scorecard";
import { fmtDate } from "../../util/format";
import { CompanyDrawer, type CompanyDrawerSelection } from "../CompanyDrawer";
import { RecordStartNote } from "../RecordStartNote";
import type { DashboardProps } from "../registry";
import "./record-timeline.css";
import {
  buildAxis,
  buildGroups,
  DEFAULT_RANGE,
  effectiveRange,
  episodeTitle,
  geometry,
  groupCounts,
  inRange,
  isHolding,
  monthTicks,
  NAME_W,
  notScored,
  phaseOf,
  PX_PER_DAY,
  rangeChips,
  rangeLabel,
  startsFolded,
  xOf,
  type Axis,
  type RangeKey,
} from "./timeline";
import { useRecordTimeline, type TimelineEpisode } from "./useRecordTimeline";

// Record Timeline (docs/dashboards/record-timeline.md): every arm episode of the Scoreboard record as a bar on one
// calendar. Display only; it reads the Scoreboard's own response and draws it, and its drawer is the Scoreboard's.

const key = (e: TimelineEpisode) => `${e.thesis_id}|${e.security_id}|${e.arm_date}`;

function Bar({
  e,
  axis,
  onOpen,
  onDetail,
}: {
  e: TimelineEpisode;
  axis: Axis;
  onOpen: () => void;
  onDetail: (t: string | null) => void;
}) {
  const g = geometry(e, axis);
  if (g.segs.length === 0) return null;
  const left = xOf(axis, g.segs[0].from);
  const right = xOf(axis, g.segs[g.segs.length - 1].to);
  const title = episodeTitle(e);
  const phase = phaseOf(e);
  return (
    <>
      <button
        type="button"
        className={`rtl-bar rtl-${phase}${isHolding(e) ? " rtl-hold" : ""}`}
        data-phase={phase}
        data-open-left={g.openReason ?? undefined}
        style={{ left, width: Math.max(4, right - left) }}
        title={title}
        aria-label={`${e.ticker ?? "episode"}, ${phase}, armed ${e.arm_date}`}
        onClick={onOpen}
        onMouseEnter={() => onDetail(title)}
        onFocus={() => onDetail(title)}
        onMouseLeave={() => onDetail(null)}
        onBlur={() => onDetail(null)}
      >
        {g.segs.map((s, idx) => (
          <span
            key={s.kind}
            className={`rtl-seg rtl-${s.kind}${idx === 0 && g.openLeft ? " rtl-openleft" : ""}`}
            style={{ left: (s.from - g.segs[0].from) * PX_PER_DAY, width: Math.max(s.kind === "armed" ? 4 : 0, (s.to - s.from) * PX_PER_DAY) }}
          />
        ))}
      </button>
      {g.armUntil !== null && (
        <span
          className={`rtl-until${g.armUntil > axis.asofDay ? " rtl-later" : ""}`}
          style={{ left: xOf(axis, g.armUntil) }}
          title={`entry window ends ${e.arm_until}`}
          data-testid="rtl-until"
        />
      )}
    </>
  );
}

export default function RecordTimeline({ asof, onSelectThesis }: DashboardProps) {
  const q = useRecordTimeline(asof);
  const data = q.data;
  const [chosen, setRange] = useState<RangeKey>(DEFAULT_RANGE);
  const [folds, setFolds] = useState<Record<string, boolean>>({});
  const [detail, setDetail] = useState<string | null>(null);
  const [openKey, setOpenKey] = useState<string | null>(null);
  const [companySel, setCompanySel] = useState<CompanyDrawerSelection | null>(null);
  const scroller = useRef<HTMLDivElement>(null);

  const theses = useMemo(() => data?.theses ?? [], [data]);
  const everyEpisode = useMemo(() => theses.flatMap((t) => t.episodes), [theses]);
  const chips = useMemo(() => rangeChips(everyEpisode, asof), [everyEpisode, asof]);
  const range = effectiveRange(chosen, chips, everyEpisode, asof);
  const groups = useMemo(() => buildGroups(theses, asof, range), [theses, asof, range]);
  const shown = useMemo(() => groups.flatMap((g) => g.rows), [groups]);
  const axis = useMemo(() => buildAxis(shown, asof, range), [shown, asof, range]);
  const ticks = useMemo(() => monthTicks(axis), [axis]);
  const hidden = everyEpisode.length - everyEpisode.filter((e) => inRange(e, asof, range)).length;
  const hiddenTheses = theses.filter((t) => t.episodes.length > 0).length - groups.length;

  const isFolded = (id: string, startFolded: boolean) => folds[id] ?? startFolded;
  const allFolded = groups.length > 0 && groups.every((g) => isFolded(g.thesis.thesis_id, startsFolded(g)));
  const setAll = (folded: boolean) => setFolds(Object.fromEntries(groups.map((g) => [g.thesis.thesis_id, folded])));

  // The as-of line is the point of the page: open with it in view, toward the right, not at the left edge.
  const loaded = data !== undefined;
  useLayoutEffect(() => {
    const el = scroller.current;
    if (!el) return;
    el.scrollLeft = Math.max(0, NAME_W + xOf(axis, axis.asofDay) - el.clientWidth + 120);
  }, [loaded, range, asof, axis.startDay, axis.asofDay]);

  const open = openKey ? everyEpisode.find((e) => key(e) === openKey) ?? null : null;
  const served = data?.edition?.number ?? 0;

  if (q.isError && !data) return <div className="rtl"><div className="rtl-work">The record could not be read. Try again in a moment.</div></div>;
  if (!data) return <div className="rtl"><div className="rtl-work">Loading the record...</div></div>;

  return (
    <div className="rtl">
      <RecordStartNote empty={everyEpisode.length === 0} />
      <div className="rtl-controls">
        {chips.length > 0 && (
          <span className="rtl-chips" role="group" aria-label="Range">
            {chips.map((r) => (
              <button key={r} type="button" className={`rtl-chip${range === r ? " on" : ""}`} aria-pressed={range === r} onClick={() => setRange(r)}>
                {rangeLabel(r)}
              </button>
            ))}
          </span>
        )}
        {groups.length > 0 && (
          <button type="button" className="rtl-chip" onClick={() => setAll(!allFolded)}>
            {allFolded ? "Unfold all" : "Fold all"}
          </button>
        )}
      </div>
      <div className="rtl-work">
        Every arm episode on one calendar; what is still in play crosses the as-of line. Groups: any live episode first,
        then the newest arm date, then name (timing, never grade or conviction). Rows: newest arm first. A group with
        nothing live or cooling starts folded; its counts stay on its heading. Returns are per episode, never pooled.
      </div>
      <div className="rtl-legend">
        <span className="rtl-lg"><i className="rtl-sw rtl-live" />live (armed at the record edge)</span>
        <span className="rtl-lg"><i className="rtl-sw rtl-cooling" />cooling (closed, window running)</span>
        <span className="rtl-lg"><i className="rtl-sw rtl-final" />final (window elapsed)</span>
        <span className="rtl-lg"><i className="rtl-sw rtl-thin" />scored window</span>
        <span className="rtl-lg"><i className="rtl-sw rtl-dash" />horizon beyond the as-of</span>
        <span className="rtl-lg"><i className="rtl-sw rtl-tick" />entry window ends</span>
        <span className="rtl-lg"><i className="rtl-sw rtl-ring" />you took it</span>
        <span className="rtl-lg"><i className="rtl-sw rtl-fade" />start unknown or before the range</span>
      </div>
      <div className="rtl-detail" data-testid="rtl-detail">
        {detail ?? "Hover or focus a bar for its dates, return and close reason."}
      </div>
      {hidden > 0 && (
        <div className="rtl-work" data-testid="rtl-hidden">
          {hidden} older {hidden === 1 ? "episode" : "episodes"} outside this range ({hiddenTheses} {hiddenTheses === 1 ? "group" : "groups"}); nothing is deleted. Pick a wider range to see them.
        </div>
      )}
      {groups.length === 0 ? (
        <div className="rtl-work">No arm episodes in this range.</div>
      ) : (
        <div className="rtl-scroll" ref={scroller}>
          <div className="rtl-inner" style={{ width: NAME_W + axis.width }}>
            <div className="rtl-row rtl-axis">
              <div className="rtl-name" style={{ width: NAME_W }} />
              <div className="rtl-track" style={{ width: axis.width }}>
                {ticks.map((t) => (
                  <span key={t.day} className="rtl-tick-lbl" style={{ left: xOf(axis, t.day) }}>{t.label}</span>
                ))}
                <span className="rtl-asof-lbl" style={{ left: xOf(axis, axis.asofDay) }}>as of {fmtDate(asof)}</span>
              </div>
            </div>
            <div className="rtl-asof" style={{ left: NAME_W + xOf(axis, axis.asofDay) }} aria-hidden="true" />
            {groups.map((g) => {
              const id = g.thesis.thesis_id;
              const folded = isFolded(id, startsFolded(g));
              return (
                <section key={id} className="rtl-group" data-folded={folded}>
                  <div className="rtl-head">
                    <button type="button" className="rtl-fold" aria-expanded={!folded} onClick={() => setFolds((f) => ({ ...f, [id]: !folded }))}>
                      <span aria-hidden="true">{folded ? "▸" : "▾"}</span> {g.thesis.name}
                    </button>
                    {g.thesis.archived && <span className="rtl-quiet">archived</span>}
                    <span className="rtl-counts">{groupCounts(g)}</span>
                  </div>
                  {!folded &&
                    g.rows.map((e) => (
                      <div key={key(e)} className="rtl-row" data-testid="rtl-row">
                        <button type="button" className="rtl-name" style={{ width: NAME_W }} onClick={() => setOpenKey(key(e))}>
                          <span className="rtl-tkr">{e.ticker ?? "—"}</span>
                          <span className="rtl-sub">
                            {fmtDate(e.arm_date)}
                            {e.censored_start && " · start unknown"}
                            {e.ingest_flagged && " · ingest flag"}
                            {!notScored(e) && e.forward_return != null && !noForwardBar(e) && ` · ${fmtReturn(e.forward_return).text}`}
                          </span>
                        </button>
                        <div className="rtl-track" style={{ width: axis.width }}>
                          <Bar e={e} axis={axis} onOpen={() => setOpenKey(key(e))} onDetail={setDetail} />
                        </div>
                      </div>
                    ))}
                </section>
              );
            })}
          </div>
        </div>
      )}

      <Drawer
        open={open != null}
        onClose={() => setOpenKey(null)}
        title={open ? <>{open.ticker ?? "—"} <span className="sc-sub">scorecard</span></> : undefined}
        actions={
          open ? (
            <>
              <button
                type="button"
                className="cd-cockpit cd-action-quiet"
                title="Open full Company View dossier"
                onClick={() => {
                  const sel = { thesisId: open.thesis_id, nameKey: open.security_id };
                  setOpenKey(null);
                  setCompanySel(sel);
                }}
              >
                Company view
              </button>
              <button
                type="button"
                className="cd-cockpit"
                title="Open this company in the Cockpit"
                onClick={() => {
                  const ep = open;
                  setOpenKey(null);
                  onSelectThesis(ep.thesis_id, ep.ticker ?? ep.security_id);
                }}
              >
                Open in Cockpit ↗
              </button>
            </>
          ) : undefined
        }
      >
        {open && (
          <EpisodeScorecard
            key={`${key(open)}-${served}`}
            ep={open}
            thesisName={theses.find((t) => t.thesis_id === open.thesis_id)?.name}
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
