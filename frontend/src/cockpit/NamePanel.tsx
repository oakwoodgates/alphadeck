import { Fragment, type ReactNode, useEffect } from "react";

import type {
  CallCardResponse,
  DecisionOut,
  MemberDataFlagsOut,
  MemberDisplaySignalsOut,
  ThesisDetail,
  TriggerRefOut,
  UserCompanyValuesOut,
} from "../api/hooks";
import { useDecisions } from "../api/hooks";
import { useAppClock, useCountdownOrigin } from "../clock";
import { TriggerRow } from "../components/CallCard";
import { DataFlagsSection, FlagWrap } from "./DataFlagMark";
import { cellFlag, insiderHistoryCutoff } from "./dataFlags";
import { DisplayHeadlineRow, DisplaySignalsSection } from "./DisplaySignalsSection";
import { Meter } from "../workbench/Meter";
import { CapText } from "../workbench/CapText";
import {
  meterValueLabel,
  originWithFiler,
  runwayCashWords,
  runwayNotApplicable,
  runwayPaceWords,
  scoredCapGap,
} from "../workbench/format";
import { lowerFirst, reasonClause } from "../components/valueWords";
import {
  businessTypeLabel,
  byEventDateDesc,
  dayCount,
  daysFrom,
  fmtDate,
  gradeClass,
  isPastAsof,
  SETUP_STRENGTH_TOOLTIP,
  supersectorLabel,
  verdictLabel,
} from "../util/format";
import type { BucketDef, BucketKey, BucketRow } from "./buckets";
import { ProvenanceSources } from "../components/ProvenanceSources";

interface Props {
  row: BucketRow;
  def: BucketDef;
  /** The thesis card — the wire's only home for a Warming name's triggers and any member's risk
   *  signals (both joins are by ticker: TriggerRefOut carries no security_id). */
  card: CallCardResponse | undefined;
  /** For the per-name slice of the decision log (same query the rail already fetched). */
  thesisId: string;
  /** The thesis's open position — shown here only when attributed to THIS name (its security_id). */
  position: ThesisDetail["position"];
  /** This name's read-only indicators (joined by security_id off the Cockpit-level query); null =
   *  nothing for this name (unresolved, or the query hasn't landed) — the section degrades quietly. */
  display: MemberDisplaySignalsOut | null;
  /** S3 — this name's data flags + split rows (joined by security_id off the Cockpit-level query); null =
   *  nothing to say (the common case) — the section renders nothing. */
  dataFlags?: MemberDataFlagsOut | null;
  /** This company's shared values (share count, cash/burn) as the user reads them, joined by security_id off the
   *  Cockpit-level read; null/absent = not loaded or none. CURRENT state: used only on the current view. */
  sharedValues?: UserCompanyValuesOut | null;
  /** Pre-fetched decisions for this thesis/member (e.g. from the single-member overlay endpoint); when omitted,
   *  the panel reads `useDecisions(thesisId)` as in the Cockpit. */
  decisions?: DecisionOut[];
  /** When true, renders inside an outer `Drawer` (omits the fixed overlay frame, its own header/close button,
   *  and its own Escape listener, which the Drawer owns). Default false = Cockpit's non-modal slide-over. */
  embedded?: boolean;
  asof: string;
  onClose: () => void;
}

/** The verdict-less buckets tell their state in words instead (the honest degrade — a Warming name
 *  has a live conviction the member lists don't carry; a Quiet one truly has nothing at this as-of). */
const STATE_LINE: Partial<Record<BucketKey, string>> = {
  warming: "Conviction fired — awaiting market confirmation.",
  risk_withheld: "Both keys in — a risk keeps it from arming.",
  watch: "Moving, no conviction yet — confirmation only.",
  quiet: "No live signals at this as-of.",
  // the two silent links — the operator's own placement; the name is on the card but not in the call
  context: "Watched for context — never counts toward the call.",
  bench: "On the bench — speculative, never counts toward the call.",
};

// HONEST authorship (Discovery cleanup S1): the tag reads who wrote the thesis-fit DESCRIPTION — a
// field is the operator's only if the operator changed it. `operator_set` is RETIRED for basket
// members (the 0035 reset re-based it; the old accept flipped authorship without changing the text —
// this map's "yours" was the third surface repeating that lie), but a stale row degrades honestly.
const AUTHOR_TAG: Record<string, string> = {
  system_drafted: "model draft",
  operator_set: "model draft", // legacy value — the text was never the operator's typing
  operator_edited: "your words",
};

