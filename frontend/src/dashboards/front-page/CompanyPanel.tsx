import { Fragment } from "react";

import { Drawer } from "../../components/Drawer";
import { fmtDate } from "../../util/format";
import { Lamp, LeftLines, Move, Pill, Sources, Spark, Who } from "./parts";
import { armedWhy, beforeWords, evidenceOf, gapWords, headline, listed, longWhy, runWords, shortName, toldAs } from "./words";
import type { CompanyOut, FrontPageOut, OnCardOut } from "./useFrontPage";

// One company's whole night: its chart, every card it changed on and every line of the record, each with the record's
// own sentence and its sources.

function placeWords(k: OnCardOut): string {
  const said: string[] = [];
  if (k.changes.includes("armed")) said.push("newly armed");
  if (k.changes.includes("no_longer_armed")) said.push("left Armed");
  if (k.changes.includes("new_watch")) said.push("new on watch");
  if (said.length === 0) said.push(k.armed ? "still armed" : "not armed");
  return said.join(", ");
}

/** The company's cards, those the record says the same of together. `says` = null when it says nothing beside the place. */
function alike(data: FrontPageOut, company: CompanyOut): { cards: OnCardOut[]; says: string | null }[] {
  const out = new Map<string, { cards: OnCardOut[]; says: string | null }>();
  for (const k of company.cards) {
    const says = k.left
      ? longWhy(k.left)
      : k.changes.includes("armed")
        ? beforeWords(k.earlier, k.lifted, data.baseline) || armedWhy(data, company, [k])
        : null;
    const key = JSON.stringify(says === null ? k.thesis_id : [says, k.left && [runWords(k.left), k.left.armed_on, k.left.left_on]]);
    const seen = out.get(key);
    if (seen) seen.cards.push(k);
    else out.set(key, { cards: [k], says });
  }
  return [...out.values()];
}

export function CompanyPanel({
  data,
  company,
  onClose,
  onOpenCompany,
}: {
  data: FrontPageOut;
  company: CompanyOut;
  onClose: () => void;
  onOpenCompany: (thesisId: string, securityId: string) => void;
}) {
  const c = company.chart;
  const told = toldAs(company);
  const evidence = evidenceOf(company, data.baseline);
  const names = (ids: readonly string[]) => ids.map((id) => shortName(data, id));
  const card = (id: string) => data.cards.find((k) => k.thesis_id === id);
  return (
    <Drawer open onClose={onClose} title={<span className="fp-paneltitle"><Who company={company} /></span>}>
      <div className="fp-page fp-panel">
        <h2 className="fp-disp">{headline(company)}</h2>
        {company.registered_name && <p className="fp-dim">{company.registered_name}</p>}
        <p className="fp-panelmove">
          <Move move={company.move} /> <span className="fp-dim">on {fmtDate(data.session)}</span>
        </p>
        <Spark company={company} w={420} h={130} label />
        {!c.gap && (
          <p className="fp-dim fp-small">
            Last {c.closes.length} closes, to {fmtDate(c.last)}.
            {told.level !== null && " Dashed line: the level the signal measures against"}
            {told.level !== null && (told.level_adjusted ? ", adjusted for a split since." : ".")}
            {told.level_gap && ` No level drawn: ${gapWords(told.level_gap)}.`}
          </p>
        )}

        <h3>On your cards</h3>
        <ul>
          {alike(data, company).map(({ cards, says }) => (
            <Fragment key={cards[0].thesis_id}>
              {cards.map((k) => (
                <li className="fp-oncard" key={k.thesis_id}>
                  <Lamp state={k.armed ? "armed" : "incubating"} left={k.left !== null} />
                  <span className="fp-oncardname">{card(k.thesis_id)?.name}</span>
                  <span className="fp-dim">{placeWords(k)}</span>
                  <button type="button" className="fp-more" onClick={() => onOpenCompany(k.thesis_id, company.security_id)}>
                    Company view
                  </button>
                </li>
              ))}
              {says && (
                <li className="fp-leftbox">
                  {cards.length > 1 && `${listed(names(cards.map((k) => k.thesis_id)))}: `}
                  {says}
                  {cards[0].left && (
                    <>
                      {" "}
                      <LeftLines data={data} cards={cards} why="none" />.
                    </>
                  )}
                </li>
              )}
            </Fragment>
          ))}
          {company.also_armed_on.map((id) => (
            <li className="fp-oncard" key={id}>
              <Lamp state="armed" />
              <span className="fp-oncardname">{card(id)?.name}</span>
              <span className="fp-dim">armed, no change tonight</span>
              <button type="button" className="fp-more" onClick={() => onOpenCompany(id, company.security_id)}>
                Company view
              </button>
            </li>
          ))}
        </ul>

        <h3>What the record says</h3>
        {evidence.length === 0 && (
          <p className="fp-dim">{data.since === "last_night" ? "No new signal this night." : `No new signal since ${fmtDate(data.baseline)}.`}</p>
        )}
        {evidence.map((e, i) => (
          <div className="fp-rec" key={i}>
            <span className="fp-chips">
              <Pill chip={e.chip} />
              <span className="fp-dim fp-small">
                {e.notes.map((n) => (e.notes.length > 1 ? `${n.says} on ${listed(names(n.thesisIds))}` : n.says)).join("; ")}
              </span>
            </span>
            <p>{e.label}</p>
            <div className="fp-src">
              {e.on && <span>{fmtDate(e.on)}</span>}
              <span>{names(e.notes.flatMap((n) => n.thesisIds)).join(", ")}</span>
              <Sources sources={e.sources} />
            </div>
          </div>
        ))}
      </div>
    </Drawer>
  );
}
