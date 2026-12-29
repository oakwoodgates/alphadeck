import { useEffect, useState, type ReactNode } from "react";
import { Link, useLocation, useSearchParams } from "react-router";

import type {
  AdminLateOnlyNightOut,
  AdminMissingCloseOut,
  AdminMissingClosesOut,
  AdminRunOut,
  AdminSplitDefectOut,
  AdminSplitSettledOut,
  AdminStaleTapeOut,
  AdminStatusPart,
} from "../api/hooks";
import {
  useAdminIssues,
  useAdminRuns,
  useAdminStatus,
  useBackupJob,
  useBackups,
  useCreateBackup,
  useDailyRunJob,
  useStartDailyRun,
} from "../api/hooks";
import { ASOF, COMPANY, adminTabPath, scoreboardPath, validAsof } from "../nav";
import { hoursLate } from "../scoreboard/late";
import { errText } from "../workbench/format";
import { InsiderAmendments } from "./InsiderAmendments";
import { InsiderHistoryFlags } from "./InsiderHistoryFlags";
import { InsiderHolds } from "./InsiderHolds";
import { FailingFetches } from "./FailingFetches";
import { IssuesTab, openIssueCount } from "./IssuesTab";
import { SkippedFilings } from "./SkippedFilings";
import { NightlyIssuesBlock, NoSecFactsLine } from "./NightlyIssues";
import { ModelRouting } from "./ModelRouting";
import { Onboarding } from "./Onboarding";
import { CompanyListConflicts } from "./CompanyListConflicts";
import { useAdminOwed, type OwedQueue } from "./owed";
import { MassiveLine, PriceFeedRepairs, repairHandledIds } from "./PriceFeedRepairs";
import { DataFlagList } from "./DataFlagList";
import { FactCoverage } from "./FactCoverage";
import { FactsPanel } from "./FactsPanel";
import { useShowAll } from "./fold";
import { QueueDecisions } from "./QueueDecisions";
import { SharedFacts } from "./SharedFacts";
import { SplitList } from "./SplitList";
import { StaleCompanies } from "./StaleCompanies";
import { RunGapLine } from "./RunGapLine";
import { TapeCrossCheck } from "./TapeCrossCheck";
import { Users } from "./Users";
import { ADMIN_DEFAULT_TAB, ADMIN_TABS, adminTabLabel, isAdminTab, type AdminTab } from "./tabs";

interface Props {
  header?: ReactNode;
  /** The active tab's slug (App.tsx's AdminRoute reads it from the URL); an unknown one shows the first tab. */
  tab?: string;
  /** Choosing another tab; App.tsx pushes its URL. */
  onSelectTab?: (slug: AdminTab) => void;
}

/** UTC artifact stamp -> a compact readable form ("2026-07-20 22:30Z"). */
const fmtStamp = (iso: string) => iso.replace("T", " ").slice(0, 16) + "Z";

const fmtDur = (s: number) => (s >= 90 ? `${Math.round(s / 60)} min` : `${Math.round(s)}s`);

/** Bytes -> a compact human size ("512 B" / "3.4 KB" / "18.0 MB"). */
const fmtBytes = (n: number) => {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
};

/** A UTC ISO instant -> a compact "how long ago" ("40s" / "12 min" / "3h" / "2d"); "recently" if
 *  unparseable. The last-snapshot line uses it; the exact stamp still shows in the list. */
const fmtAge = (iso: string) => {
  const then = Date.parse(iso);
  if (Number.isNaN(then)) return "recently";
  const secs = Math.max(0, (Date.now() - then) / 1000);
  if (secs < 90) return `${Math.round(secs)}s`;
  if (secs < 5400) return `${Math.round(secs / 60)} min`;
  if (secs < 129600) return `${Math.round(secs / 3600)}h`;
  return `${Math.round(secs / 86400)}d`;
};

/** O5 — did some of the run's EDGAR pull ATTEMPTS fail to complete? Only then is the completed count worth
 *  showing beside the attempts (honest loudness: equal on a healthy night). False on a pre-O5 artifact. */
const fetchesFailed = (run: AdminRunOut) =>
  run.edgar_fetches_completed != null && run.edgar_fetches_completed !== run.edgar_fetches;

/** One run's counts, the artifact's own vocabulary — shared by the last-run line, the run-now result,
 *  and (column-by-column) the history table. */
function RunSummaryLine({ run }: { run: AdminRunOut }) {
  return (
    <span className="adm-runline">
      asof <b>{run.asof}</b> ({run.mode}) — {run.appended} appended · {run.unchanged} unchanged
      {run.withheld > 0 && <> · {run.withheld} withheld</>}
      {run.errored > 0 && <> · {run.errored} errored</>}
      {run.transitions > 0 && <> · {run.transitions} transitions</>}
      {/* M2 — a catch-up left these alone: their on-time call-of-record already stood */}
      {(run.skipped ?? 0) > 0 && <> · {run.skipped} skipped (on-time row stands)</>} ·{" "}
      {run.edgar_fetches} EDGAR fetches
      {/* O5 — the freeze verdict reads the COMPLETED pulls; shown only when some attempts failed */}
      {fetchesFailed(run) && <> ({run.edgar_fetches_completed} completed)</>} ·{" "}
      {fmtDur(run.duration_s)}
      {/* the fundamentals refresh is a passenger: plain counts, only when nonzero (WB#3); what it paged is a
       *  problems line, like the other benign items */}
      {((run.fundamentals_refresh?.new ?? 0) > 0 || (run.fundamentals_refresh?.known ?? 0) > 0) && (
        <>
          {" "}
          · fundamentals refresh failures: {run.fundamentals_refresh?.new ?? 0} new ·{" "}
          {run.fundamentals_refresh?.known ?? 0} known
        </>
      )}
      {(run.fundamentals_refresh?.thesis_errors ?? 0) > 0 && (
        <> · {run.fundamentals_refresh?.thesis_errors} thesis fundamentals step(s) failed</>
      )}
      {/* the passenger legs after the artifact that raised or reported item errors: named only when any did */}
      {(run.passenger_failures ?? []).length > 0 && (
        <>
          {" "}
          · passenger leg(s) failed:{" "}
          {(run.passenger_failures ?? [])
            .map((p) => (p.raised ? `${p.leg} (raised)` : `${p.leg} (${p.errors} item errors)`))
            .join(", ")}
        </>
      )}
      {(run.passenger_failures_unreadable ?? 0) > 0 && (
        <> · {run.passenger_failures_unreadable} more passenger leg failure(s) could not be read</>
      )}
      {/* X5 — the WHOLE pass (the legs after the per-thesis loop included) and the leg it spent the most
       *  time in; plain text, never styled (a measurement, not news), absent on a pre-X5 artifact */}
      {run.pass_total_s != null && (
        <>
          {" "}
          · whole pass {fmtDur(run.pass_total_s)}
          {run.top_leg != null && run.top_leg_s != null && (
            <>
              {" "}
              · slowest leg {run.top_leg} {fmtDur(run.top_leg_s)}
            </>
          )}
        </>
      )}
    </span>
  );
}

/** One stopped-FEED block: the loud count line, the rows (each naming WHICH name, WHEN it last had data,
 *  and under which thesis), and one sub-line saying what goes dark and what to do about it.
 *
 *  ONE component, rendered once per feed kind, because the rows are identical in shape while the copy is
 *  genuinely different: a dead price tape is usually a vendor symbol to point at, a dead fund-shares
 *  sample is a fund/ticker/source question. Rendered by its caller ONLY when its own partition is
 *  non-empty — "no stale fund tapes" is the normal night on an all-equity basket, and a block true of
 *  nothing carries no information (honest loudness). A row with no ticker still renders, by id (#9). */
