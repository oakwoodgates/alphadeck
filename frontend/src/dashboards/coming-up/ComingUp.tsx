import { useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router";

import { PlaybookFilter, usePlaybookFilter } from "../PlaybookFilter";
import { RecordStartNote } from "../RecordStartNote";
import type { DashboardProps } from "../registry";
import "./coming-up.css";
import { DetailPanel } from "./DetailPanel";
import { FrontView } from "./FrontView";
import { MonthWall } from "./MonthWall";
import { KindMark, type Target } from "./parts";
import { Runway } from "./Runway";
import { useComingUp, type KindGroup } from "./useComingUp";
import { viewOf } from "./view";
import { KIND_GROUPS, KIND_WORD, hideWords, longDay, plural, workWords } from "./words";

// Coming Up (docs/dashboards/coming-up.md): what is ahead on the user's cards. Three views of one read behind one
// switch, which sits in the address so Back from a card returns to the same view. Display only: a catalyst is edited
// on its card. Armed orange marks only Armed; a kind's color always comes with its icon.

type ViewKey = "front" | "runway" | "wall";
const VIEWS: readonly { key: ViewKey; label: string }[] = [
  { key: "front", label: "Coming Up" },
  { key: "runway", label: "Runway" },
  { key: "wall", label: "Month Wall" },
];
const VIEW = "view";
const NONE_OFF: ReadonlySet<KindGroup> = new Set();

export default function ComingUp({ onSelectThesis }: DashboardProps) {
  const [params, setParams] = useSearchParams();
  const at = VIEWS.find((v) => v.key === params.get(VIEW)) ?? VIEWS[0];
  const [off, setOff] = useState(NONE_OFF);
  const [text, setText] = useState("");
  const [target, setTarget] = useState<Target | null>(null);
  const pb = usePlaybookFilter();
  const q = useComingUp();
  const data = q.data;
  const view = useMemo(() => (data ? viewOf(data, { off, text, cardIds: pb.cardIds }) : null), [data, off, text, pb.cardIds]);
  const cards = useMemo(() => new Map((data?.cards ?? []).map((c) => [c.thesis_id, c])), [data]);

  const go = (key: ViewKey) =>
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        if (key === "front") next.delete(VIEW);
        else next.set(VIEW, key);
        return next;
      },
      { replace: true },
    );
  const toggle = (k: KindGroup) =>
    setOff((was) => {
      const next = new Set(was);
      if (!next.delete(k)) next.add(k);
      return next;
    });
  const clear = () => {
    setOff(NONE_OFF);
    setText("");
    pb.setSelectedId(null);
  };
  const openCard = (id: string) => onSelectThesis(id);

  if (q.isLoading) return <div className="dash-note">Loading…</div>;
  if (q.error || !data || !view) {
    return (
      <div className="dash-note" role="alert">
        Could not load Coming Up.
      </div>
    );
  }

  const hasEvents = data.entries.length > 0;
  const kinds = KIND_GROUPS.filter((k) => data.entries.some((e) => e.kind_group === k));
  return (
    <div className="cu-page cu-scroll">
      <div className="cu-wrap">
        <header className={at.key === "front" ? "cu-mast" : "cu-mast is-small"}>
          <h1>{at.label}</h1>
          <div className="cu-date">
            <b>{longDay(data.today, data.today)}</b>
            {plural(data.live_cards, "live card")}
          </div>
        </header>
        <div className="cu-controls">
          <div className="cu-seg" role="group" aria-label="View">
            {VIEWS.map((v) => (
              <button type="button" key={v.key} aria-pressed={at.key === v.key} onClick={() => go(v.key)}>
                {v.label}
              </button>
            ))}
          </div>
          {hasEvents && (
            <>
              {kinds.length > 1 && (
                <div className="cu-kinds" role="group" aria-label="Kinds shown">
                  {kinds.map((k) => (
                    <button type="button" key={k} aria-pressed={!off.has(k)} onClick={() => toggle(k)}>
                      <KindMark group={k} small />
                      <span>{KIND_WORD[k]}</span>
                    </button>
                  ))}
                </div>
              )}
              <PlaybookFilter playbooks={pb.playbooks} value={pb.selectedId} onChange={pb.setSelectedId} />
              <input type="search" className="cu-text" aria-label="Filter by card or wording" placeholder="Filter card or wording" value={text} onChange={(e) => setText(e.target.value)} />
            </>
          )}
          {q.isFetching && <span className="cu-dim">updating…</span>}
          <Link className="cu-other" to="/dashboards/catalyst-calendar">
            Catalyst Calendar, line by line
          </Link>
        </div>
        {view.filtered && (
          <p className="cu-hides" role="status">
            {hideWords(view)}{" "}
            <button type="button" className="cu-link" onClick={clear}>
              Clear filters
            </button>
          </p>
        )}

        {data.live_cards === 0 ? (
          <p className="cu-deck">No live card yet, so nothing is coming up. Catalysts are added on a card.</p>
        ) : at.key === "runway" ? (
          <Runway view={view} onOpen={setTarget} />
        ) : at.key === "wall" ? (
          <MonthWall view={view} cards={cards} onOpen={setTarget} onOpenCard={openCard} onView={go} />
        ) : (
          <FrontView view={view} cards={cards} onOpen={setTarget} onView={go} />
        )}

        <p className="cu-foot">
          {workWords(data).join(" · ")}. A passed entry window or exit-by is not listed. Everything here is as it is now: catalysts keep no history.
        </p>
        <RecordStartNote empty={data.live_cards > 0 && data.cards_without_calls >= data.live_cards} />
      </div>
      {target && <DetailPanel target={target} view={view} cards={cards} onClose={() => setTarget(null)} onOpenCard={openCard} />}
    </div>
  );
}
