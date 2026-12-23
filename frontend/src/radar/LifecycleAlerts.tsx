import { useState } from "react";
import { Link } from "react-router";

import { useRadarLifecycle, type RadarLifecycleAlertOut } from "../api/hooks";
import { ExternalLink } from "../components/ExternalLink";
import { errText } from "../workbench/format";

const KIND_LABEL: Record<RadarLifecycleAlertOut["event_kind"], string> = {
  delisting_form25: "Form 25 delisting",
  bankruptcy_8k: "8-K bankruptcy",
  deregistration_form15: "Form 15 deregistration",
  merger_close_8k: "8-K merger close",
  feed_stopped: "Feed stopped",
  mention_drop: "10-K mention drop",
};

const KIND_ORDER: RadarLifecycleAlertOut["event_kind"][] = [
  "bankruptcy_8k",
  "delisting_form25",
  "deregistration_form15",
  "merger_close_8k",
  "mention_drop",
  "feed_stopped",
];

/** Lifecycle Alerts tab (?tab=lifecycle): cross-card roll-up of Thesis Gardener lifecycle facts
 *  and 10-K mention drops across all live cards in the caller's workspace. Links directly to
 *  /thesis/:thesis_id?tab=build for reversible Retire / review actions. */
export function LifecycleAlerts({
  allowedThesisIds = null,
}: {
  allowedThesisIds?: Set<string> | null;
}) {
  const [kindFilter, setKindFilter] = useState<string>("all");
  const q = useRadarLifecycle(90);
  const d = q.data;

  const scopedAlerts = (d?.alerts ?? []).filter(
    (a) => !allowedThesisIds || allowedThesisIds.has(a.thesis_id),
  );
  const countsByKind: Record<string, number> = {};
  for (const a of scopedAlerts) {
    countsByKind[a.event_kind] = (countsByKind[a.event_kind] ?? 0) + 1;
  }

  const activeKind =
    kindFilter !== "all" && (countsByKind[kindFilter] ?? 0) > 0 ? kindFilter : "all";

  const visible =
    activeKind === "all"
      ? scopedAlerts
      : scopedAlerts.filter((a) => a.event_kind === activeKind);

  return (
    <div className="sect">
      <div className="sect-h">
        Lifecycle alerts{" "}
        <em>
          · cross-card roll-up from the Thesis Gardener (Form 25 delistings, 8-K bankruptcy / merger
          close, 10-K mention drops) — review or retire inside Build Studio
        </em>
      </div>
      {d && (
        <div className="note">
          {scopedAlerts.length} alert{scopedAlerts.length === 1 ? "" : "s"} in the last{" "}
          {d.window_days} days across live cards
        </div>
      )}
      {scopedAlerts.length > 0 && (
        <div className="lc-filters" role="group" aria-label="Filter lifecycle alerts by kind">
          <button
            type="button"
            className={`board-pb-pill${activeKind === "all" ? " on" : ""}`}
            aria-pressed={activeKind === "all"}
            onClick={() => setKindFilter("all")}
          >
            All ({scopedAlerts.length})
          </button>
          {KIND_ORDER.filter((k) => (countsByKind[k] ?? 0) > 0).map((k) => (
            <button
              key={k}
              type="button"
              className={`board-pb-pill${activeKind === k ? " on" : ""}`}
              aria-pressed={activeKind === k}
              onClick={() => setKindFilter(activeKind === k ? "all" : k)}
            >
              {KIND_LABEL[k]} ({countsByKind[k]})
            </button>
          ))}
        </div>
      )}
      {q.isLoading && <div className="note">Loading…</div>}
      {q.error != null && (
        <div className="note err">lifecycle alerts unreachable: {errText(q.error)}</div>
      )}
      {d && visible.length === 0 && (
        <div className="note">
          {allowedThesisIds
            ? "No lifecycle alerts in the window for cards in this Playbook. "
            : "No lifecycle alerts in the window. "}
          Alerts come from a card&apos;s Gardener check, so a card nobody has checked can show none.
        </div>
      )}
      <div className="radar-tape">
        {visible.map((a) => (
          <div
            className="radar-row"
            key={`${a.thesis_id}-${a.security_id}-${a.event_kind}-${a.accession ?? "none"}`}
          >
            <div className="radar-top">
              <span className="radar-date">{a.detected_date}</span>
              <span className="radar-ticker">{a.ticker ?? "—"}</span>
              <span className="radar-co">{a.company_name}</span>
              <span className={`lc-sev ${a.severity}`}>{KIND_LABEL[a.event_kind]}</span>
              {a.form && <span className="idchip">{a.form}</span>}
              {a.url && (
                <ExternalLink className="radar-link" href={a.url}>
                  filing ↗
                </ExternalLink>
              )}
            </div>
            <div className="radar-matches">
              <div className="radar-match">
                <span className="rm-th">
                  {a.thesis_name}
                  {a.segment ? ` · ${a.segment}` : ""}
                </span>
                <span className="rm-terms">{a.summary}</span>
                <Link className="wb-mini lc-build-link" to={a.build_path}>
                  Open Build Studio →
                </Link>
              </div>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
