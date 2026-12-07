import { useEffect, useMemo, useState } from "react";

import { Drawer } from "../../components/Drawer";
import { EpisodeScorecard } from "../../scoreboard/EpisodeScorecard";
import { fmtDate } from "../../util/format";
import { CompanyDrawer, type CompanyDrawerSelection } from "../CompanyDrawer";
import type { DashboardProps } from "../registry";
import { RecordStartNote } from "../RecordStartNote";
import "./record-week.css";
import {
  AHEAD_SECTIONS,
  BACK_SECTIONS,
  buildWeek,
  emptyLine,
  SECTION_TITLE,
  WINDOWS,
  type SectionKey,
  type WeekRow,
  type WindowDays,
  workLine,
} from "./recordWeekView";
import { useRecordWeek } from "./useRecordWeek";

// This Week on the Record (docs/dashboards/record-week.md). Trading set: dense mono rows, hairlines, one accent on
// entry windows closing for live arms. Counts only; rows by date, never by grade or conviction.

function Row({ row, onOpen }: { row: WeekRow; onOpen: (r: WeekRow) => void }) {
  const accent = row.section === "closing" && row.phase === "armed";
  return (
    <button
      type="button"
      className={`rkw-row${accent ? " rkw-accent" : ""}`}
      data-testid="rkw-row"
      onClick={() => onOpen(row)}
      title={row.offRecord ? "an off-record decision: opens the card in the Cockpit" : "open the scorecard"}
    >
      <span className="rkw-tk">{row.ticker}</span>
      <span className="rkw-th">{row.thesisName}</span>
      <span className="rkw-dt">{fmtDate(row.date)}</span>
      <span className="rkw-what">
        {row.what}
        {row.phase && <span className="rkw-mark">{row.phase}</span>}
        {row.held && <span className="rkw-mark">you hold it</span>}
        {row.offRecord && <span className="rkw-mark">off record</span>}
        {row.notScored && <span className="rkw-mark">not scored</span>}
      </span>
      <span className="rkw-ret">
        {row.ret ? (
          <>
            <span className={row.ret.cls}>{row.ret.text}</span>
            <span className="rkw-lbl">{row.ret.label}</span>
          </>
        ) : (
          "—"
        )}
      </span>
    </button>
  );
}

function Section({
  k,
  rows,
  days,
  onOpen,
}: {
  k: SectionKey;
  rows: WeekRow[];
  days: number;
  onOpen: (r: WeekRow) => void;
}) {
  return (
    <section className="rkw-sec" data-testid={`rkw-sec-${k}`}>
      <h3 className="rkw-h">
        {SECTION_TITLE[k]} <span className="rkw-ct">{rows.length}</span>
      </h3>
      {rows.length === 0 ? (
        <div className="rkw-quiet">{emptyLine(k, days)}</div>
      ) : (
        rows.map((r) => <Row key={r.key} row={r} onOpen={onOpen} />)
      )}
    </section>
  );
}

export default function RecordWeek({ asof, onSelectThesis }: DashboardProps) {
  const { data, error } = useRecordWeek(asof);
  const [days, setDays] = useState<WindowDays>(7);
  const [openKey, setOpenKey] = useState<string | null>(null);
  const [companySel, setCompanySel] = useState<CompanyDrawerSelection | null>(null);
  const week = useMemo(() => (data ? buildWeek(data, asof, days) : null), [data, asof, days]);

  useEffect(() => {
    setOpenKey(null);
  }, [asof]);

  const open = useMemo(() => {
    if (!openKey || !week) return null;
    for (const k of [...BACK_SECTIONS, ...AHEAD_SECTIONS]) {
      const hit = week[k].find((r) => r.key === openKey);
      if (hit) return hit;
    }
    return null;
  }, [openKey, week]);

  const onOpen = (r: WeekRow) => {
    if (r.ep) setOpenKey(r.key);
    else onSelectThesis(r.thesisId, r.securityId ?? undefined);
  };

  if (error && !data) return <div className="rkw rkw-quiet">The record could not be read.</div>;
  if (!data || !week) return <div className="rkw rkw-quiet">Reading the record…</div>;

  const total = [...BACK_SECTIONS, ...AHEAD_SECTIONS].reduce((n, k) => n + week[k].length, 0);
  const ep = open?.ep ?? null;

  return (
    <div className="rkw">
      <div className="rkw-controls">
        <div className="rkw-seg" role="group" aria-label="Window length in calendar days">
          {WINDOWS.map((w) => (
            <button key={w} type="button" className={w === days ? "on" : ""} aria-pressed={w === days} onClick={() => setDays(w)}>
              {w} days
            </button>
          ))}
        </div>
        <span className="rkw-work">{workLine(asof, days)}</span>
      </div>
      <RecordStartNote empty={total === 0} />

      <div className="rkw-band">Looking back</div>
      {BACK_SECTIONS.map((k) => (
        <Section key={k} k={k} rows={week[k]} days={days} onOpen={onOpen} />
      ))}
      <div className="rkw-band">Coming due</div>
      {AHEAD_SECTIONS.map((k) => (
        <Section key={k} k={k} rows={week[k]} days={days} onOpen={onOpen} />
      ))}

      <Drawer
        open={ep != null}
        onClose={() => setOpenKey(null)}
        title={
          ep ? (
            <>
              {ep.ticker ?? "—"} <span className="sc-sub">scorecard</span>
            </>
          ) : undefined
        }
        actions={
          ep ? (
            <>
              {ep.security_id && (
                <button
                  type="button"
                  className="cd-cockpit cd-action-quiet"
                  title="Open full Company View dossier (thesis fit, scoring meters, catalysts, and cards)"
                  onClick={() => {
                    const sel = { thesisId: ep.thesis_id, nameKey: ep.security_id };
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
                  onSelectThesis(ep.thesis_id, ep.ticker ?? ep.security_id ?? undefined);
                }}
              >
                Open in Cockpit ↗
              </button>
            </>
          ) : undefined
        }
      >
        {ep && open && (
          <EpisodeScorecard
            key={`${ep.thesis_id}-${ep.security_id}-${ep.arm_date}-${asof}`}
            ep={ep}
            thesisName={open.thesisName}
            asof={asof}
            edition={data.edition.number}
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