function StaleFeedBlock({
  rows,
  testId,
  headline,
  edgeNoun,
  note,
}: {
  rows: AdminStaleTapeOut[];
  testId: string;
  headline: ReactNode;
  edgeNoun: string;
  note: ReactNode;
}) {
  return (
    <div className="adm-stale" data-testid={testId}>
      <div className="adm-line adm-loud">{headline}</div>
      <ul className="adm-problems">
        {rows.map((t) => (
          <li key={`${t.kind}:${t.security_id}`}>
            <b>{t.ticker ?? t.security_id}</b> — last {edgeNoun} {t.edge ?? "never"} · {t.thesis}
            {/* T1 — a rename-starved tape: EDGAR lists the company under other symbols. Shown so the
                repair is on the row (point the price symbol at the new listing); never adopted. Only
                on the minority that carries it — a marker true of every row would be noise (WB#3). */}
            {t.renamed && (
              <span data-testid="adm-renamed">
                {" "}
                · renamed — EDGAR lists {(t.edgar_tickers ?? []).join(", ") || "another symbol"}
              </span>
            )}
            {/* Massive.com's word on the symbol: quiet evidence, absent until a pass has read it */}
            <MassiveLine m={t.massive_ref} />
          </li>
        ))}
      </ul>
      <div className="adm-sub">{note}</div>
    </div>
  );
}

/** The CLOSED tapes (G5b/T1) — names that stopped trading (delisted / acquired / deregistered), detected
 *  deterministically from a SEC delisting form (Form 25 / 25-NSE / 15-12B / 15-12G) filed NEAR the tape's
 *  last bar, on a company EDGAR no longer lists under a different symbol. QUIET on purpose (no
 *  `adm-loud`, muted text): a closed tape is an EXPECTED event, not a feed gap — its price tape correctly
 *  ends and needs no repair, so shouting it would be noise (honest loudness, #7/WB#3). It is still SHOWN,
 *  never dropped (#9): the operator sees which names left the market and when. Each row names the name, when
 *  it stopped trading (the delisting-form filing date), its last bar, and the thesis. Rendered by its caller
 *  only when there is at least one closed tape. */
function ClosedTapeBlock({ rows }: { rows: AdminStaleTapeOut[] }) {
  return (
    <div className="adm-stale adm-closed" data-testid="adm-closed-tapes">
      <div className="adm-line adm-quiet">
        <b>{rows.length}</b> price tape(s) closed — the name stopped trading (delisted, acquired, or
        deregistered per a SEC delisting form filed near its last bar), so the tape correctly ends and
        needs no repair
      </div>
      <ul className="adm-problems">
        {rows.map((t) => (
          <li key={`closed:${t.security_id}`}>
            <b>{t.ticker ?? t.security_id}</b> — stopped trading {t.closed_at ?? "unknown"} · last
            bar {t.edge ?? "never"} · {t.thesis}
          </li>
        ))}
      </ul>
    </div>
  );
}

/** An instant the server sends in MARKET time (the late-only rows carry ET's offset) -> its wall clock,
 *  "2026-10-13 17:05 ET": the stamp as the operator would have read it that day. Zone-free on purpose —
 *  the server already chose the zone, so the browser's own never enters. */
const fmtMarketWall = (iso: string) => `${iso.slice(0, 16).replace("T", " ")} ET`;

/** The LATE-ONLY thesis-nights (operator decision 2026-10-17): a (thesis, night) holding a LATE row —
 *  recorded at/after the next weekday's 06:00 ET EDGAR open — and NO row the Scoreboard would score (no
 *  on-time or daytime row). The coverage readout counts the late row as covering the night (the pass did
 *  record it), while the Scoreboard sets late rows aside (L1: they never define an episode), so there the
 *  night is a gap. Without this line Admin would say "covered" where the Scoreboard shows a hole. QUIET and
 *  informational (honest loudness, #7/WB#3): never loud, never a cron alarm, never the verdict, never
 *  paged — and distinct from the backfilled line, because a reconstructed row is its own marker. Each row
 *  names the thesis, its night, and when it was recorded (and how far past the EDGAR open). Rendered by its
 *  caller only when there is one: a line true of no night carries no information. */
function LateOnlyBlock({ rows }: { rows: AdminLateOnlyNightOut[] }) {
  return (
    <div data-testid="adm-late-only">
      <div className="adm-line adm-quiet">
        {rows.length} thesis-night(s) recorded only late — set aside on the Scoreboard (late rows never
        define an episode)
      </div>
      <ul className="adm-problems adm-quietrows">
        {rows.map((n) => (
          <li key={`${n.thesis_id}:${n.asof}`}>
            <b>{n.thesis_name}</b> — night {n.asof} · recorded {fmtMarketWall(n.recorded_at)} (
            {hoursLate(n)} h past the EDGAR open
            {n.n_rows > 1 ? `; ${n.n_rows} late rows` : ""})
          </li>
        ))}
      </ul>
      <div className="adm-sub">
        A late row still counts as recording its night here (the pass did record it), so these never
        make a night partial. The Scoreboard names them in its "late-recorded nights" line, whose toggle
        scores them:{" "}
        <a className="adm-link" href={scoreboardPath(null)}>
          Scoreboard →
        </a>
      </div>
    </div>
  );
}

const SPLIT_KIND: Record<string, string> = {
  island: "island — bars on another basis than both neighbors",
  cliff: "cliff — a reverse split the history before it never got",
  flap: "flap — the vendor flipped these bars' basis and back",
};

/** The SPLIT-BASIS defects (T4): basket names whose STORED price tape mixes two split bases, found by
 *  the nightly monitor (`pipeline/split_basis.py`). Flag only — nothing here changes a call — but a mixed
 *  basis can read as a fake +1,800% breakout, so the operator should see it before trusting that name's
 *  price triggers. Loud like the stopped feeds (a clean tape is the norm, so a defect is the exception);
 *  rendered by its caller only when there is one. Each row names the name, the kind, the step (x20 for
 *  a 1-for-20 split), the newest affected bars, and marks the ones that pass paged as NEW. */
function SplitDefectBlock({
  rows,
  newly,
  asof,
}: {
  rows: AdminSplitDefectOut[];
  newly: string[];
  asof: string;
}) {
  return (
    <div className="adm-stale" data-testid="adm-split-defects">
      <div className="adm-line adm-loud">
        <b>{rows.length}</b> split-basis defect(s) on stored price tapes
      </div>
      <ul className="adm-problems">
        {rows.map((d) => {
          const who = d.ticker ?? d.security_id;
          // the newest three affected bars; `events` is the full count (the wire carries at most 12)
          const shown = d.dates.slice(-3);
          const extra = d.events - shown.length;
          // a label that paged tonight reads "<who> <kind> x<factor> (<date>)" (the backend's one format)
          const isNew = newly.some((l) => l.startsWith(`${who} ${d.kind} `));
          return (
            <li key={`${d.kind}:${d.security_id}`}>
              <b>{who}</b> {SPLIT_KIND[d.kind] ?? d.kind} · x
              {d.factor >= 10 ? d.factor.toFixed(0) : d.factor.toFixed(1)} · {shown.join(", ")}
              {extra > 0 ? ` (+${extra} more)` : ""}
              {isNew && <span data-testid="adm-split-new"> · NEW — paged on this pass</span>}
            </li>
          );
        })}
      </ul>
      <div className="adm-sub">
        A stored tape on two split bases distorts that name's price signals (a fake breakout, a
        poisoned 52-week high or 200-day average). Flag only — the call is unchanged. As of the {asof}{" "}
        pass.
      </div>
    </div>
  );
}

/** The SETTLED split-basis flaps (T4): the stored history changed basis and back, but every night's view
 *  reads a single basis — so no view is affected. Named so the set-aside stays visible (WB#2), but ONE
 *  quiet gray line, collapsed: never loud, never an alarm, never paged (honest loudness, #7/WB#3).
 *  Rendered by its caller only when there is one. */
function SettledSplitLine({ rows }: { rows: AdminSplitSettledOut[] }) {
  return (
    <details className="adm-quietlist" data-testid="adm-split-settled">
      <summary className="adm-line adm-quiet">
        {rows.length} settled — the stored history changed basis and back, but every night&apos;s view
        reads a single basis; no view is affected
      </summary>
      <ul className="adm-problems adm-quietrows">
        {rows.map((d) => {
          const shown = d.dates.slice(-3);
          const extra = d.events - shown.length;
          return (
            <li key={`${d.kind}:${d.security_id}`}>
              <b>{d.ticker ?? d.security_id}</b> {SPLIT_KIND[d.kind] ?? d.kind} · x
              {d.factor >= 10 ? d.factor.toFixed(0) : d.factor.toFixed(1)} · {shown.join(", ")}
              {extra > 0 ? ` (+${extra} more)` : ""}
            </li>
          );
        })}
      </ul>
    </details>
  );
}