/** The per-name panel — a fixed, NON-MODAL slide-over (no scrim: the table stays clickable, so
 *  switching names is one click on the next row; the table itself never unmounts). READ-ONLY by
 *  design: every value is a wire field this page already fetched — purity, focus weight and flags
 *  live on the card's Build tab. Esc / ✕ / re-clicking the row closes it. */
export function NamePanel({
  row,
  def,
  card,
  thesisId,
  position,
  display,
  dataFlags = null,
  sharedValues = null,
  decisions: preloadedDecisions,
  embedded = false,
  asof,
  onClose,
}: Props) {
  useEffect(() => {
    if (embedded) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [embedded, onClose]);

  const member = row.member;
  const call = row.call;
  const scored = row.scored;

  // This name's own triggers: the member call carries them (armed/watch tiers); a Warming name has
  // no member call, so its live firing comes from the thesis list filtered by ticker. The ticker
  // chip is stripped off each row — in a single-name panel it would be true of every line (noise).
  const own: TriggerRefOut[] =
    call && call.triggers.length > 0
      ? call.triggers
      : (card?.triggers_fired ?? []).filter((t) => t.ticker != null && t.ticker === member.ticker);
  const risks = (card?.risk_signals ?? []).filter(
    (t) => t.ticker != null && t.ticker === member.ticker,
  );

  // The operator record, per-name: the open position when it's attributed to THIS name, and the
  // decision rows logged ON this name (by security_id). Thesis-level rows (no name on the row —
  // passes, seed-era takes) stay on the rail's full log, which is also where acting and undo live:
  // the panel READS the record, it never writes it (one write surface, no divergence).
  const fetchedDecisions = useDecisions(thesisId, preloadedDecisions === undefined).data ?? [];
  const decisions = preloadedDecisions ?? fetchedDecisions;
  const myDecisions = member.security_id
    ? decisions.filter((d) => d.security_id === member.security_id)
    : [];
  const held = Boolean(position?.security_id && position.security_id === member.security_id);

  // F2 — both clocks are COUNTDOWNS: they count from the action day on a live view, the as-of on a past one
  const origin = useCountdownOrigin(asof);
  const armDays = daysFrom(origin, call?.arm_until);
  const exitDays = daysFrom(origin, call?.exit_by);
  const conf = call?.confidence == null ? null : Math.round(call.confidence * 100);

  const grades: [string, string][] = [];
  if (call?.conviction_grade) grades.push(["conviction", call.conviction_grade]);
  if (call?.confirmation_grade) grades.push(["confirmation", call.confirmation_grade]);
  if (call?.entry_grade) grades.push(["entry", call.entry_grade]);

  // identity: everything free on the wire, "—" where a field didn't resolve (never a guess). The
  // operator's per-name size weight is LABELED as such — it must never read as the signal
  // conviction beside it (the two meanings of "conviction" never cross, invariant #4).
  const weight =
    member.conviction == null
      ? "—"
      : member.conviction >= 1 && member.conviction <= 5
        ? `${"●".repeat(member.conviction)}${"○".repeat(5 - member.conviction)} ${member.conviction}`
        : String(member.conviction);
  // WHAT the company DOES — the two-level business type (leaf · super), derived server-side from
  // the SIC maps (the raw Sector cell below stays: it is the evidence behind this label, #6). An
  // ETF reads its instrument kind (a fund has no SIC); the royalty overlay rides only when true.
  const btype =
    scored?.instrument_kind === "etf"
      ? "ETF sleeve"
      : scored?.business_type
        ? `${businessTypeLabel(scored.business_type)} · ${supersectorLabel(scored.business_supersector)}` +
          (scored.royalty ? " · royalty/streaming" : "") +
          (scored.business_type_override ? " · your tag" : "")
        : "—";
  const cells: [string, ReactNode][] = [
    ["Type", btype],
    ["Segment", member.segment ?? "—"],
    ["Sector", scored?.sector ?? "—"],
    ["Exchange", scored?.exchange ?? "—"],
    ["Category", scored?.category ?? "—"],
    // WHERE the name is from — derived server-side from the SEC's own locators (the origin ladder),
    // free on the scored wire (the identity-lifecycle read). Composed with the foreign-filer tell: a
    // §16-exempt foreign filer reads "Canada · 40-F · no Form 4" (the who-and-why in one cell). "—" when
    // unknown — never a guess.
    ["Origin", originWithFiler(scored?.origin, scored?.foreign_filer_form) ?? "—"],
    // S3: the same data-flag treatment as the row's Mkt cap cell (grayed in doubt, "—" known wrong)
    [
      "Mkt cap",
      <FlagWrap key="mktcap" flag={cellFlag(dataFlags, "mktcap")}>
        <CapText value={scored?.market_cap.value} gap={scoredCapGap(scored?.market_cap)} inline />
      </FlagWrap>,
    ],
    ["Size weight (yours)", weight],
    ["Role", member.role || "—"],
  ];
  // The resolved vendor price symbol — an EXCEPTION cell, present ONLY when the name is priced under a
  // symbol other than its SEC ticker (honest loudness: the common healthy case has none, so a "—" here
  // would carry no signal). Free on the scored wire (identity_for), never a call input.
  if (scored?.price_symbol) cells.push(["Priced under", scored.price_symbol]);

  const body = (
    <>
      {!embedded && (
        <div className="np-head">
          <span className="np-tk">{member.ticker}</span>
          <span className="np-bucket">
            <span className="rowdot" />
            {def.label}
          </span>
          <button type="button" className="np-close" title="close (Esc)" onClick={onClose}>
            ✕
          </button>
        </div>
      )}
      <div className="np-co">
        {scored?.name ??
          (member.security_id ? "—" : "unresolved — no security-master link for this row")}
      </div>

      {/* the at-a-glance tape strip: every display headline, hoisted to the top part (the
          operator's read order); the full Indicators section keeps the chips/flips/basis below */}
      {(display?.signals ?? []).some((s) => s.headline) && (
        <div className="np-headlines">
          {(display?.signals ?? [])
            .filter((s) => s.headline)
            .map((s) => (
              <DisplayHeadlineRow key={s.kind} headline={s.headline!} />
            ))}
        </div>
      )}

      <div className="np-h">The call · this name</div>
      {call?.verdict ? (
        <>
          <div className="np-verdict">
            {verdictLabel(call.verdict)}
            {call.theme_armed && (
              <span
                className="np-theme"
                title="Armed on the theme conviction (a fallback) — capped at a starter, not its own signal"
              >
                theme
              </span>
            )}
          </div>
          {grades.length > 0 && (
            <div className="np-grades">
              {grades.map(([k, g]) => (
                <span key={k}>
                  {k} <span className={`grade ${gradeClass(g)}`}>{g.toUpperCase()}</span>
                </span>
              ))}
            </div>
          )}
          {conf !== null && (
            <div className="np-conf">
              <div className="row">
                <span title={SETUP_STRENGTH_TOOLTIP}>Setup strength</span>
                <span>{conf}%</span>
              </div>
              <div className="bar">
                <div className="fill" style={{ width: `${conf}%` }} />
              </div>
            </div>
          )}
        </>
      ) : (
        <div className="np-stateline">{STATE_LINE[def.key] ?? "—"}</div>
      )}
      {(call?.arm_until || call?.exit_by) && (
        <div className="np-clocks">
          {call.arm_until && (
            // entry_window_closing (Q14) rides ONLY an armed member (the assembler never sets it on
            // watch/managing), so the "closing" words can't land on a decaying confirmation clock.
            <div className={`clock-row entry${call.entry_window_closing ? " closing" : ""}`}>
              <span className="cd">{fmtDate(call.arm_until)}</span>
              <span className="x">
                {call.verdict ? "Entry window · confirmation clock" : "Confirmation clock"}
                {armDays !== null &&
                  (armDays < 0
                    ? " · lapsed"
                    : call.verdict
                      ? armDays === 0
                        ? " · act today"
                        : ` · act within ${armDays}d`
                      : armDays === 0
                        ? " · decays today"
                        : ` · decays in ${armDays}d`)}
                {call.entry_window_closing && " · entry window closing"}
              </span>
            </div>
          )}
          {call.exit_by && (
            // `lapsing` = the HOLD clock closing (the exit-by inside the freshness dial) — not the
            // entry window, which is the row above.
            <div className={`clock-row hold${call.lapsing ? " lapse" : ""}`}>
              <span className="cd">{fmtDate(call.exit_by)}</span>
              <span className="x">
                Hold exit-by · conviction clock
                {exitDays !== null &&
                  exitDays >= 0 &&
                  (call.lapsing
                    ? ` · hold clock closing · ${dayCount(exitDays)}`
                    : ` · ${dayCount(exitDays)}`)}
              </span>
            </div>
          )}
        </div>
      )}

      {held && position && (
        <>
          <div className="np-h">Position · this name</div>
          <div className="np-pos">
            Position open — entered {fmtDate(position.opened_on)}
            {position.entry_price != null && <> @ ${position.entry_price}</>}
            {position.current_price != null && <> · now ${position.current_price}</>}
          </div>
        </>
      )}

      <div className="np-h">Triggers · this name&apos;s own</div>
      {own.length > 0 ? (
        // newest-first, same idiom as the rail (frontend-only display sort)
        [...own].sort(byEventDateDesc).map((t, i) => (
          // provenance rides every row (#6); the redundant same-ticker chip is stripped
          <TriggerRow
            key={i}
            item={{ ...t, ticker: null }}
            icon="◉"
            variant="hit"
            showGrade
            mixedBefore={insiderHistoryCutoff(dataFlags)}
          />
        ))
      ) : (
        <div className="np-stateline">None live.</div>
      )}

      <div className="np-h">Risk signals · this name</div>
      {risks.length > 0 ? (
        [...risks].sort(byEventDateDesc).map((t, i) => (
          <TriggerRow
            key={i}
            item={{ ...t, ticker: null }}
            icon="▲"
            variant="warn"
            showGrade={false}
            mixedBefore={insiderHistoryCutoff(dataFlags)}
          />
        ))
      ) : (
        <div className="np-stateline">None active.</div>
      )}

      <div className="np-h">Identity</div>
      <div className="np-idgrid">
        {cells.map(([k, v]) => (
          <div className="cell" key={k}>
            <div className="k">{k}</div>
            <div className="v">{v}</div>
          </div>
        ))}
        {member.detail && (
          <div className="cell wide">
            <div className="k">Detail</div>
            <div className="v">{member.detail}</div>
          </div>
        )}
      </div>
      {scored && <ProvenanceSources sources={scored.market_cap.provenance ?? []} label="Market cap provenance" />}
      {/* #1 thin-history DATA-HEALTH flag — only when starved (honest loudness). A bar count, never a call
          input; it says the history-window reads may be unreliable, not that the call is wrong. */}
      {scored?.thin_price_history && (
        <div className="np-thinflag">
          ⚠ thin price history — history-window signals may be starved
        </div>
      )}
      {/* 0056 — a KNOWN FEED LIMITATION the operator marked in Admin (the vendor serves no history for
          the symbol; its tape builds one bar per night). A quiet note, only when marked; the reason rides
          the hover. Display-only, never a call input. */}
      {scored?.price_feed_limitation && (
        <div className="np-feednote" title={scored.price_feed_limitation}>
          price history limited: vendor serves no history
        </div>
      )}

      {/* S3 — the full data-flag reasons (with evidence, since when, what clears them) and the company's
          split rows (announced · confirmed · took effect · history corrected). Nothing renders for a name
          with neither — the common case. */}
      <DataFlagsSection member={dataFlags} />

      {member.thesis_fit && (
        <>
          <div className="np-h">Thesis fit</div>
          <div className="np-fit">
            {member.thesis_fit}
            <span className="tag">{AUTHOR_TAG[member.authored_by] ?? member.authored_by}</span>
          </div>
        </>
      )}

      {scored && (
        <>
          <div className="np-h">Scoring snapshot</div>
          <div className="np-meters">
            {(
              [
                ["Purity", "purity", false],
                ["Runway", "runway", false],
                ["Catalysts", "catalysts", false],
                ["Dilution", "dilution", true],
              ] as const
            ).map(([label, key, risk]) => {
              // the runway's year-to-date pace beside last quarter's (V2 extractor correctness PR 3): quiet, the
              // caveat only when last quarter is far off that pace
              const pace = key === "runway" ? runwayPaceWords(scored[key]) : null;
              // its cash and burn in the value's own currency, with the investment split when stored (GAP 3)
              const cash = key === "runway" ? runwayCashWords(scored[key]) : null;
              // a company a runway means nothing for (V2 C1): "n/a" and the sentence, quietly
              const na = key === "runway" ? runwayNotApplicable(scored[key]) : null;
              return (
              <Fragment key={key}><div className="np-meter-row">
                <Meter
                  label={label}
                  figure={scored[key]}
                  risk={risk}
                  title={na ?? undefined}
                  notApplicable={na != null ? "n/a" : undefined}
                />
                <span className="val">{meterValueLabel(key, scored[key])}</span>
              </div>
                {na && (
                  <div className="np-pace" data-testid="np-runway-na">
                    {na}
                  </div>
                )}
                {cash && (
                  <div className="np-pace" data-testid="np-runway-cash">
                    {cash}
                  </div>
                )}
                {pace && (
                  <div className="np-pace" data-testid="np-runway-pace">
                    {pace.ytd}
                  </div>
                )}
                {pace?.caveat && (
                  <div className="np-pace" data-testid="np-runway-caveat">
                    {pace.caveat}
                  </div>
                )}
                <ProvenanceSources sources={scored[key].provenance ?? []} label={`${label} provenance`} />
              </Fragment>
              );
            })}
          </div>
          <SharedLines scored={scored} values={sharedValues} asof={asof} />
        </>
      )}

      <DisplaySignalsSection display={display} foreignFilerForm={scored?.foreign_filer_form} />

      {myDecisions.length > 0 && (
        <>
          <div className="np-h">Decision log · this name</div>
          {/* voided rows gray with a tag — visible, never vanished (the rail's rule, kept here) */}
          {myDecisions.slice(0, 6).map((d) => (
            <div className={`np-dlog${d.voided ? " voided" : ""}`} key={d.id}>
              <b className="act">{d.action}</b>
              <span className="dt">{fmtDate(d.decision_date)}</span>
              <span className="dd">
                {[
                  d.shares != null ? `${d.shares} sh` : null,
                  d.price != null ? `@ $${d.price}` : null,
                  d.reason || null,
                  d.call_verdict ? `platform: ${d.call_verdict.replace(/_/g, "-")}` : null,
                ]
                  .filter(Boolean)
                  .join(" · ")}
                {d.voided && " · voided"}
              </span>
            </div>
          ))}
        </>
      )}

      <div className="np-note">
        {embedded
          ? "Read-only — purity, focus weight and flags live on the card's Build tab; acting, passing, and undo live in the Cockpit. Closing returns the dashboard exactly as you left it."
          : "Read-only — purity, focus weight and flags live on the card's Build tab; acting, passing, and undo live on the thesis rail. Closing returns the table exactly as you left it."}
      </div>
    </>
  );

  if (embedded) {
    return <div className={`npanel-embed ${def.cls}`}>{body}</div>;
  }

  return (
    <aside className={`npanel ${def.cls}`} aria-label={`${member.ticker} — per-name panel`}>
      {body}
    </aside>
  );
}

/** The quiet lines under the meters (V2 W5e), ONLY when they apply: what a blank meter is waiting on, read from the
 *  user's shared values. They replace the retired "N unconfirmed estimate(s)". Gray text, never an alert: a name with
 *  "no value yet" is the common case until the platform's backfill runs, not a to-do. They describe the CURRENT state,
 *  so on a dated (as-of) view there are none: today's state never explains an old blank meter. */
function SharedLines({
  scored,
  values,
  asof,
}: {
  scored: NonNullable<BucketRow["scored"]>;
  values: UserCompanyValuesOut | null;
  asof: string;
}) {
  const { currentNight } = useAppClock();
  if (isPastAsof(asof, currentNight)) return null;
  const lines: string[] = [];
  if (values) {
    for (const [title, v] of [
      ["Share count", values.shares],
      ["Cash", values.cash_burn],
    ] as const) {
      if (v.state === "awaiting_steward") lines.push(`${title}: awaiting the steward`);
      else if (v.state === "no_value" && v.reason !== "cash-generative")
        lines.push(`${title}: no value yet (${reasonClause(v)})`);
      else if (v.pending) lines.push(`${title}: ${lowerFirst(v.pending.line)}`);
    }
  }
  // a fund has no purity; a set purity needs no line
  if (scored.instrument_kind !== "etf" && scored.purity.value == null)
    lines.push("Purity: not set yet (yours to set on the card's Build tab)");
  if (lines.length === 0) return null;
  return (
    <div className="np-shared">
      {lines.map((l) => (
        <div key={l}>{l}</div>
      ))}
    </div>
  );
}
