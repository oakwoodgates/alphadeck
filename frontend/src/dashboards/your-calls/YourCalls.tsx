import { useEffect, useMemo, useState, type KeyboardEvent } from "react";

import { Drawer } from "../../components/Drawer";
import { EpisodeScorecard } from "../../scoreboard/EpisodeScorecard";
import { fmtReturn } from "../../scoreboard/rows";
import { fmtDate } from "../../util/format";
import { CompanyDrawer, type CompanyDrawerSelection } from "../CompanyDrawer";
import type { DashboardProps } from "../registry";
import { RecordStartNote } from "../RecordStartNote";
import { SECTIONS, buildView, type CallRow, type SectionId } from "./callsView";
import "./your-calls.css";
import { useYourCalls } from "./useYourCalls";

// Your Calls (docs/dashboards/your-calls.md): the user's side of the record, next to what the record did.
// Display only; decisions are logged in the Cockpit. No delta, hit rate or average anywhere on the page.

function Ret({ x, inferred }: { x: number | null; inferred?: boolean }) {
  const r = fmtReturn(x);
  return (
    <span className={`yc-ret ${r.cls === "pos" ? "yc-pos" : r.cls === "neg" ? "yc-neg" : ""}`}>
      {r.text}
      {inferred && x != null && (
        <span className="yc-mark" title="a close stands in for a logged fill price">
          {" "}
          inferred
        </span>
      )}
    </span>
  );
}