/** Why a company had no close at the pass (the artifact's `reason`, in words). */
const MC_REASON: Record<string, string> = {
  no_bar: "the vendor had no close yet",
  fetch_error: "the price pull failed",
  not_ingested: "another writer held it, so this pass did not pull it",
};

/** A missing-close row's marker: an OTC company is a KNOWN vendor issue (the operator, 2026-10-23: OTC closes
 *  arrive a night late — logged, not fixed), so it says that instead of the generic "usually late"; any other
 *  company late on most of its recent nights says "usually late". Only on the minority it is true of (WB#3). */
function MissingCloseMark({ m }: { m: AdminMissingCloseOut }) {
  if (m.otc) return <span data-testid="adm-mc-otc"> · OTC · known issue</span>;
  if (m.usual_late)
    return (
      <span data-testid="adm-mc-usual">
        {" "}
        · usually late ({m.late_nights} of {m.judged_nights} nights)
      </span>
    );
  return null;
}

/** MISSING CLOSES (operator decision 2026-10-23): did every live basket company get the session's close by
 *  the night's run? Honest loudness, because it is the SAME few companies most nights and nearly every late
 *  close arrives with the next night's pull (#7/WB#3):
 *  - QUIET, every night: the backend's one line ("21 of 679 companies had no close for Oct 23 …"), collapsed
 *    over the tickers (each with its usual-late / OTC marker), the closes still waiting on a later session's
 *    pull, and the late closes that arrived since ("late, arrived", with how late);
 *  - LOUD only for an older session's close STILL missing after a later session's pass ("2 companies still
 *    have no close for Oct 21: X, Y"), until the bar arrives or the tape reads stale (the stopped-tape block
 *    takes over). Never paged; never the cron verdict. A failed check says so.
 *  A night short of closes is loud elsewhere: Nightly issues and the cron verdict. The closes Massive.com
 *  supplied because Yahoo had none are one line under it, loud past the same 10%. */
function MissingClosesBlock({ mc }: { mc: AdminMissingClosesOut }) {
  const loud = (mc.still_missing ?? []).filter((m) => m.loud);
  const waiting = (mc.still_missing ?? []).filter((m) => !m.loud);
  const missing = mc.missing ?? [];
  const arrived = mc.arrived ?? [];
  const who = (m: { ticker?: string | null; security_id: string }) => m.ticker ?? m.security_id;
  return (
    <>
      {loud.length > 0 && (
        <div className="adm-stale" data-testid="adm-missing-closes-loud">
          {(mc.loud_lines ?? []).map((l) => (
            <div key={l} className="adm-line adm-loud">
              {l}
            </div>
          ))}
          <ul className="adm-problems">
            {loud.map((m) => (
              <li key={`${m.security_id}:${m.session}`}>
                <b>{who(m)}</b> — no close for {m.session} · last bar {m.edge ?? "never"} ·{" "}
                {MC_REASON[m.reason] ?? m.reason}
                {m.error ? ` (${m.error})` : ""}
                <MissingCloseMark m={m} />
              </li>
            ))}
          </ul>
          <div className="adm-sub">
            A late close usually arrives with the next night&apos;s pull; these did not, so the pages
            written for that session lack them. Each clears when its bar arrives, or moves to the stopped
            price tapes above once its tape reads stale. Never paged. As of the {mc.asof} pass.
          </div>
        </div>
      )}
      {mc.error && (
        <div className="adm-line adm-loud" data-testid="adm-missing-closes-error">
          The missing-close check could not run on the last pass ({mc.error}).
        </div>
      )}
      {(mc.unreadable ?? 0) > 0 && (
        <div className="adm-line" data-testid="adm-missing-closes-unreadable">
          {mc.unreadable} of the missing-close rows on the {mc.asof} pass could not be read, so a company may be
          missing from this list.
        </div>
      )}
      {missing.length + waiting.length + arrived.length > 0 ? (
        <details className="adm-quietlist" data-testid="adm-missing-closes">
          <summary className="adm-line adm-quiet">{mc.line}</summary>
          <ul className="adm-problems adm-quietrows">
            {missing.map((m) => (
              <li key={`${m.security_id}:${m.session}`}>
                <b>{who(m)}</b> — last bar {m.edge ?? "never"} · {MC_REASON[m.reason] ?? m.reason}
                <MissingCloseMark m={m} />
              </li>
            ))}
            {waiting.map((m) => (
              <li key={`${m.security_id}:${m.session}`}>
                <b>{who(m)}</b> — no close for {m.session} yet · waiting on the next session&apos;s pull
                <MissingCloseMark m={m} />
              </li>
            ))}
            {arrived.map((a) => (
              <li key={`arrived:${a.security_id}:${a.session}`} data-testid="adm-mc-arrived">
                <b>{who(a)}</b> — late, arrived: the {a.session} close, {a.lag_h} h after the pass that
                missed it{a.otc ? " · OTC · known issue" : ""}
              </li>
            ))}
          </ul>
        </details>
      ) : (
        <div className="adm-line adm-quiet" data-testid="adm-missing-closes">
          {mc.line}
        </div>
      )}
      {mc.filled_line && (
        <div className={`adm-line ${mc.filled_loud ? "adm-loud" : "adm-quiet"}`} data-testid="adm-filled-closes">
          {mc.filled_line}
        </div>
      )}
      {mc.reread_line && (
        <div className="adm-line adm-quiet" data-testid="adm-reread-closes">
          {mc.reread_line}
        </div>
      )}
    </>
  );
}

/** The newest snapshots and runs shown before "show all N". */
const LIST_SHOWN = 10;

/** A history row's health note past this many characters (or with more than one problem) gets the open toggle; closed,
 *  the CSS cuts it to one line where the health cell ends. */
const HEALTH_NOTE_CHARS = 48;

/** An unhealthy run's health note in the history table: one line, cut with an ellipsis, that opens on a click or a
 *  key (a button) to every problem the run raised, one per line; the full list also rides the hover title. A note
 *  that fits one line is plain text: a toggle that opens nothing more is not drawn. Local state only. */
function HealthNote({ problems }: { problems: string[] }) {
  const [open, setOpen] = useState(false);
  const first = problems[0] ?? "unhealthy";
  const more = problems.length - 1;
  const all = problems.join("; ");
  if (more <= 0 && first.length <= HEALTH_NOTE_CHARS) {
    return (
      <span className="adm-bad" title={all || undefined}>
        {first}
      </span>
    );
  }
  return (
    <button
      type="button"
      className={`adm-bad adm-health${open ? " open" : ""}`}
      aria-expanded={open}
      title={all}
      data-testid="adm-health-note"
      onClick={() => setOpen((v) => !v)}
    >
      {open
        ? problems.map((p, i) => (
            <span key={i} className="adm-health-p">
              {p}
            </span>
          ))
        : `${first}${more > 0 ? ` (+${more} more)` : ""}`}
    </button>
  );
}

function Problems({ problems }: { problems: AdminRunOut["problems"] }) {
  if (!problems?.length) return null;
  return (
    <ul className="adm-problems">
      {problems.map((p) => (
        <li key={p}>{p}</li>
      ))}
    </ul>
  );
}

/** The parts of the status this page shows that can each fail to read on their own, in words. */
const UNREAD_WORDS: Partial<Record<AdminStatusPart, string>> = {
  tape: "the stopped feeds",
  split_defects: "the tapes on two split bases",
  missing_closes: "the missing closing prices",
  price_repairs: "the price feed repairs",
  fundamentals_set_aside: "the stored revenue rows set aside",
  data_tenant_theses: "the cards on the data tenant",
  platform_rows_in_workspaces: "the share-count and cash rows left in a workspace",
  editions_nightly: "the editions nightly job",
  editions_cut: "the newest edition cut",
  master_refresh: "the company-list refresh",
  platform_extraction: "the share-count and cash extraction",
};

/** The panels whose read failed, on the tab where each would show: an absent card means there is nothing to show. */
function UnreadCard({ title, testId }: { title: string; testId: string }) {
  return (
    <section className="adm-card" data-testid={testId}>
      <div className="adm-h">{title}</div>
      <div className="adm-line adm-loud">
        This could not be read just now, so what it holds is not known. Reload to try again; the server&apos;s log
        says why.
      </div>
    </section>
  );
}

/** The Overview's "Owed" card: one line per queue, its card's own owed count in that card's words, the queue's
 *  name a link to its tab. Loud only for a queue that owes something (#7); a queue that owes nothing says so quietly
 *  and one not read yet (or whose read failed) says that, so the list never claims a zero it has not seen. Reads
 *  nothing of its own. */
