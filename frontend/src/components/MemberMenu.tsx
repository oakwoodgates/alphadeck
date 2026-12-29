import type { CallCardResponse } from "../api/hooks";
import { fmtDate, gradeClass, verdictLabel } from "../util/format";

type Member = CallCardResponse["armed_members"][number];
type RiskWithheld = NonNullable<CallCardResponse["risk_withheld_members"]>[number];
type Reason = RiskWithheld["reasons"][number];

/** One reason as the row prints it: the effect, then the risk's own words. A de-arm drops the clause after
 *  the dash, which only restates the effect; the full label stays under Risk signals. */
export function withheldReason(r: Reason): string {
  return r.effect === "de_armed" ? `de-armed · ${r.label.split(" — ")[0]}` : `blocked · ${r.label}`;
}

// M5 Part A — the per-member ranked menu for a THEME. Calm by design (inverse loudness): loudness stays on
// the Decision Queue's single headline; this is a quiet ranked list. A single-name thesis IS its headline
// CallCard above, so the menu only earns its place when there's more than one moving name.
export function MemberMenu({
  card,
  selectedKey,
  onSelectMember,
}: {
  card: CallCardResponse;
  /** Currently inspected member key (ticker or security_id) for subtle highlight when wired in Cockpit. */
  selectedKey?: string | null;
  /** When provided, clicking any row opens that name's CompanyDrawer in place. */
  onSelectMember?: (key: string) => void;
}) {
  const armed = card.armed_members;
  const watch = card.watch_members;
  const withheld = card.risk_withheld_members ?? [];
  if (armed.length <= 1 && watch.length === 0 && withheld.length === 0) return null;

  const isSelected = (m: Pick<Member, "security_id" | "ticker">) =>
    Boolean(
      selectedKey &&
        (selectedKey === m.security_id ||
          (m.ticker && selectedKey.toLowerCase() === m.ticker.toLowerCase())),
    );

  return (
    <section className="member-menu">
      <div className="mm-h">Basket · ranked</div>
      {armed.map((m, i) => (
        <ArmedRow
          key={m.security_id}
          m={m}
          headline={i === 0}
          selected={isSelected(m)}
          onSelect={onSelectMember ? () => onSelectMember(m.ticker ?? m.security_id) : undefined}
        />
      ))}
      {watch.length > 0 && (
        <div className="mm-watch">
          <div className="mm-sub">Moving · no conviction yet — watch</div>
          {watch.map((m) =>
            onSelectMember ? (
              <button
                type="button"
                className={`mm-row mm-btn watch${isSelected(m) ? " sel" : ""}`}
                key={m.security_id}
                onClick={() => onSelectMember(m.ticker ?? m.security_id)}
              >
                <span className="mm-tk">{m.ticker ?? "◇"}</span>
                <span className="mm-note">moving, no conviction yet</span>
              </button>
            ) : (
              <div className="mm-row watch" key={m.security_id}>
                <span className="mm-tk">{m.ticker ?? "◇"}</span>
                <span className="mm-note">moving, no conviction yet</span>
              </div>
            ),
          )}
        </div>
      )}
      {withheld.length > 0 && (
        <div className="mm-withheld">
          <div className="mm-sub">Both keys in · withheld by a risk</div>
          {withheld.map((m) => {
            const content = (
              <>
                <span className="mm-tk">{m.ticker ?? "◇"}</span>
                <span className="mm-reasons">
                  {m.reasons.map((r, i) => (
                    <span className="mm-reason" key={i}>
                      {withheldReason(r)}
                    </span>
                  ))}
                </span>
              </>
            );
            return onSelectMember ? (
              <button
                type="button"
                className={`mm-row mm-btn withheld${isSelected(m) ? " sel" : ""}`}
                key={m.security_id}
                onClick={() => onSelectMember(m.ticker ?? m.security_id)}
              >
                {content}
              </button>
            ) : (
              <div className="mm-row withheld" key={m.security_id}>
                {content}
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}

function ArmedRow({
  m,
  headline,
  selected,
  onSelect,
}: {
  m: Member;
  headline: boolean;
  selected: boolean;
  onSelect?: () => void;
}) {
  const cls = `mm-row armed${headline ? " headline" : ""}${m.lapsing ? " lapsing" : ""}${
    m.theme_armed ? " theme-armed" : ""
  }${onSelect ? " mm-btn" : ""}${selected ? " sel" : ""}`;
  const content = (
    <>
      <span className="mm-tk">{m.ticker ?? "◇"}</span>
      <span className={`grade ${gradeClass(m.entry_grade)}`}>{verdictLabel(m.verdict ?? "")}</span>
      {/* M5b: armed on the THEME conviction (a fallback, capped at a starter) vs on its own signal */}
      {m.theme_armed ? (
        <span
          className="mm-theme"
          title="Armed on the theme conviction (a fallback) — capped at a starter, not its own signal"
        >
          theme
        </span>
      ) : (
        m.conviction_grade && <span className="mm-conv">{m.conviction_grade} setup</span>
      )}
      {/* Q14: the ENTRY window's own flag (few trading sessions left through arm_until) — distinct
          from `lapsing` below, which is the HOLD clock. */}
      {m.entry_window_closing && (
        <span
          className="mm-ewc"
          title="entry window closing — the last trading sessions in which this entry signal is valid"
        >
          entry window closing
        </span>
      )}
      <span className="mm-runway">
        {m.lapsing ? "hold clock closing · " : "runway to "}
        {fmtDate(m.exit_by)}
      </span>
    </>
  );
  if (onSelect) {
    return (
      <button type="button" className={cls} onClick={onSelect}>
        {content}
      </button>
    );
  }
  return <div className={cls}>{content}</div>;
}
