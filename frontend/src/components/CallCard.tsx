import type { CallCardResponse } from "../api/hooks";
import { countdownOrigin, useAppClock } from "../clock";
import {
  accentVar,
  byEventDateDesc,
  byWhenDateAsc,
  CALL_HEAD,
  dayCount,
  daysFrom,
  fmtDate,
  gradeClass,
  isPastAsof,
  recomputeNote,
  RECOMPUTE_TOOLTIP,
  SETUP_STRENGTH_TOOLTIP,
  STATE_CLASS,
  verdictLabel,
} from "../util/format";
import { DecisionActions } from "./DecisionActions";
import { RailPanel } from "./RailPanel";
import { ExternalLink, safeHttpUrl } from "./ExternalLink";
import { ProvenanceSources } from "./ProvenanceSources";
import { MIXED_HISTORY_TAG, mixedHistoryTitle, triggerReadsMixedHistory } from "../cockpit/dataFlags";

type TriggerLike = NonNullable<CallCardResponse["triggers_fired"]>[number];

/** The counter-case, as a COUNT of the two lists rendered above it rather than a restatement of
 *  them. The wire's `counter_case` string is deliberately NOT read: it is assembled server-side as
 *  `"Active risk signals: " + join(labels)` + kill criteria + `"Still missing: " + join(missing)`
 *  off the SAME `active_risk` list that becomes `card.risk_signals`, so it carries nothing the card
 *  is not already showing. Measured across all 12 live theses: 8 rebuild byte-for-byte from
 *  `risk_signals` + `missing`, and the other four's remainder is a kill-criteria restatement (its
 *  own Cockpit section) plus one caveat sentence already on the Confirmation key tile above. The
 *  prose also DROPS what the rows keep — ticker, kind, event date, sources — so it was the same
 *  content, degraded, at ~7,900px of rail.
 *
 *  Phrased off the two section headings ("Risk signals", "Still missing") so it reads as a summary
 *  OF them, not a separate claim. Display arithmetic over the card's own lists — never a new fact. */
export function counterCaseSummary(risks: TriggerLike[], missing: string[]): string {
  const n = (count: number, word: string) => `${count} ${word}${count === 1 ? "" : "s"}`;
  const names = new Set(risks.map((r) => r.ticker).filter(Boolean));
  const parts: string[] = [];
  if (risks.length) {
    const across = names.size ? ` across ${n(names.size, "name")}` : "";
    parts.push(`${n(risks.length, "active risk signal")}${across}`);
  }
  if (missing.length) parts.push(`${missing.length} still missing`);
  return parts.length ? parts.join(" · ") : "No active risk signals, nothing still missing.";
}

