import { Drawer } from "../../components/Drawer";
import { fmtDate } from "../../util/format";
import { Lamp, LeftLines, Move, Pill, Sources, Spark, Who } from "./parts";
import { armedWhy, beforeWords, changeWords, chipOf, gapWords, headline, longWhy, shortName, toldAs } from "./words";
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
          {company.cards.map((k) => (
            <li className="fp-oncard" key={k.thesis_id}>
              <Lamp state={k.armed ? "armed" : "incubating"} left={k.left !== null} />
              <span className="fp-oncardname">{card(k.thesis_id)?.name}</span>
              <span className="fp-dim">{placeWords(k)}</span>
              <button type="button" className="fp-more" onClick={() => onOpenCompany(k.thesis_id, company.security_id)}>
                Company view
              </button>
              {k.changes.includes("armed") && (
                <div className="fp-leftbox">
                  <p>{beforeWords(k.earlier, k.lifted, data.baseline) || armedWhy(data, company, [k])}</p>
                  {[...k.earlier, ...k.lifted].map((s, i) => (
                    <div key={i} className="fp-quote">
                      <p>{s.label}</p>
                      <div className="fp-src">
                        {s.on && <span>{fmtDate(s.on)}</span>}
                        <Sources sources={s.sources} />
                      </div>
                    </div>
                  ))}
                </div>
              )}
              {k.left && (
                <div className="fp-leftbox">
                  <p>
                    {longWhy(k.left)} <LeftLines data={data} cards={[k]} why={false} />.
                  </p>
                  {k.left.reasons.map((r, i) => (
                    <div key={i} className="fp-quote">
                      <p>{r.label}</p>
                      <div className="fp-src">
                        {r.on && <span>{fmtDate(r.on)}</span>}
                        <Sources sources={r.sources} />
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </li>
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
        {company.events.length === 0 && <p className="fp-dim">No signal on it started or stopped in this span.</p>}
        {company.events.map((e, i) => (
          <div className="fp-rec" key={i}>
            <span className="fp-chips">
              <Pill chip={chipOf(e)} />
              <span className="fp-dim fp-small">{changeWords(e, data.baseline)}</span>
            </span>
            <p>{e.label}</p>
            <div className="fp-src">
              {e.on && <span>{fmtDate(e.on)}</span>}
              <span>{e.thesis_ids.map((id) => shortName(data, id)).join(", ")}</span>
              <Sources sources={e.sources} />
            </div>
          </div>
        ))}
      </div>
    </Drawer>
  );
}