function OwedCard({ queues, asof }: { queues: OwedQueue[]; asof: string | null }) {
  return (
    <section className="adm-card" data-testid="adm-owed">
      <div className="adm-h">Owed</div>
      <ul className="adm-owed">
        {queues.map((q) => (
          <li key={q.key} data-testid={`adm-owed-${q.key}`}>
            <Link className="adm-link adm-owed-name" to={adminTabPath(q.tab, asof)}>
              {q.label}
            </Link>{" "}
            {q.failed ? (
              <span className="adm-sub">could not be read (its tab says why)</span>
            ) : q.count == null ? (
              <span className="adm-sub">not read yet</span>
            ) : q.loud ? (
              <span className="adm-loud">{q.words}</span>
            ) : q.unread ? null : (
              <span className="adm-quiet">nothing owed</span>
            )}
            {q.unread ? (
              <span className="adm-loud">
                {q.loud ? " · " : ""}
                {q.unread} row(s) could not be read
              </span>
            ) : null}
          </li>
        ))}
      </ul>
    </section>
  );
}

/** The Operator Admin (ops surface, Slice 1) — a READ surface over the cron's own instrumentation
 *  (record freshness vs the Mon-Fri+RUN_AT schedule, the run-of-record history, a health verdict)
 *  plus ONE explicit trigger: "Run daily now". Honest loudness throughout: loud styling is reserved
 *  for stale / unhealthy / gappy (a night inside the recent window with NO call-of-record — the
 *  wrong-day fire the edge check can't see) and for a STOPPED feed (a price tape, an ETF sleeve's
 *  fund-shares samples); "current", "never begun",
 *  and "never ran" stay quiet, and the missed-nights list and each stopped-feed block render ONLY
 *  when there is one to show. The trigger fires ONLY on the button click — never on mount, render, or
 *  poll (reads may poll; the trigger may not).
 *
 *  Laid out in tabs (admin/tabs.ts; docs/ADMIN.md, "Layout"), router-free like Settings: App.tsx hands in the active
 *  `tab` and `onSelectTab`. Each tab's label carries what is owed there, loud only above zero and absent otherwise
 *  (#7) — the counts come from `useAdminOwed`, over the queries the cards themselves read (same keys, one cache entry
 *  each; the Stale companies read is the one this adds on tabs that do not show its card).
 *  The job state of the two triggers lives here, above the tabs, so a run or a snapshot in flight survives a tab
 *  change. */