// The rail: the opinionated, auditable call. Recomputed live at `card.asof` (the read path).
// With `thesisId` the action row wires to the operator-decisions log (the Cockpit); without it the
// card is purely presentational (tests, previews) — no dead buttons either way.
// `foreignFiler` (a single-name thesis whose sole member is a §16-exempt 20-F/40-F filer) scopes a
// sub-note under the conviction "still missing" line — the insider ingredient is structurally
// unavailable, but the key is NOT dead (a structural/theme catalyst still arms). Absent → the card is
// byte-identical (the optional-thesisId pattern); a multi-name basket never sets it (the NamePanel carries
// the per-name N/A instead).
export function CallCard({
  card,
  thesisId,
  foreignFiler,
  onSelectTicker,
  basketMembers,
  insiderHistory,
}: {
  card: CallCardResponse;
  thesisId?: string;
  foreignFiler?: { form: string } | null;
  /** Optional click handler on trigger/risk ticker pills to open that company's drawer in the Cockpit. */
  onSelectTicker?: (ticker: string) => void;
  /** Optional resolved basket members passed to DecisionActions for early-override name attribution. */
  basketMembers?: readonly { security_id: string; ticker: string }[];
  /** The steward's insider history flag per ticker (its cutoff): a Form 4 trigger or risk row fired before it
   *  carries the "may include another security's trade" tag. Absent → the card is byte-identical. */
  insiderHistory?: ReadonlyMap<string, string>;
}) {
  const cutoffOf = (ticker: string | null | undefined) =>
    ticker ? (insiderHistory?.get(ticker) ?? null) : null;
  const sc = STATE_CLASS[card.state] ?? "incub";
  const accent = accentVar(sc);
  // F1 — a recompute is a date before the server's current night (the default view is read live)
  const appClock = useAppClock();
  const { currentNight } = appClock;
  const armed = card.state === "armed";
  // Setup strength (wire `confidence`) is an Armed-state metric (§7): the backend nulls it for a not-yet
  // card, so the bar only renders when armed — a Warming card never wears the Armed card's bar.
  const conf = card.confidence == null ? null : Math.round(card.confidence * 100);
  // Newest-first (frontend-only display sort; the backend list order stays stable). Stable sort keeps
  // the per-name / conviction-before-confirmation grouping within an equal date.
  const triggers = [...(card.triggers_fired ?? [])].sort(byEventDateDesc);
  const missing = card.missing ?? [];
  const risks = [...(card.risk_signals ?? [])].sort(byEventDateDesc);
  // F2 — the clocks below are COUNTDOWNS: they count from the action day on a live view (a catalyst dated the action
  // day reads "today"), from the as-of on a past one
  const origin = countdownOrigin(card.asof, appClock);
  const armDays = daysFrom(origin, card.arm_until);
  const exitDays = daysFrom(origin, card.exit_by);
  // The catalyst surface — the dated binary events the assembler put inside the exit-by window (it keeps
  // every dated entry on or before exit_by, so a date already past rides along). Soonest first, a display
  // sort only (the wire order is the operator's authoring order); `safe_sleeve` is deliberately not read —
  // the assembler never fills it.
  const catalysts = [...(card.catalyst_surface ?? [])].sort(byWhenDateAsc);
  // The headline's entry-window flag (Q14). On an Armed card `arm_until` IS the headline member's
  // (armed_members[0]) confirmation clock, so its flag describes exactly the row drawn below. Read,
  // never re-derived: the trading-session count is the assembler's. Armed-only (#7).
  const entryClosing = armed && Boolean(card.armed_members[0]?.entry_window_closing);

  return (
    <div className={`callcard cc-${sc}`}>
      <div className="cc-head">
        <span>{CALL_HEAD[card.state] ?? "The Call"}</span>
        {card.conviction_grade && (
          <span className={`grade ${gradeClass(card.conviction_grade)}`}>
            {card.conviction_grade.toUpperCase()} SETUP
          </span>
        )}
      </div>

      <div className="cc-body">
        {/* F11 — honest loudness (#7 / WB#3): a past as-of view is a RECOMPUTE, not the immutable
            nightly calls-of-record row the Scoreboard scores. Quiet, basis-agnostic (never claims
            the roster/facts are period-accurate), and absent on the live/today card. Derived from
            card.asof alone — the same field that answers the entry/exit clocks below — so a stale
            (keepPreviousData) placeholder card is labeled for the date it actually answers, and the
            note updates the instant a scrub's new date resolves. */}
        {isPastAsof(card.asof, currentNight) && (
          <div className="cc-recompute" title={RECOMPUTE_TOOLTIP}>
            {recomputeNote(card.asof)}
          </div>
        )}
        <div className={`verdict ${sc}`}>{verdictLabel(card.verdict)}</div>
        <div className="vsub">{card.expression}</div>

        {/* the two keys — the arming model, made explicit */}
        <div className="keys">
          <Key label="Conviction" turned={card.key_conviction.turned} detail={card.key_conviction.detail} />
          <Key
            label="Confirmation"
            turned={card.key_confirmation.turned}
            detail={card.key_confirmation.detail}
            weak={card.key_confirmation.turned && card.confirmation_grade === "flip"}
          />
        </div>

        {conf !== null && (
          <div className="conf">
            <div className="conf-row">
              <span title={SETUP_STRENGTH_TOOLTIP}>Setup strength</span>
              <span style={{ color: `var(${accent})` }}>{conf}%</span>
            </div>
            <div className="conf-bar">
              <div
                className="conf-fill"
                style={{ width: `${conf}%`, background: `var(${accent})` }}
              />
            </div>
          </div>
        )}

        {triggers.length > 0 && (
          <RailPanel label="Triggers fired" count={triggers.length}>
            {triggers.map((t, i) => (
              <TriggerRow
                key={i}
                item={t}
                icon="◉"
                variant="hit"
                showGrade
                onSelectTicker={onSelectTicker}
                mixedBefore={cutoffOf(t.ticker)}
              />
            ))}
          </RailPanel>
        )}

        {missing.length > 0 && (
          <RailPanel label="Still missing" count={missing.length}>
            {missing.map((m, i) => {
              // the assembler bundles insider + structural catalyst into ONE conviction line; a foreign
              // filer scopes the note to the INSIDER half only — the key is NOT dead (a structural or theme
              // catalyst still arms). Match the assembler's literal conviction line.
              const isConviction = m.startsWith("Conviction trigger");
              return (
                <div className="trg-item miss" key={i}>
                  <span className="ic">○</span>
                  <span>
                    {m}
                    {foreignFiler && isConviction && (
                      <span className="miss-note">
                        insider-cluster conviction is structurally unavailable (foreign filer{" "}
                        {foreignFiler.form}, no Form 4); a structural or theme catalyst can still arm
                        this.
                      </span>
                    )}
                  </span>
                </div>
              );
            })}
          </RailPanel>
        )}

        {risks.length > 0 && (
          <RailPanel label="Risk signals" count={risks.length}>
            {risks.map((r, i) => (
              <TriggerRow
                key={i}
                item={r}
                icon="▲"
                variant="warn"
                showGrade={false}
                onSelectTicker={onSelectTicker}
                mixedBefore={cutoffOf(r.ticker)}
              />
            ))}
          </RailPanel>
        )}

        <div className="counter">
          <b>Counter-case</b>
          {counterCaseSummary(risks, missing)}
        </div>

        {catalysts.length > 0 && (
          <RailPanel label="Catalysts through exit-by" count={catalysts.length}>
            {catalysts.map((c) => {
              const d = daysFrom(origin, c.when_date);
              return (
                <div className={`trg-item cal${d !== null && d < 0 ? " passed" : ""}`} key={c.id}>
                  <span className="ic">◷</span>
                  <span className="trg-body">
                    {c.label}
                    {c.kind && <span className="cal-kind">{c.kind}</span>}
                  </span>
                  <span className="trg-date">
                    {c.when_date ? fmtDate(c.when_date) : (c.when_label ?? "—")}
                    {d !== null && (d >= 0 ? ` · ${dayCount(d)}` : " · passed")}
                  </span>
                </div>
              );
            })}
          </RailPanel>
        )}

        {(card.arm_until || card.exit_by) && (
          <div className="clocks">
            {card.arm_until && (
              // Armed: the entry window is an act-by deadline. Not-yet: there's no entry to act on,
              // so it's informational — the confirmation (market move) is just aging, not a go-cue.
              <div
                className={`clock-row entry${armed ? "" : " quiet"}${entryClosing ? " closing" : ""}`}
              >
                <span className="cd">{fmtDate(card.arm_until)}</span>
                <span className="x">
                  {armed ? "Entry window · confirmation clock" : "Confirmation clock"}
                  {armDays !== null &&
                    (armDays < 0
                      ? " · lapsed"
                      : armed
                        ? armDays === 0
                          ? " · act today"
                          : ` · act within ${armDays}d`
                        : armDays === 0
                          ? " · decays today"
                          : ` · decays in ${armDays}d`)}
                  {entryClosing && " · entry window closing"}
                </span>
              </div>
            )}
            {card.exit_by && (
              <div className="clock-row hold">
                <span className="cd">{fmtDate(card.exit_by)}</span>
                <span className="x">
                  Hold exit-by · conviction clock
                  {exitDays !== null && exitDays >= 0 && ` · ${dayCount(exitDays)}`}
                </span>
              </div>
            )}
          </div>
        )}

        {/* the rail is state-appropriate (inverse loudness): only Armed shows the loud primary act;
            a not-yet card shows the gate. The row is WIRED — every act / pass / override / exit is
            an append to the operator-decisions log (decision capture), never a dead button. */}
        {thesisId && <DecisionActions thesisId={thesisId} card={card} basketMembers={basketMembers} />}
        <div className="advisory">
          Advisory only — order routing never; every act, pass, and override above is a logged
          decision (the Scoreboard's operator record).
        </div>
      </div>
    </div>
  );
}

function Key({
  label,
  turned,
  detail,
  weak = false,
}: {
  label: string;
  turned: boolean;
  detail?: string | null;
  weak?: boolean;
}) {
  // `weak` = turned but only momentum-only (flip confirmation): amber, not green, so the loudest
  // element on the card doesn't overstate a starter.
  return (
    <div className={`key ${turned ? "on" : ""} ${weak ? "weak" : ""}`}>
      <div className="kh">
        <span className="dot" />
        {label}
      </div>
      <div className="kd">{detail}</div>
    </div>
  );
}

// "From your catalyst list, counted since <night>." — the night rides the entry's first source (detail.counts_from).
function yourEntryTitle(sources: TriggerLike["sources"]): string {
  const from = sources?.[0]?.detail?.counts_from;
  return typeof from === "string" ? `From your catalyst list, counted since ${fmtDate(from)}.` : "From your catalyst list.";
}

// One trigger / risk-signal row: ticker chip · label · (optional grade) · (optional source link). Triggers
// pass showGrade + the hit variant (◉); risk signals don't (warn variant, ▲). The single source for the row
// — exported so the Cockpit's per-name panel renders member triggers with the same markup.
export function TriggerRow({
  item,
  icon,
  variant,
  showGrade,
  onSelectTicker,
  mixedBefore,
}: {
  item: TriggerLike;
  icon: string;
  variant: "hit" | "warn";
  showGrade: boolean;
  onSelectTicker?: (ticker: string) => void;
  /** The company's insider history cutoff (the steward's flag): a Form 4 row fired before it is tagged. */
  mixedBefore?: string | null;
}) {
  const mixed = mixedBefore != null && triggerReadsMixedHistory(item, mixedBefore);
  // the other origin's live catalyst, shown but not counted (V2 W6d); never the link row's own "source"
  const alsoLive = (item.sources ?? []).filter((s) => s.detail?.also_live === true);
  const url = (item.sources ?? []).find((s) => !alsoLive.includes(s) && safeHttpUrl(s.url))?.url;
  return (
    <div className={`trg-item ${variant}`}>
      <span className="ic">{icon}</span>
      <div className="trg-body">
        {/* dot · ticker · grade tag · text · source — the tag LEADS the text (a trailing tag
            wrapped onto its own line under a long label), same order on the rail and the panel */}
        {item.ticker &&
          (onSelectTicker ? (
            <button
              type="button"
              className="trg-tk trg-tk-btn"
              title={`Inspect ${item.ticker}`}
              onClick={() => onSelectTicker(item.ticker!)}
            >
              {item.ticker}
            </button>
          ) : (
            <span className="trg-tk">{item.ticker}</span>
          ))}
        {showGrade && item.grade && (
          <span className={`grade ${gradeClass(item.grade)}`}>{item.grade.toUpperCase()}</span>
        )}
        {item.label}
        {url && (
          <>
            {" "}
            <ExternalLink href={url}>↗ source</ExternalLink>
          </>
        )}
        {item.origin === "operator" && (
          <span className="origin-chip" title={yourEntryTitle(item.sources ?? [])}>
            your entry
          </span>
        )}
        {mixed && (
          <span className="origin-chip mixed-history" title={mixedHistoryTitle(mixedBefore!)}>
            {MIXED_HISTORY_TAG}
          </span>
        )}
        <ProvenanceSources sources={item.sources ?? []} />
        {alsoLive.map((s, i) => (
          <div className="also-live" key={i}>
            {`Also live, not counted: ${String(s.detail.label ?? "")} (${item.origin === "operator" ? "platform data" : "your entry"})`}
            {s.url && (
              <>
                {" "}
                <ExternalLink href={s.url}>↗ source</ExternalLink>
              </>
            )}
          </div>
        ))}
      </div>
      {/* the fire/event date — muted, pinned top-right (timestamp idiom); omitted when absent */}
      {item.event_date && <span className="trg-date">{fmtDate(item.event_date)}</span>}
    </div>
  );
}