function plural(n: number, one: string, many = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`;
}

function decisionWords(r: CallRow): string {
  if (r.action === "passed") return `passed ${fmtDate(r.decisionDate)}`;
  if (r.action === "took") return `took ${fmtDate(r.decisionDate)}`;
  return "no decision logged";
}

function RowView({
  r,
  onOpen,
}: {
  r: CallRow;
  onOpen: (r: CallRow) => void;
}) {
  const needs = r.section === "needs";
  const onKey = (ev: KeyboardEvent) => {
    if (ev.key === "Enter" || ev.key === " ") {
      ev.preventDefault();
      onOpen(r);
    }
  };
  return (
    <tr className="yc-row" data-testid="yc-row" tabIndex={0} onClick={() => onOpen(r)} onKeyDown={onKey}>
      <td className="yc-tk">{r.ticker ?? (r.thesisLevel ? "◇" : "—")}</td>
      <td className="yc-thesis">{r.thesisName}</td>
      <td className="yc-num">{r.kind === "span" ? `took ${fmtDate(r.armDate)}` : fmtDate(r.armDate)}</td>
      {needs ? (
        <td className="yc-num">{r.armUntil ? `entry window to ${fmtDate(r.armUntil)}` : "—"}</td>
      ) : (
        <td className="yc-num">{decisionWords(r)}</td>
      )}
      <td className="yc-num">
        {r.recordReturn != null ? <Ret x={r.recordReturn} /> : <span className="yc-dim">—</span>}{" "}
        <span className="yc-dim">
          {r.phase ?? ""}
          {r.phase ? " · " : ""}
          {r.recordNote}
        </span>
        {r.notScored && <span className="yc-mark"> · not scored</span>}
      </td>
      <td className="yc-num">
        {needs || r.action === "passed" ? (
          <span className="yc-dim">—</span>
        ) : (
          <Ret x={r.yourReturn} inferred={r.inferred} />
        )}
      </td>
      <td className="yc-stance">
        {r.stance ?? ""}
        {r.override && <span className="yc-mark"> · override</span>}
        {r.thesisLevel && <span className="yc-mark"> · thesis-level</span>}
      </td>
      <td className="yc-reason">{r.reason ?? ""}</td>
    </tr>
  );
}

function Section({
  id,
  label,
  fold,
  rows,
  onOpen,
}: {
  id: SectionId;
  label: string;
  fold: boolean;
  rows: CallRow[];
  onOpen: (r: CallRow) => void;
}) {
  const [open, setOpen] = useState(!fold);
  const needs = id === "needs";
  return (
    <section className={`yc-section${needs ? " yc-needs" : ""}`} data-testid={`yc-section-${id}`}>
      <h2 className="yc-head">
        {fold ? (
          <button
            type="button"
            className="yc-fold"
            aria-expanded={open}
            onClick={() => setOpen((v) => !v)}
          >
            <span className="yc-chev">{open ? "▾" : "▸"}</span>
            {label}
          </button>
        ) : (
          <span>{label}</span>
        )}
        <span className="yc-n">{rows.length}</span>
        {fold && !open && rows.length > 0 && <span className="yc-dim yc-hint">folded</span>}
      </h2>
      {rows.length === 0 ? (
        <div className="yc-empty">None.</div>
      ) : (
        open && (
          <div className="yc-scroll">
            <table className="yc-table">
              <thead>
                <tr>
                  <th>Ticker</th>
                  <th>Thesis</th>
                  <th>Armed</th>
                  <th>{needs ? "Window" : "Your call"}</th>
                  <th>Record</th>
                  <th>You</th>
                  <th>Stance at the take</th>
                  <th>Reason</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => (
                  <RowView key={r.key} r={r} onOpen={onOpen} />
                ))}
              </tbody>
            </table>
          </div>
        )
      )}
    </section>
  );
}

export default function YourCalls({ asof, onSelectThesis }: DashboardProps) {
  const { data, isLoading, error } = useYourCalls(asof);
  const view = useMemo(() => (data ? buildView(data) : null), [data]);
  const [openKey, setOpenKey] = useState<string | null>(null);
  const [companySel, setCompanySel] = useState<CompanyDrawerSelection | null>(null);

  useEffect(() => {
    setOpenKey(null);
  }, [asof]);

  const openRow = useMemo(() => {
    if (!openKey || !view) return null;
    for (const s of SECTIONS) {
      const hit = view.rows[s.id].find((r) => r.key === openKey);
      if (hit) return hit;
    }
    return null;
  }, [openKey, view]);

  if (error && !data) return <div className="dash-note">Could not load the record.</div>;
  if (!view || !data) return <div className="dash-note">{isLoading ? "Loading…" : "No record."}</div>;

  const jump = (r: CallRow) => onSelectThesis(r.thesisId, r.ticker ?? undefined);
  const onOpen = (r: CallRow) => (r.episode ? setOpenKey(r.key) : jump(r));
  const empty = view.total === 0;

  return (
    <div className="your-calls">
      <RecordStartNote empty={empty} />
      <div className="yc-work">
        Each arm beside what you did on it: the record's return over its window and your own, never a
        difference. Your return uses your logged fill; a close that stands in is marked inferred. {plural(view.total, "row")}.
        Decisions are logged in the Cockpit.
      </div>
      {view.voided > 0 && (
        <div className="yc-quiet">{plural(view.voided, "voided decision")} left out of every row.</div>
      )}
      {view.undecidedClosed > 0 && (
        <div className="yc-quiet">
          {plural(view.undecidedClosed, "closed arm")} with no decision logged {view.undecidedClosed === 1 ? "is" : "are"}{" "}
          not a row here; the Scoreboard lists {view.undecidedClosed === 1 ? "it" : "them"}.
        </div>
      )}
      {view.anomalies.map((a) => (
        <div key={a.thesisId} className="yc-quiet" data-testid="yc-anomaly">
          {a.thesisName}: {a.text}
        </div>
      ))}
      {SECTIONS.map((s) => (
        <Section key={s.id} id={s.id} label={s.label} fold={s.fold} rows={view.rows[s.id]} onOpen={onOpen} />
      ))}
      <Drawer
        open={openRow != null}
        onClose={() => setOpenKey(null)}
        title={openRow ? `${openRow.ticker ?? "Name"} · ${openRow.thesisName}` : undefined}
        actions={
          openRow ? (
            <>
              {openRow.episode?.security_id && (
                <button
                  type="button"
                  className="yc-cockpit"
                  title="Open the full Company View dossier"
                  onClick={() => {
                    const ep = openRow.episode!;
                    setOpenKey(null);
                    setCompanySel({ thesisId: ep.thesis_id, nameKey: ep.security_id });
                  }}
                >
                  Company view
                </button>
              )}
              <button
                type="button"
                className="yc-cockpit"
                onClick={() => {
                  const r = openRow;
                  setOpenKey(null);
                  jump(r);
                }}
              >
                Open in Cockpit ↗
              </button>
            </>
          ) : undefined
        }
      >
        {openRow?.episode && (
          <EpisodeScorecard
            key={`${openRow.key}-${asof}`}
            ep={openRow.episode}
            thesisName={openRow.thesisName}
            asof={asof}
            edition={data.edition?.number ?? null}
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