export function Admin({ header, tab, onSelectTab }: Props) {
  const active: AdminTab = isAdminTab(tab) ? tab : ADMIN_DEFAULT_TAB;
  const [sp] = useSearchParams();
  const asof = validAsof(sp.get(ASOF));
  const factsPanelOpen = (active === "facts-flags" || active === "cash-burn") && Boolean(sp.get(COMPANY));
  const owed = useAdminOwed();
  // the Issues tab's read: its label's quiet count of what is open (never owed, so never the loud badge)
  const openIssues = openIssueCount(useAdminIssues().data);
  const statusQ = useAdminStatus();
  const runsQ = useAdminRuns(20);
  const start = useStartDailyRun();
  const [jobId, setJobId] = useState<string | null>(null);
  const jobQ = useDailyRunJob(jobId);

  const job = jobQ.data ?? null;
  // kicked off and not yet terminal: the first poll in flight (job null) counts as running
  const running = jobId !== null && !jobQ.isError && (job === null || job.status === "running");

  // Backups (Slice 4): the Create-snapshot trigger + its poll + the list. Same operator-initiated
  // discipline as the run trigger — the create fires ONLY on the click; the list + age are reads.
  const backupsQ = useBackups();
  const createBackup = useCreateBackup();
  const [backupJobId, setBackupJobId] = useState<string | null>(null);
  const [backupLabel, setBackupLabel] = useState("");
  const backupJobQ = useBackupJob(backupJobId);
  const backupJob = backupJobQ.data ?? null;
  const backupRunning =
    backupJobId !== null &&
    !backupJobQ.isError &&
    (backupJob === null || backupJob.status === "running");

  // when a run lands (done OR failed), the freshness + history reads are stale — refresh them.
  // A READ refresh only: nothing here can re-fire the trigger.
  const jobStatus = job?.status;
  useEffect(() => {
    if (jobStatus === "done" || jobStatus === "failed") {
      void statusQ.refetch();
      void runsQ.refetch();
    }
    // statusQ/runsQ are stable-enough query handles; keying on the terminal transition is the intent
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [jobStatus]);

  // when a snapshot lands (done OR failed), refresh the list + the last-snapshot age. A READ refresh
  // only: nothing here re-fires the create trigger (the operator-initiated invariant).
  const backupJobStatus = backupJob?.status;
  useEffect(() => {
    if (backupJobStatus === "done" || backupJobStatus === "failed") {
      void backupsQ.refetch();
      void statusQ.refetch();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [backupJobStatus]);

  // a link from the Issues tab names a card (`#adm-cron`, `#adm-backups`): bring it into view once it is drawn
  const { hash } = useLocation();
  const drawn = Boolean(statusQ.data);
  useEffect(() => {
    if (!hash || !drawn) return;
    document.getElementById(decodeURIComponent(hash.slice(1)))?.scrollIntoView?.({ block: "start" });
  }, [hash, active, drawn]);

  const status = statusQ.data;
  // the Users and Model routing tabs draw nothing from the status read (each has its own), so neither waits on it
  const usersTab = active === "users";
  const routingTab = active === "model-routing";
  const issuesTab = active === "issues";
  const ownReadTab = usersTab || routingTab || issuesTab;
  const runs = runsQ.data?.runs ?? [];
  const runsUnreadable = runsQ.data?.unreadable ?? 0;
  const backups = backupsQ.data?.backups ?? [];
  // the two long lists, capped to their newest few with "show all N" (the server's order is newest first)
  const backupsCap = useShowAll(backups, LIST_SHOWN, "adm-backups-all");
  const runsCap = useShowAll(runs, LIST_SHOWN, "adm-hist-all");
  // The stopped-feed rows, partitioned by WHICH feed stopped: the rows share a shape but not a repair,
  // so each renders in its own block with its own copy, and each block appears only when it has rows.
  // Anything not explicitly `fund_shares` counts as a price tape — the same fail-soft reading the backend
  // applies to a row written before fund shares were monitored.
  const staleFundShares = status?.tape?.stale.filter((t) => t.kind === "fund_shares") ?? [];
  const priceTapes = status?.tape?.stale.filter((t) => t.kind !== "fund_shares") ?? [];
  // G5b — a stopped PRICE tape splits two ways by its `closed_at`: a name that CLOSED (delisted, acquired,
  // or deregistered — a delisting form on file, closed_at set) needs no repair and renders QUIETLY, while a
  // feed gap (closed_at null, the common case) is the loud "stale — repair" row. Same instinct as honest
  // loudness per feed (#7/WB#3): the exception to act on is loud, the expected event is quiet — and neither
  // is ever dropped from the panel (#9).
  // T2/Q8 — a name the "Price feed repairs" panel holds (renamed, unpriceable, acknowledged, closed) is shown
  // THERE, where it can be acted on, and left out of these blocks so it is not shown twice. A row the panel
  // does not hold — an older backend without the panel, a plain feed gap — stays here: never dropped (#9).
  const handled = repairHandledIds(status?.price_repairs);
  const unreadParts = (status?.unread ?? []).flatMap((p) => UNREAD_WORDS[p] ?? []);
  const closedTapes = priceTapes.filter(
    (t) => t.closed_at != null && !handled.has(t.security_id),
  );
  const stalePriceTapes = priceTapes.filter(
    (t) => t.closed_at == null && !handled.has(t.security_id),
  );
  // M1 — nights a pass recorded only PART of (judged per thesis); an older backend omits the field
  const partialNights = status?.record.partial_nights ?? [];
  // ...and nights whose gaps a pipeline.backfill reconstructed: resolved by the operator, so QUIET
  const reconstructedNights = status?.record.reconstructed_nights ?? [];
  // ...and thesis-nights recorded ONLY late: covered here, set aside on the Scoreboard — QUIET as well
  const lateOnlyNights = status?.record.late_only_nights ?? [];

  return (
    <div className="board-shell adm-shell">
      {header}

      <div className="adm-tabbar">
        <nav role="tablist" aria-label="Admin" className="adm-tabs">
          {ADMIN_TABS.map((t) => {
            const on = t.slug === active;
            const n = owed.byTab[t.slug];
            return (
              <button
                key={t.slug}
                type="button"
                role="tab"
                aria-selected={on}
                className={on ? "on" : undefined}
                data-testid={`adm-tab-${t.slug}`}
                onClick={() => {
                  if (!on) onSelectTab?.(t.slug);
                }}
              >
                {t.label}
                {/* what is owed on this tab: loud, and only above zero — never a badge on a tab owing
                    nothing (#7) */}
                {n != null && n > 0 && (
                  <>
                    {" "}
                    <span className="adm-tab-n adm-loud" data-testid={`adm-tab-count-${t.slug}`} title={`${n} owed`}>
                      {n}
                    </span>
                  </>
                )}
                {/* the Issues tab owes nothing: a QUIET muted count of what is open (the existing muted .adm-sub on
                    the tab-count font), absent at zero (WB#3) */}
                {t.slug === "issues" && openIssues > 0 && (
                  <>
                    {" "}
                    <span className="adm-tab-n adm-sub" data-testid="adm-tab-quiet-issues" title={`${openIssues} open`}>
                      {openIssues}
                    </span>
                  </>
                )}
              </button>
            );
          })}
        </nav>
      </div>

      <div role="tabpanel" aria-label={adminTabLabel(active)} className="adm-panel">
        {/* the status read's two notes belong to the tabs whose bodies are drawn from it. The Users tab reads
            nothing from it, so it shows neither: a slow or failed status read never holds or marks that tab. */}
        {!ownReadTab && statusQ.isLoading && <div className="center-note">Reading the run record…</div>}
        {!ownReadTab && statusQ.error != null && (
          <div className="center-note err">Admin status unavailable — is the backend on :8000?</div>
        )}

        {/* USERS, its own tab: accounts and workspaces, with the four account writes (create, disable and
            enable, role, caps), each behind a confirm step and each with its inverse. Quiet: nothing here is
            owed. Its own read (a steward's browser session only), so it renders as soon as the tab is active,
            outside the status gate below, and shows its own error. Mounted only on this tab, so a one-time
            password it holds is gone once the tab is left; it sits at this one place in the tree so the status
            read landing never remounts it. */}
        {usersTab && (
          <div className="adm-body" data-testid="adm-panel-users">
            <Users />
          </div>
        )}

        {/* MODEL ROUTING, its own tab: which provider and model each LLM seam runs on, the steward's switch and its
            clear (Use default), and the history. Quiet: nothing here is owed. Its own read, outside the status gate,
            like Users. */}
        {routingTab && (
          <div className="adm-body" data-testid="adm-panel-model-routing">
            <ModelRouting />
          </div>
        )}

        {/* ISSUES, its own tab: what the platform noticed went wrong, open now and the last days, and quiet facts.
            Read-only, never owed. Its own read, outside the status gate, like Users. */}
        {issuesTab && (
          <div className="adm-body" data-testid="adm-panel-issues">
            <IssuesTab asof={asof} />
            <FailingFetches />
            <SkippedFilings />
          </div>
        )}

        {status && !ownReadTab && (
          <div
            className={`adm-body${factsPanelOpen ? " with-panel" : ""}`}
            data-testid={`adm-panel-${active}`}
          >
            {/* 1 — freshness / the dead-man's switch: loud ONLY when stale (the edge) or gappy (a hole) */}
            {active === "overview" && (
              <section
                className={`adm-card adm-fresh${
                  status.record.stale
                    ? " stale"
                    : status.record.missed > 0 || partialNights.length > 0
                      ? " gappy"
                      : ""
                }`}
                data-testid="adm-fresh"
              >
                <div className="adm-h">Record freshness</div>
                {status.record.edge == null ? (
                  <div className="adm-line adm-quiet">
                    The record has never begun — no call-of-record yet. It starts with the first daily
                    run.
                  </div>
                ) : status.record.stale ? (
                  <div className="adm-line adm-loud">
                    record last advanced <b>{status.record.edge}</b> ·{" "}
                    <b>{status.record.days_behind}</b> expected run(s) behind
                  </div>
                ) : (
                  <div className="adm-line adm-quiet">
                    record last advanced <b>{status.record.edge}</b> · current
                  </div>
                )}
                {/* the HOLES — nights with no call-of-record inside the scanned window. Rendered only when
                    there is one (a list that is always empty carries no information); the edge line above
                    can read "current" right over a hole, which is exactly why this exists. */}
                {status.record.missed > 0 && (
                  <div className="adm-line adm-loud" data-testid="adm-missed">
                    <b>{status.record.missed}</b> of the last {status.record.window_days} scheduled
                    night(s) have no post-close call-of-record:{" "}
                    {status.record.missed_asofs
                      .map((d) =>
                        // G2c: a night whose ONLY row is a pre-RUN_AT one had a pass that ran on the prior
                        // session's bars and then a post-close pass that failed or never fired. Marked
                        // distinctly from "nothing ran at all" — the two call for different responses.
                        (status.record.daytime_only_asofs ?? []).includes(d)
                          ? `${d} (daytime row only)`
                          : d,
                      )
                      .join(", ")}
                  </div>
                )}
                {/* M1 — the PARTIAL nights: a pass recorded SOME theses after the close and then died (or a
                    thesis failed), so the night is not a hole above yet not fully recorded either. Judged
                    per thesis; rendered only when there is one (honest loudness). */}
                {partialNights.length > 0 && (
                  <div className="adm-line adm-loud" data-testid="adm-partial">
                    <b>{partialNights.length}</b> scheduled night(s) are PARTIAL — not every thesis has a
                    post-close call-of-record:{" "}
                    {partialNights.map((p) => `${p.asof}: ${p.covered} of ${p.expected} theses`).join(", ")}
                  </div>
                )}
                {/* the BACKFILLED nights: a pipeline.backfill reconstruction resolved their gap (the operator's
                    decision), so they are QUIET — listed so the reconstruction stays visible, never loud, and
                    never a reason the card turns gappy. Rendered only when there is one. */}
                {reconstructedNights.length > 0 && (
                  <div className="adm-line adm-quiet" data-testid="adm-reconstructed">
                    {reconstructedNights.length} night(s) backfilled (reconstructed — reported, never
                    scored):{" "}
                    {reconstructedNights
                      .map((r) => `${r.asof} (${r.reconstructed} of ${r.expected} theses)`)
                      .join(", ")}
                  </div>
                )}
                {/* the LATE-ONLY thesis-nights: covered here (a late row still covers its night), set aside on
                    the Scoreboard (L1). QUIET — informational, never a reason the card turns gappy — and
                    rendered only when there is one. An older backend omits the field. */}
                {lateOnlyNights.length > 0 && <LateOnlyBlock rows={lateOnlyNights} />}
                {/* split plan S1 — the splits one source could not settle: rendered only when there is one (the
                    Splits panel on the Prices & splits tab holds them with their evidence); an older backend omits
                    the field */}
                {(status.splits_needs_review ?? 0) > 0 && (
                  <div className="adm-line adm-loud" data-testid="adm-splits-count">
                    <b>{status.splits_needs_review}</b> split(s) need your review —{" "}
                    <Link className="adm-link" to={adminTabPath("prices-splits", asof)}>
                      see Splits on Prices &amp; splits
                    </Link>
                  </div>
                )}
                {/* the parts below left blank because their read failed: an absent line means none only without this */}
                {unreadParts.length > 0 && (
                  <div className="adm-line adm-loud" data-testid="adm-status-unread">
                    Could not be read just now: {unreadParts.join("; ")}. A line missing below does not mean none.
                  </div>
                )}
                {/* migration 0062 — stored revenue rows the data-quality screen would have refused, set aside
                    (every read skips them; the rows are kept and a revoke restores them). QUIET — informational,
                    nothing to act on — and rendered only when there is one; an older backend omits the field */}
                {(status.fundamentals_set_aside ?? 0) > 0 && (
                  <div className="adm-line adm-quiet" data-testid="adm-fundamentals-set-aside">
                    {status.fundamentals_set_aside} stored revenue row(s) set aside by the data-quality screen
                    (pipeline.set_aside_fundamentals)
                  </div>
                )}
                {/* auth PR 2 — cards left on the DATA tenant. Should be 0 (a card belongs to a workspace; migration
                    0078 moved the founding operator's out); LOUD only when it is not, because such a card is read by
                    no workspace. Rendered only then; an older backend omits the field. */}
                {(status.data_tenant_theses ?? 0) > 0 && (
                  <div className="adm-line adm-loud" data-testid="adm-data-tenant-theses">
                    {status.data_tenant_theses} card(s) sit on the data tenant, not in any workspace — no
                    user can open them; move or archive them
                  </div>
                )}
                {/* V2 W0b — share counts and cash/burn left in a workspace. V2 reads both from the data tenant only,
                    so the count should be 0 once the V2 move has run; LOUD only when it is not. Rendered only then;
                    an older backend omits the field. */}
                {(status.platform_rows_in_workspaces ?? 0) > 0 && (
                  <div className="adm-line adm-loud" data-testid="adm-platform-rows-in-workspaces">
                    {status.platform_rows_in_workspaces} share-count or cash/burn row(s) sit in a workspace; V2
                    reads none of them. Run <code>python -m pipeline.v2_cutover move-platform-facts --apply</code>.
                  </div>
                )}
                {/* editions S5 — the Scoreboard editions' nightly page job, as the backend's one line (which
                    edition, which night, held theses, the self-check). QUIET — the normal night is not news —
                    and louder only when the self-check found a real mismatch or the job crashed (attention).
                    Rendered only once the job has run; an older backend omits the field. */}
                {status.editions_nightly && (
                  <div
                    className={`adm-line ${status.editions_nightly.attention ? "adm-loud" : "adm-quiet"}`}
                    data-testid="adm-editions-nightly"
                  >
                    {status.editions_nightly.line}
                  </div>
                )}
                {status.editions_nightly && <RunGapLine gap={status.editions_nightly} testId="adm-editions-nightly-gap" />}
                {/* editions S7 — the automatic cut's one line, for seven days after it published the newest
                    Scoreboard edition. Quiet — a new edition is context — and louder only for an UNEXPLAINED
                    change (no declared rule; it also paged). An older backend omits the field. */}
                {status.editions_cut && (
                  <div
                    className={`adm-line ${status.editions_cut.attention ? "adm-loud" : "adm-quiet"}`}
                    data-testid="adm-editions-cut"
                  >
                    {status.editions_cut.line}
                  </div>
                )}
                {/* the weekly company-list refresh's one line ("Company list · refreshed Oct 25 · 298 new · 23
                    renames · 0 conflicts"). Quiet; louder only when a conflict was left unapplied (a ticker another
                    company holds) or the run failed. Rendered once it has run; an older backend omits the field. */}
                {status.master_refresh && (
                  <div
                    className={`adm-line ${status.master_refresh.attention ? "adm-loud" : "adm-quiet"}`}
                    data-testid="adm-master-refresh"
                  >
                    {status.master_refresh.line}
                    {/* S28 — the conflicts are listed on Prices & splits (Company list conflicts) */}
                    {(status.master_refresh.conflicts ?? []).length > 0 && (
                      <>
                        {" · "}
                        <Link
                          className="adm-link"
                          to={adminTabPath("prices-splits", asof)}
                          data-testid="adm-master-refresh-link"
                        >
                          open Prices &amp; splits
                        </Link>
                      </>
                    )}
                  </div>
                )}
                {status.master_refresh && <RunGapLine gap={status.master_refresh} testId="adm-master-refresh-gap" />}
                {/* V2 W3c — background extraction of the shared share counts and cash/burn, as the backend's one line
                    (the nightly step or the newest backfill). Quiet; louder only when a company failed or a backlog is
                    held back until the first backfill. Rendered once a run exists; an older backend omits the field. */}
                {status.platform_extraction && (
                  <div
                    className={`adm-line ${status.platform_extraction.attention ? "adm-loud" : "adm-quiet"}`}
                    data-testid="adm-platform-extraction"
                  >
                    {status.platform_extraction.line}
                  </div>
                )}
                {status.platform_extraction && <RunGapLine gap={status.platform_extraction} testId="adm-platform-extraction-gap" />}
                <div className="adm-sub">
                  {status.record.reason} · today {status.record.today} · last expected as-of{" "}
                  {status.record.expected_asof}
                </div>
                {/* the feed blocks below are read from the nightly run: say when they are an earlier one's */}
                <RunGapLine
                  gap={{ newer_unreadable: status.runs_unreadable }}
                  shown={status.last_run != null}
                  testId="adm-feeds-run-gap"
                />
                {/* the STOPPED FEEDS — one block per feed kind, each rendered ONLY when IT has a row: a panel
                    true of every row carries no information, "no stale tapes" is the normal night, and an
                    all-equity basket has no fund-shares feed to be quiet about. The rows are one shape; the
                    copy is not, because the repairs differ — which is exactly what `kind` carries. Anything
                    that is not explicitly `fund_shares` renders as a price row, mirroring the backend's
                    fail-soft reading of a row written before fund shares were monitored. */}
                {status.tape && stalePriceTapes.length > 0 && (
                  <StaleFeedBlock
                    rows={stalePriceTapes}
                    testId="adm-stale-tapes"
                    edgeNoun="bar"
                    headline={
                      <>
                        <b>{stalePriceTapes.length}</b> price tape(s) have stopped — no new bars for{" "}
                        {status.tape.stale_days}+ days
                      </>
                    }
                    note={
                      <>
                        Every price-driven signal for these names is dark until the tape resumes (no
                        breakout, no SMA flip, no RVOL — and no price-based de-arm either); the filing feeds
                        keep running. Check each for a ticker rename or a delisting, then set the vendor
                        price symbol on the security master — the next nightly pass re-pulls the full year
                        and heals the tape. As of the {status.tape.asof} pass.
                      </>
                    }
                  />
                )}
                {/* G5b — the CLOSED tapes: names that stopped trading (delisted / acquired / deregistered),
                    detected from a SEC delisting form. Rendered QUIETLY and only when there is one — a closed
                    tape is an expected event that needs no repair, so it must not shout (honest loudness), and
                    it is kept visible rather than dropped (#9). */}
                {status.tape && closedTapes.length > 0 && <ClosedTapeBlock rows={closedTapes} />}
                {status.tape && staleFundShares.length > 0 && (
                  <StaleFeedBlock
                    rows={staleFundShares}
                    testId="adm-stale-fund-shares"
                    edgeNoun="sample"
                    headline={
                      <>
                        <b>{staleFundShares.length}</b> fund-shares tape(s) have stopped — no new samples
                        for {status.tape.fund_shares_stale_days}+ days
                      </>
                    }
                    note={
                      <>
                        These ETF sleeves' net-flow read is quiet until sampling resumes; their price and
                        filing feeds are unaffected. Check that each fund still trades under that ticker,
                        look in the run output for a fund-shares warning (a redesigned source page breaks
                        the parse visibly), and confirm the shares source key is set. As of the{" "}
                        {status.tape.asof} pass.
                      </>
                    }
                  />
                )}
                {/* rows of the pass's stopped-feed list that could not be read: said here, where they would show */}
                {status.tape && (status.tape.unreadable ?? 0) > 0 && (
                  <div className="adm-line" data-testid="adm-tape-unreadable">
                    {status.tape.unreadable} of the stopped-feed rows on the {status.tape.asof} pass could not be
                    read, so a stopped feed may be missing from this list.
                  </div>
                )}
                {status.tape && (status.tape.massive_unreadable ?? 0) > 0 && (
                  <div className="adm-line" data-testid="adm-tape-massive-unreadable">
                    Massive.com's answer could not be read for {status.tape.massive_unreadable} stopped price
                    feed(s) on the {status.tape.asof} pass, so a row may not say its symbol traded.
                  </div>
                )}
                {/* MISSING CLOSES — a quiet line every night once a live pass has run the check, loud only for an
                    older session's close still missing after a later session's pass; an older backend omits it */}
                {status.missing_closes && <MissingClosesBlock mc={status.missing_closes} />}
                {status.missing_closes && (
                  <RunGapLine gap={{ newer_unreadable: status.missing_closes.newer_unreadable }} testId="adm-missing-closes-gap" />
                )}
                {/* the same pass's closes against Massive.com's; an artifact from before the check carries none */}
                <TapeCrossCheck cc={status.missing_closes?.crosscheck} />
                {/* T4 — the SPLIT-BASIS defects: rendered only when the last scan found one (a clean tape is
                    the norm), and a failed scan says so rather than letting the list quietly age. */}
                {status.split_defects && status.split_defects.defects.length > 0 && (
                  <SplitDefectBlock
                    rows={status.split_defects.defects}
                    newly={status.split_defects.newly_flagged}
                    asof={status.split_defects.asof}
                  />
                )}
                {/* the SETTLED flaps: quiet and collapsed, rendered only when there is one (an older backend
                    omits the field) */}
                {(status.split_defects?.settled?.length ?? 0) > 0 && (
                  <SettledSplitLine rows={status.split_defects?.settled ?? []} />
                )}
                {(status.split_defects?.unreadable ?? 0) > 0 && (
                  <div className="adm-line" data-testid="adm-split-unreadable">
                    {status.split_defects?.unreadable} of the split-basis rows on the {status.split_defects?.asof} pass
                    could not be read, so a tape on two split bases may be missing from this list.
                  </div>
                )}
                {status.split_defects && (
                  <RunGapLine gap={{ newer_unreadable: status.split_defects.newer_unreadable }} testId="adm-split-gap" />
                )}
                {status.split_defects?.error && (
                  <div className="adm-line adm-loud" data-testid="adm-split-error">
                    The split-basis monitor could not run on the last pass ({status.split_defects.error})
                    — tonight&apos;s tapes were not checked.
                  </div>
                )}
              </section>
            )}

            {/* 1a — SHARED FACTS (V2 W4c), on Facts & flags: the steward's queue of share counts, user flags and audit
                findings awaiting a decision, and the company search. Quiet when nothing waits; the whole Admin page is
                steward-only, so a plain user never mounts it and fires no request. Read-only. */}
            {active === "facts-flags" && <SharedFacts />}
            {/* 1a1 — CASH AND BURN, its own tab: the same queue table fixed to the cash and burn section */}
            {active === "cash-burn" && <SharedFacts scope="cash_burn" />}
            {/* 1a2 — FACT COVERAGE, under Shared facts: where every live-card company stands (quiet, read-only) */}
            {active === "facts-flags" && <FactCoverage />}
            {/* 1a3 — STALE COMPANIES, its own tab: why a share count is old or missing (a Form 15 or 25 on file
                proposes the reason), with Keep as final / Withhold / Point to successor and Reopen. Decided
                companies stay listed (WB#2); only To decide is open. */}
            {active === "stale-companies" && <StaleCompanies />}

            {/* 1b — the PRICE FEED REPAIRS (T2 + Q8 + T3), on Prices & splits: renamed names with their
                splice-verified successors to Adopt, never-priced names to Set / Acknowledge / Remove, the quiet
                closed and acknowledged names, and every standing repair with its Undo. Renders only when there is
                something in it; every action is the operator's click with its inverse beside it. */}
            {active === "prices-splits" && (status.runs_unreadable ?? 0) > 0 && (
              <section className="adm-card" data-testid="adm-prices-run-gap">
                <div className="adm-h">Nightly run record</div>
                <RunGapLine
                  gap={{ newer_unreadable: status.runs_unreadable }}
                  shown={status.last_run != null}
                  testId="adm-prices-run-gap-line"
                />
                <div className="adm-sub">Price feed repairs below read that run.</div>
              </section>
            )}
            {active === "prices-splits" && status.price_repairs && <PriceFeedRepairs repairs={status.price_repairs} />}
            {active === "prices-splits" && status.unread?.includes("price_repairs") && (
              <UnreadCard title="Price feed repairs" testId="adm-price-repairs-unread" />
            )}

            {/* S28 — COMPANY LIST CONFLICTS, on Prices & splits after Price feed repairs (a possible successor's
                Adopt lives there): the changes the weekly company-list refresh left unapplied because another
                company holds the ticker. Read-only; loud only for the rows touching a live basket; renders nothing
                without a conflict. */}
            {active === "prices-splits" && status.master_refresh && (
              <CompanyListConflicts refresh={status.master_refresh} />
            )}
            {active === "prices-splits" && status.unread?.includes("master_refresh") && (
              <UnreadCard title="Company list conflicts" testId="adm-company-list-unread" />
            )}

            {/* 1c — INSIDER AMENDMENTS (R8-A), on Insiders: the stored Form 4/As owed a decision (a void suppresses
                its original meanwhile) with the evidence and Ratify / Keep / Link, each with its Undo; the
                auto-applied corrections and the inert ones quiet. Its own read; renders nothing when empty. */}
            {active === "insiders" && <InsiderAmendments />}

            {/* 1c' — HELD INSIDER ROWS (bad dates step 3), on Insiders: Form 4 rows whose trade date cannot be true.
                Loud only for the rows owed a decision (Use the suggestion / Set a date / Dismiss, each with its
                Undo); the rule-placed, filer-corrected, decided, dismissed and held Form 4/A rows quiet. Its own
                read; renders nothing when no row is held. */}
            {active === "insiders" && <InsiderHolds />}

            {/* 1c'' — INSIDER HISTORY FLAGS, on Insiders: the steward's data flag on a company whose stored insider
                history, before a cutoff, holds other securities' trades of the same issuer. Set (ticker, cutoff,
                note) and Undo each append; an undone flag stays listed with Set again. Quiet: it owes nothing. */}
            {active === "insiders" && <InsiderHistoryFlags />}

            {/* 1d — SPLITS (split plan S1), on Prices & splits: the split list the backfill filled from Massive.com +
                each company's SEC filing. Loud only for the splits one source cannot settle (the SEC passage and
                Massive.com's row side by side, Confirm / Reject); the auto-confirmed, announced and set-aside ones
                quiet. Its own read; renders nothing when the list is empty. */}
            {active === "prices-splits" && <SplitList />}

            {/* 1d' — DATA FLAGS (split plan S3), on Facts & flags: the full current list of the shared "is this
                real?" flags across the active baskets — the names whose flags reach a Cockpit number first, the ones
                no number reads (history only, or fundamentals SEC's data lacks) in a quiet collapsed list, and the
                quiet markers (a short price history) last. Computed on read; read-only; renders nothing when
                nothing is flagged. */}
            {active === "facts-flags" && <DataFlagList />}

            {/* 1e — ONBOARDING (X1), its own tab: the staged cold-ingest queue — new names whose filing history loads
                in batches outside the nightly window. Quiet (a summary line + collapsed lists) while names wait or
                load; loud only for a FAILED name (with Retry) or a STALLED queue. Its own read; renders nothing
                when the queue has never held a name. */}
            {active === "onboarding" && <Onboarding />}

            {/* 2 — cron health, on the Overview: the one-word verdict + the last run */}
            {active === "overview" && (
              <section className="adm-card" data-testid="adm-cron" id="adm-cron">
                <div className="adm-h">Cron health</div>
                <div className="adm-line">
                  <span className={`adm-chip s-${status.cron.status}`}>
                    {status.cron.status.replace("_", " ")}
                  </span>
                  <span className="adm-sub">{status.cron.detail}</span>
                </div>
                <RunGapLine
                  gap={{ newer_unreadable: status.runs_unreadable }}
                  shown={status.last_run != null}
                  testId="adm-cron-run-gap"
                />
                {status.last_run && (
                  <div className="adm-lastrun">
                    <span className="adm-sub">last run {fmtStamp(status.last_run.ran_at)} · </span>
                    <RunSummaryLine run={status.last_run} />
                    {!status.last_run.healthy && <Problems problems={status.last_run.problems} />}
                  </div>
                )}
                {/* the standing Nightly issues: what about the nightly pass is true NOW, each line up while it is
                    true; hidden entirely when nothing is (WB#3). An older backend omits the field. */}
                <NightlyIssuesBlock issues={status.nightly_issues} />
                {/* the companies SEC has no fundamentals for: a fact, quiet and collapsed, outside the block */}
                <NoSecFactsLine facts={status.fundamentals_no_sec_facts} />
              </section>
            )}

            {/* 2b — what is owed, per queue, each a link to its tab (the Overview's to-do list) */}
            {active === "overview" && <OwedCard queues={owed.queues} asof={asof} />}
            {/* 2c — steward decisions per week, counted from the queues decision rows (quiet, read-only) */}
            {active === "overview" && <QueueDecisions />}

            {/* 3 — the ONE trigger, on Runs & backups: explicit click only, disabled + progress while running */}
            {active === "runs-backups" && (
              <section className="adm-card" data-testid="adm-run">
                <div className="adm-h">Run daily now</div>
                <div className="adm-runrow">
                  <button
                    type="button"
                    className="adm-runbtn"
                    disabled={running || start.isPending}
                    onClick={() =>
                      start.mutate(undefined, { onSuccess: (ref) => setJobId(ref.job_id) })
                    }
                  >
                    {running ? "Running…" : "Run daily now"}
                  </button>
                  <span className="adm-note">
                    does a LIVE EDGAR pull — ~2 min warm, up to ~65 min on a cold cache
                  </span>
                </div>
                {start.isError && <div className="adm-err">{errText(start.error)}</div>}
                {running && (
                  <div className="adm-progress">
                    running the full daily pass (ingest → call-of-record → run log)… the result appears
                    here when it lands; a cold pass can take ~65 min.
                  </div>
                )}
                {jobQ.isError && (
                  <div className="adm-err">
                    the run was lost from view (the server restarted or the job expired) — it may still
                    be finishing; check the run history below.
                  </div>
                )}
                {job?.status === "failed" && <div className="adm-err">run failed: {job.error}</div>}
                {job?.status === "done" && job.result && (
                  <div
                    className={`adm-done${job.result.healthy ? "" : " bad"}`}
                    data-testid="adm-run-result"
                  >
                    done — <RunSummaryLine run={job.result} />
                    {!job.result.healthy && <Problems problems={job.result.problems} />}
                  </div>
                )}
              </section>
            )}

            {/* 3b — Backups, on Runs & backups: create a DB snapshot (operator-initiated) + the list + last-snapshot
                age. CREATE + LIST only; RESTORE is a deliberate CLI act, never a button. */}
            {active === "runs-backups" && (
              <section className="adm-card" data-testid="adm-backups" id="adm-backups">
                <div className="adm-h">Backups</div>
                {status.last_backup == null ? (
                  <div className="adm-line adm-quiet">no snapshots yet — create one</div>
                ) : (
                  <div className="adm-line adm-quiet">
                    last snapshot <b>{fmtAge(status.last_backup.created_at)}</b> ago
                  </div>
                )}
                <div className="adm-runrow">
                  <button
                    type="button"
                    className="adm-runbtn"
                    disabled={backupRunning || createBackup.isPending}
                    onClick={() =>
                      createBackup.mutate(
                        { label: backupLabel },
                        { onSuccess: (ref) => setBackupJobId(ref.job_id) },
                      )
                    }
                  >
                    {backupRunning ? "Creating…" : "Create snapshot"}
                  </button>
                  <input
                    className="adm-input"
                    type="text"
                    placeholder="optional label (e.g. pre-migration)"
                    value={backupLabel}
                    onChange={(e) => setBackupLabel(e.target.value)}
                    disabled={backupRunning}
                  />
                  <span className="adm-note">
                    pg_dump to ./data/backups — a labeled dump is kept 90 days, or while among the newest 20
                    labeled; restore is CLI-only
                  </span>
                </div>
                {createBackup.isError && <div className="adm-err">{errText(createBackup.error)}</div>}
                {backupRunning && <div className="adm-progress">running pg_dump…</div>}
                {backupJobQ.isError && (
                  <div className="adm-err">
                    the snapshot was lost from view (the server restarted or the job expired) — it may
                    still have completed; check the list below.
                  </div>
                )}
                {backupJob?.status === "failed" && (
                  <div className="adm-err">snapshot failed: {backupJob.error}</div>
                )}
                {backupJob?.status === "done" && backupJob.result && (
                  <div className="adm-done" data-testid="adm-backup-result">
                    done — {backupJob.result.name} ({fmtBytes(backupJob.result.bytes)})
                  </div>
                )}

                {backupsQ.isLoading && <div className="adm-sub">loading…</div>}
                {backupsQ.error != null && <div className="adm-err">backups unavailable</div>}
                {backupsQ.data && backups.length === 0 && (
                  <div className="adm-line adm-quiet">no snapshots yet</div>
                )}
                {backups.length > 0 && (
                  <div className="adm-tblscroll">
                  <table className="basket adm-histtbl">
                    <thead>
                      <tr>
                        <th>snapshot</th>
                        <th>size</th>
                        <th>created</th>
                        <th></th>
                      </tr>
                    </thead>
                    <tbody>
                      {backupsCap.shown.map((b) => (
                        <tr key={b.name}>
                          <td className="adm-mono">{b.name}</td>
                          <td className="adm-num">{fmtBytes(b.bytes)}</td>
                          <td className="adm-mono">{fmtStamp(b.created_at)}</td>
                          <td>
                            {b.labeled && <span className="adm-badge b-labeled">labeled</span>}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                  </div>
                )}
                {backupsCap.toggle}
              </section>
            )}

            {/* 4 — run history, on Runs & backups: the run-of-record artifacts, newest first */}
            {active === "runs-backups" && (
              <section className="adm-card" data-testid="adm-hist">
                <div className="adm-h">Run history</div>
                {runsQ.isLoading && <div className="adm-sub">loading…</div>}
                {runsQ.error != null && <div className="adm-err">run history unavailable</div>}
                {runsQ.data && runs.length === 0 && runsUnreadable === 0 && (
                  <div className="adm-line adm-quiet">no runs recorded yet</div>
                )}
                {runsUnreadable > 0 && (
                  <div className="adm-line adm-loud" data-testid="adm-hist-unreadable">
                    {runsUnreadable} run record(s) could not be read, so a run is missing from this list.
                  </div>
                )}
                {runs.length > 0 && (
                  <div className="adm-tblscroll">
                  <table className="basket adm-histtbl">
                    <thead>
                      <tr>
                        <th>ran</th>
                        <th>as-of</th>
                        <th>mode</th>
                        <th>appended</th>
                        <th>unchanged</th>
                        <th>withheld</th>
                        <th>errored</th>
                        <th>transitions</th>
                        <th>edgar</th>
                        <th>took</th>
                        <th>health</th>
                      </tr>
                    </thead>
                    <tbody>
                      {runsCap.shown.map((r) => (
                        <tr key={r.ran_at} className={r.healthy ? undefined : "adm-row-bad"}>
                          <td className="adm-mono">{fmtStamp(r.ran_at)}</td>
                          <td className="adm-mono">{r.asof}</td>
                          <td className="adm-mono">
                            {r.mode}
                            {/* a --catch-up pass (boot / late wake): M2 skips its theses whose on-time row
                             *  stands; its freeze verdict judges only the theses it processed (O5) */}
                            {r.catch_up && <span className="adm-badge b-catchup">catch-up</span>}
                          </td>
                          <td className="adm-num">{r.appended}</td>
                          <td className="adm-num">{r.unchanged}</td>
                          <td className="adm-num">{r.withheld}</td>
                          <td className="adm-num">{r.errored}</td>
                          <td className="adm-num">{r.transitions}</td>
                          {/* O5 — completed/attempted when some pulls failed, else the one count */}
                          <td
                            className="adm-num"
                            title={fetchesFailed(r) ? "completed / attempted EDGAR fetches" : undefined}
                          >
                            {fetchesFailed(r)
                              ? `${r.edgar_fetches_completed}/${r.edgar_fetches}`
                              : r.edgar_fetches}
                          </td>
                          <td className="adm-num">{fmtDur(r.duration_s)}</td>
                          <td className="adm-health-cell">
                            {r.healthy ? (
                              <span className="adm-ok">ok</span>
                            ) : (
                              <HealthNote problems={r.problems} />
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                  </div>
                )}
                {runsCap.toggle}
              </section>
            )}
          </div>
        )}

        {/* THE COMPANY PANEL, on Facts & flags and Cash & burn (leading with that tab's value): the company editor
            beside the lists (?company=, FactsPanel.tsx).
            A sibling overlay, so opening, switching and closing never remount the lists; on a wide screen the
            lists narrow beside it (.with-panel), on a narrow one it covers them. */}
        {active === "facts-flags" && <FactsPanel asof={asof} />}
        {active === "cash-burn" && <FactsPanel asof={asof} lead="cash_burn" />}
      </div>
    </div>
  );
}
