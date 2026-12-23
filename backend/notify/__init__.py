"""The notify seam: what the platform tells a person, and how it reaches them.

Events: a call's transition (``TransitionEvent``), the pass-end digest (``DigestEvent``), the
run-health page (``HealthEvent``), the SPAC radar's announced page (``SpacStatusEvent``) and the
editions line (``EditionCutEvent``). ``LogNotifier`` records every event as a log line;
``SlackNotifier`` records through it, then pushes through ``deliver`` by the push policy in
``notify.policy`` (inverse loudness, invariant #7). Delivery is best-effort and never raises."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal, Protocol
from uuid import UUID

from domain.feed_kinds import StaleFeedLabel, stale_feed_bits
from domain.insider_amendments import page_text
from domain.insider_holds import page_bit as insider_holds_bit
from domain.settings import get_settings
from notify.escape import MAX_MESSAGE_LENGTH, listed, one_line, sent_length, slack_message
from notify.policy import LOUD_KINDS, PushKind, classify, grade_direction, names_direction

_log = logging.getLogger(__name__)

# How much of a Slack message a list may take AS SENT before it ends "+N more" (``notify.escape.listed``): each
# list on the health page gets HEALTH_LIST_BUDGET; the digest's thesis lines share DIGEST_BUDGET, and a thesis line
# with less than _DIGEST_MIN_LINE left is summed into the last line instead. Both leave the chokepoint's cap
# (``MAX_MESSAGE_LENGTH``) headroom, so its plain "(message shortened)" tail is the rare fallback.
HEALTH_LIST_BUDGET = 1_500
DIGEST_BUDGET = MAX_MESSAGE_LENGTH - 200
_DIGEST_MIN_LINE = 80


@dataclass(frozen=True)
class ArmedName:
    """One armed basket member, resolved for the notification — ticker + the distinct entry-trigger
    kinds that armed it. Raw Kind.value strings; the formatter maps them to friendly short labels.
    """

    ticker: str | None
    trigger_kinds: tuple[str, ...] = ()
    grade: str | None = None  # entry_grade.value (FLIP/CORE) — carried for future richer formats
    # Q13 review — NAMES, NEVER COUNTS (#9): a name with no ticker is still listed, by its company name from
    # the security master; with neither, by its security id. Every push and the digest show ``display``.
    name: str | None = None
    security_id: UUID | None = None

    @property
    def display(self) -> str:
        return name_label(self.ticker, self.name, self.security_id)


def name_label(ticker: str | None, name: str | None, security_id: UUID | None) -> str:
    """How a push names a company, never collapsed into a count (invariant #9): its ticker; else
    ``"<company name> (no ticker)"``; else ``"<security id> (no ticker)"``."""
    if ticker:
        return ticker
    if name:
        return f"{name} (no ticker)"
    if security_id is not None:
        return f"{security_id} (no ticker)"
    return "an unidentified name (no ticker)"


# the digest's mark on a RE-ARM (a name armed in this thesis before, de-armed, and armed again); a first-time
# arm is unmarked
REARM = "(re-arm)"

Timing = Literal["current", "past", "late"]

# ``TransitionEvent.from_state`` / ``from_verdict`` of a thesis's first call: there is no prior row
NO_PRIOR = "none"


def _timing_note(timing: Timing, asof: date) -> str:
    """``"(asof <date>, recorded late)"`` / ``"(asof <date>)"`` for a late or past night; ``""`` for
    tonight's. Shared by the transition push and the digest."""
    if timing == "late":
        return f"(asof {asof}, recorded late)"
    if timing == "past":
        return f"(asof {asof})"
    return ""


@dataclass(frozen=True)
class TransitionEvent:
    """One thesis's change between consecutive calls of record that the push policy reads: a state or
    verdict move, a name newly armed on a card Armed on both, or an Armed first call."""

    thesis_id: UUID
    thesis_name: str
    asof: date
    from_state: str
    to_state: str
    from_verdict: str
    to_verdict: str
    armed: tuple[ArmedName, ...] = ()  # populated only on a → armed transition; empty otherwise
    # N1 — WHEN the push is made relative to its night (``pipeline.night_coverage.night_timing``): "current"
    # = tonight's night (no label, the normal case); "past" = a past as-of still inside its on-time window
    # (a pass that ran past midnight); "late" = recorded after the night's next EDGAR open (a catch-up or a
    # --late-ok pass — the Scoreboard sets such a row aside, L1). Defaulted, so every existing construction
    # reads as tonight's, unchanged.
    timing: Timing = "current"
    # Q13 / O3 — the two numbers the push policy reads (``notify.policy.classify``), off the PRIOR and the NEW
    # CallCard: the thesis call's grade (``CallCard.entry_grade``) and the count of distinct armed names
    # (``CallCard.armed_members``). Filled by ``pipeline.push_policy``; defaulted, so an older construction
    # classifies as before Q13 (into armed = loud, anything else = record only; armed -> armed = "changed").
    from_grade: str | None = None
    to_grade: str | None = None
    from_armed: int | None = None
    to_armed: int | None = None
    # Q13 — the card-carried REASONS a quiet armed -> armed push states (a downgrade / mixed move): the names
    # no longer armed, each with the de-arm signal the new card carries for it ("MSTR (structural break)"),
    # and the confirmation key's own detail when its grade moved. Deterministic text off the card, never an
    # LLM's (#3); empty when the card carries no reason — then the push says only what moved.
    reasons: tuple[str, ...] = ()
    # The class name of the fault that left ``armed`` or ``reasons`` without their company names; "" = none.
    # Read by ``SlackNotifier.notify`` only, once the push went out.
    names_fault: str = ""
    # The thesis's first call of record (no row at or before its as-of): ``from_state`` and
    # ``from_verdict`` hold ``NO_PRIOR``; the cron builds one only for an Armed first call.
    first_call: bool = False

    @property
    def label(self) -> str:
        if self.first_call:
            return f"{self.thesis_name}: first call → {self.to_state}"
        arrow = f"{self.from_state} → {self.to_state}"
        if self.from_verdict != self.to_verdict:
            arrow += f" ({self.from_verdict} → {self.to_verdict})"
        return f"{self.thesis_name}: {arrow}"

    @property
    def timing_note(self) -> str:
        """The night a past or late push is about (``_timing_note``); ``""`` for tonight's."""
        return _timing_note(self.timing, self.asof)

    @property
    def push_kind(self) -> PushKind:
        """The Q13 push class (``notify.policy`` — the rule, documented there)."""
        return classify(
            from_state=self.from_state,
            to_state=self.to_state,
            from_grade=self.from_grade,
            to_grade=self.to_grade,
            from_armed=self.from_armed,
            to_armed=self.to_armed,
        )

    @property
    def loud(self) -> bool:
        """Entering Armed or an armed -> armed upgrade: the only moves that earn the loud header (#7)."""
        return self.push_kind in LOUD_KINDS


@dataclass(frozen=True)
class DigestThesis:
    """One already-armed thesis's names that newly armed tonight: ``names`` the first-time arms,
    ``rearms`` the names armed before, de-armed and armed again; each in the card's rank order. A
    name with no ticker is listed by its company name, never counted (invariant #9)."""

    thesis_id: UUID
    thesis_name: str
    names: tuple[ArmedName, ...]
    rearms: tuple[ArmedName, ...] = ()

    @property
    def all_names(self) -> tuple[ArmedName, ...]:
        return (*self.names, *self.rearms)


@dataclass(frozen=True)
class DigestLeft:
    """One thesis whose armed names went unannounced tonight: it left Armed (every name the prior card
    held armed), or it stayed Armed with no push and lost names (those names). Each name carries the
    de-arm signal the new card has for it (``"MSTR (structural break)"``), never a count (#9)."""

    thesis_id: UUID
    thesis_name: str
    to_state: str
    from_verdict: str
    to_verdict: str
    names: tuple[str, ...] = ()

    @property
    def move(self) -> str:
        """``"armed → warming (core_entry → watching)"``, or ``"still armed"``; the verdict part only
        when it moved."""
        arrow = "still armed" if self.to_state == "armed" else f"armed → {self.to_state}"
        if self.from_verdict != self.to_verdict:
            arrow += f" ({self.from_verdict} → {self.to_verdict})"
        return arrow


@dataclass(frozen=True)
class DigestEvent:
    """The pass-end QUIET digest: the names that newly armed inside theses already Armed, grouped by
    thesis (``DigestThesis``), first-time arms before re-arms, then the theses that left Armed
    (``DigestLeft``). A catch-up or late pass carries its timing label, like a transition push."""

    asof: date
    theses: tuple[DigestThesis, ...]
    timing: Timing = "current"
    left: tuple[DigestLeft, ...] = ()

    @property
    def timing_note(self) -> str:
        return _timing_note(self.timing, self.asof)

    @property
    def label(self) -> str:
        note = f" {self.timing_note}" if self.timing_note else ""
        sections: list[str] = []
        if self.theses:
            parts = [
                f"{t.thesis_name}: "
                + ", ".join(
                    [n.display for n in t.names] + [f"{n.display} {REARM}" for n in t.rearms]
                )
                for t in self.theses
            ]
            sections.append(f"newly armed in already-armed theses{note}: " + " · ".join(parts))
        if self.left:
            parts = [
                f"{t.thesis_name}: {t.move}" + (f": {', '.join(t.names)}" if t.names else "")
                for t in self.left
            ]
            sections.append(f"no longer armed{note}: " + " · ".join(parts))
        return " ; ".join(sections)


@dataclass(frozen=True)
class EditionCutEvent:
    """The automatic cut published a new Scoreboard edition. Quiet by design (invariant #7): one
    plain line, no emoji."""

    number: int
    previous: int
    edition_label: str
    company_nights_changed: int

    @property
    def label(self) -> str:
        n = self.company_nights_changed
        return (
            f"Scoreboard Edition {self.number} · {self.edition_label} · {n} company-night"
            f"{'s' if n != 1 else ''} changed from Edition {self.previous} · see what changed on the "
            "Scoreboard"
        )


@dataclass(frozen=True)
class SpacThesisMatch:
    """One thesis whose term set hit an announcing company's DA-class filing (the provenance, #6)."""

    thesis_id: UUID
    thesis_name: str
    accession: str
    signal_terms: tuple[str, ...] = ()  # SIGNAL-tier term strings that hit the DA doc
    broad_terms: tuple[str, ...] = ()  # BROAD-tier term strings that hit
    url: str | None = None  # this match's DA filing link (usually the announcement's own)


@dataclass(frozen=True)
class SpacStatusEvent:
    """One SPAC shell's deal-state transition into ``announced`` (a DA), for a company whose
    DA-class filing matched at least one thesis's term set: one event per announcement, listing
    every matched thesis in ``matches``."""

    cik: str
    company_name: str
    ticker: str | None
    accession: str  # the announcement's lead DA filing (the one most matched theses cite)
    filed: date
    matches: tuple[SpacThesisMatch, ...] = ()
    url: str | None = None  # the lead DA filing's EDGAR link (#6 — every page traces to its filing)

    @property
    def thesis_names(self) -> tuple[str, ...]:
        return tuple(m.thesis_name for m in self.matches)

    @property
    def label(self) -> str:
        who = self.ticker or self.company_name or self.cik
        return f"{who} → announced (matches {', '.join(self.thesis_names)})"


def split_called_off_bit(labels: Sequence[str]) -> str:
    """The words for the listed splits a filing newly calls off (each a
    ``pipeline.detect_splits.CalledOffSplit.label``), shared by the page and the Admin run row so
    the two cannot drift."""
    return (
        f"{len(labels)} listed split(s) NEWLY called off by a filing: {'; '.join(labels)} — nothing was "
        "decided on it; settle it on the Admin Splits panel"
    )


def fundamentals_bit(
    companies: Sequence[str],
    list_budget: int | None = None,
    thesis_errors: int = 0,
    missing: Sequence[str] = (),
) -> str:
    """The words for the fundamentals refresh's page item: the companies failing two passes running (labels) and
    the theses whose whole step newly raised (a count only, never a name). Shared by the page
    (``HealthEvent.render``) and the Admin run row (``app/routers/admin.py::_problems``), each adding its own
    benign marker, so the two cannot drift."""
    parts = []
    if companies:
        parts.append(
            f"{len(companies)} company(ies) failing the fundamentals refresh two passes running: "
            f"{listed(companies, list_budget)}"
        )
    if thesis_errors:
        parts.append(f"{thesis_errors} thesis fundamentals step(s) newly failed")
    if missing:
        parts.append(
            f"{len(missing)} company(ies) with companyfacts newly missing (a 404 after a clean refresh): "
            f"{listed(missing, list_budget)}"
        )
    return "; ".join(parts) + " — fundamentals stay as last refreshed, the call still recorded"


@dataclass(frozen=True)
class HealthEvent:
    """The cron's run-level health, emitted only when something is notable. It pages on a freeze (no
    completed EDGAR fetch, or too few companies with fresh SEC data: the ratio floor), on withheld
    calls, thesis errors and benchmark-refresh faults. ``withheld_failure`` (a total ingest failure)
    is an alarm; ``withheld_no_live`` (a manual cache-only run) is benign and labeled so."""

    asof: date
    theses: int
    withheld_no_live: int  # benign: a manual --no-live run (the cron never passes --no-live)
    withheld_failure: (
        int  # real alarm: a total ingest failure (the ingest raised / every name errored)
    )
    errored: int
    edgar_fetches: int  # EDGAR pulls ATTEMPTED across the roster (the artifact's `edgar_fetches`)
    # live + processed theses + ZERO completed EDGAR fetches, or too few companies fresh (the ratio floor)
    frozen: bool
    # benchmark-refresh faults: real alarms (the calls that night read a stale shared input)
    benchmark_errors: int = 0
    benchmark_leg_failed: bool = False
    # O5 — what the freeze verdict READ: the COMPLETED EDGAR fetches (2xx bodies) across the theses the pass
    # processed, and how many theses that was (a --catch-up's skipped ones excluded). None = the verdict was
    # judged by the pre-O5 rule (attempts over the whole roster): a crash page, or an Admin re-derivation of
    # an artifact written before O5.
    edgar_fetches_completed: int | None = None
    freeze_theses: int | None = None
    # THE RATIO FLOOR (``pipeline/edgar_coverage.py``) — what the floor READ: the distinct EDGAR-eligible
    # companies the processed theses ingested, how many got fresh SEC data (>= 1 completed fetch) anywhere in
    # the pass, and the floor the pass was judged under (0.5 = page below 50%). None = the floor was not judged
    # (a crash page; an Admin re-derivation of an artifact written before the floor existed).
    edgar_companies: int | None = None
    edgar_companies_fresh: int | None = None
    freeze_completed_floor: float | None = None
    # names whose monitored FEED went stale since the previous evaluated pass, each a (kind, label)
    # pair, so the page can group by feed and give each its own repair advice. Newly stale only: a
    # known-dead feed must not re-page nightly. It pages, but it is NOT a cron alarm: the run
    # worked, the FEED has a gap to repair.
    tape_stale_new: tuple[StaleFeedLabel, ...] = ()
    # H3 — the pass itself DIED: an unhandled exception escaped ``run_daily_pass`` (the DB unreachable at
    # connect, a bug outside the per-thesis isolation). The exception's type + a clipped first line — no
    # artifact was written, so this page is the only record the pass leaves. The loudest alarm; it rides
    # alone (the counts above are all zero: nothing was assessed).
    crashed: str | None = None
    # O1 — names whose ingest LEG started failing tonight (absent from the previous evaluated pass's
    # errors), each a ``"<ticker or id> (<leg>)"`` label — never a thesis name. NEWLY failing only, like
    # ``tape_stale_new``: the known-failing names (a renamed / closed / never-priced name errors every
    # night) collapse to a quiet count in the printed report and must not re-page forever. A name error is
    # not a cron fault (the thesis still recorded; ``ingest_fresh`` marks the row), so the Admin verdict
    # renders it with the benign marker.
    name_errors_new: tuple[str, ...] = ()
    # V1 — the nightly self-audit's FAILED checks, each ``"<check>: <detail>"`` (counts / ids, never thesis
    # names). A real alarm: the audit failing means the pass did not leave the night the record it claims.
    audit_failed: tuple[str, ...] = ()
    # T4 — split-basis defects (``pipeline/split_basis.py``) NEW since the previous evaluated pass, each a
    # ``"<ticker or id> <kind> x<factor> (<date>)"`` label. A vendor TAPE defect, flag only — the call is
    # unchanged — so it is benign-class like a stale feed: it pages once, never re-pages a known defect,
    # and never makes the Admin verdict unhealthy.
    split_defects_new: tuple[str, ...] = ()
    # listed splits a filing read tonight newly calls off
    # (``pipeline/detect_splits.check_called_off``, the one matcher), each a ``"<ticker> <ratio>
    # (<status>, first session <date>): called off by <form> <accession> (filed <date>)"`` label.
    # Display only (the steward settles it), so benign-class like a split-basis defect: it pages
    # once, never re-pages a known one, and never makes the Admin verdict unhealthy.
    split_called_off_new: tuple[str, ...] = ()
    # T7 — members whose company now files under a NEW CIK (``pipeline/successor_cik.py``), NEW since the
    # previous evaluated pass, each a ``"<ticker> -> CIK <successor> (<8-K12B date>)"`` label. A data gap,
    # not a cron fault (the filing legs read the dead CIK; the operator's Adopt repairs it), so it is
    # benign-class like a stale feed: it pages once and never makes the Admin verdict unhealthy.
    successor_cik_new: tuple[str, ...] = ()
    # Form 4/A amendments new since the previous evaluated pass and owed the operator's decision
    # (``pipeline/insider_amendment_scan.py``): ``insider_amendments_new`` names every one inside
    # tonight's signal windows (a ``"<ticker> <accession>: <disposition> — ..."`` label each, never
    # collapsed into a count), then the others up to the page's cap; ``insider_amendments_more``
    # counts the rest. Benign-class: it pages once, never re-pages a known one, and never makes the
    # Admin verdict unhealthy.
    insider_amendments_new: tuple[str, ...] = ()
    insider_amendments_more: int = 0
    # 0082 — insider rows NEWLY held because their filing's transaction date cannot be true
    # (``pipeline/insider_hold_scan.py``; the ingest holds the row in ``insider_txn_hold`` instead of storing it
    # as a fact, and no date is invented): ``insider_holds_new`` NAMES the first rows up to the page's cap (a
    # ``"<ticker> <accession> (<code>, <shares> sh)"`` label each), ``insider_holds_more`` COUNTS the rest.
    # Benign-class (the run did its job; a filer wrote an impossible date): it pages once, never re-pages a
    # known row, and never makes the Admin verdict unhealthy.
    insider_holds_new: tuple[str, ...] = ()
    insider_holds_more: int = 0
    # the nightly fundamentals refresh (``pipeline/fundamentals_failures.py``): the companies whose refresh has now
    # failed on TWO evaluated passes running (each its ticker or security id; a one-night blip never pages, a
    # chronic failure pages once), and the count of theses whose whole refresh step newly raised (a count, never a
    # thesis name). A passenger's fault (the call still recorded; the stored fundamentals stay as last refreshed):
    # benign-class, saved on the artifact so the Admin history re-derives the same page.
    fundamentals_failed_new: tuple[str, ...] = ()
    fundamentals_thesis_errors_new: int = 0
    # companies whose companyfacts newly 404 after a clean refresh (an outage 404, a changed CIK): labels, once
    fundamentals_missing_new: tuple[str, ...] = ()

    @property
    def withheld(self) -> int:
        return self.withheld_no_live + self.withheld_failure

    @property
    def frozen_line(self) -> str:
        """The FROZEN problem line, shared by the page (``label``) and the Admin history. It tells
        the ratio floor (some EDGAR data arrived, too few companies got it) from pulls that all
        failed and from a cache that never reached out, because each is repaired differently."""
        n = self.freeze_theses if self.freeze_theses is not None else self.theses
        if (
            self.edgar_fetches_completed
            and self.edgar_companies
            and self.edgar_companies_fresh is not None
            and self.freeze_completed_floor is not None
        ):
            fresh, eligible = self.edgar_companies_fresh, self.edgar_companies
            return (
                f"FROZEN — the SEC feed looks starved: only {fresh} of {eligible} companies "
                f"({fresh / eligible:.1%}) got fresh SEC data this pass — below the "
                f"{self.freeze_completed_floor:.0%} floor"
            )
        if self.edgar_fetches_completed is not None and self.edgar_fetches:
            return (
                f"FROZEN — 0 of {self.edgar_fetches} EDGAR fetches COMPLETED across {n} theses "
                "(every pull failed — no EDGAR data reached the pass)"
            )
        return f"FROZEN — 0 EDGAR fetches across {n} theses (the cache never refreshed)"

    @property
    def label(self) -> str:
        """The whole page, every listed name kept (the log record, the tests)."""
        return self.render()

    def push_text(self) -> str:
        """The Slack page's text: ``render(HEALTH_LIST_BUDGET)``. A subclass that writes its own ``label`` (the
        failure page, the editions pages) is sent as that label: it builds no list of its own."""
        if type(self).label is not HealthEvent.label:
            return self.label
        return self.render(HEALTH_LIST_BUDGET)

    def render(self, list_budget: int | None = None) -> str:
        """The page text. ``list_budget`` caps each list this page builds (the failed audit checks, the newly
        failing names, the split-basis defects, the successor CIKs) to that many characters as sent, ending
        ``+N more`` (``notify.escape.listed``); ``None`` keeps every item (``label``). The Slack push passes
        ``HEALTH_LIST_BUDGET`` so a long list says what it left out instead of being cut mid-name.
        """
        bits: list[str] = []
        # alarms first, benign last — the reader should see the real problem before the dev-run note
        if self.crashed:
            bits.append(
                f"PASS CRASHED — {self.crashed} (no run artifact; the night may have NO record — "
                "check the run history, then re-run or backfill)"
            )
        if self.frozen:
            bits.append(self.frozen_line)
        if self.withheld_failure:
            bits.append(f"{self.withheld_failure} call(s) WITHHELD — TOTAL INGEST FAILURE")
        if self.errored:
            bits.append(f"{self.errored} thesis error(s)")
        # the shared-input alarms: the leg dying outright and individual pulls failing are distinct
        if self.benchmark_leg_failed:
            bits.append("BENCHMARK REFRESH LEG FAILED — the SPY/IWM tape did not refresh tonight")
        if self.benchmark_errors:
            bits.append(
                f"{self.benchmark_errors} benchmark refresh error(s) — benchmark_rs read a stale tape"
            )
        # V1 — the self-audit is an alarm (the night's record is not what the pass claims)
        if self.audit_failed:
            bits.append(f"SELF-AUDIT FAILED — {listed(self.audit_failed, list_budget, sep='; ')}")
        # O1 — benign-class: the thesis recorded; a name's leg needs a look (see the run artifact)
        if self.name_errors_new:
            bits.append(
                f"{len(self.name_errors_new)} name(s) NEWLY failing to ingest: "
                f"{listed(self.name_errors_new, list_budget)} — the thesis still recorded, not a cron error"
            )
        # a passenger's fault: the company's stored fundamentals stay as last refreshed, the call recorded
        if (
            self.fundamentals_failed_new
            or self.fundamentals_thesis_errors_new
            or self.fundamentals_missing_new
        ):
            words = fundamentals_bit(
                self.fundamentals_failed_new,
                list_budget,
                self.fundamentals_thesis_errors_new,
                self.fundamentals_missing_new,
            )
            bits.append(f"{words}, not a cron error")
        if self.withheld_no_live:
            bits.append(
                f"{self.withheld_no_live} call(s) withheld — no-live (a cache-only run, not an error)"
            )
        # a FEED gap, not a cron fault, so it sits with the benign note and names what to do: one
        # line per feed kind with its own count, names and repair, built by the shared
        # `stale_feed_bits` so this page and the Admin run row cannot drift. It pages because every
        # price-driven detector for a dead price tape is dark until it resumes, and a dead
        # fund-shares sample takes the sleeve's flow read quiet with it.
        bits.extend(f"{bit} — not a cron error" for bit in stale_feed_bits(self.tape_stale_new))
        # T4 — a price tape that mixes split bases (a half-adjusted island, an unadjusted reverse split, a
        # vendor flapping a bar's basis): a feed defect the operator should see before trusting that name's
        # price triggers. Flag only — nothing was changed in the call.
        if self.split_defects_new:
            bits.append(
                f"{len(self.split_defects_new)} NEW split-basis defect(s) on price tapes: "
                f"{listed(self.split_defects_new, list_budget)} — flag only (the call is unchanged), not a "
                "cron error"
            )
        # a filing calls off a listed split (the steward settles it): told once
        if self.split_called_off_new:
            bits.append(f"{split_called_off_bit(self.split_called_off_new)}, not a cron error")
        # T7 — the filing legs read a dead CIK for these names (Form 4 / 8-K / 13D/G missed until adopted)
        if self.successor_cik_new:
            bits.append(
                f"{len(self.successor_cik_new)} name(s) now file under a NEW CIK (a successor issuer — the "
                f"filing legs miss the other CIK's filings): {listed(self.successor_cik_new, list_budget)} — Adopt "
                "or link on the Admin page, not a cron error"
            )
        # a Form 4/A owed the operator's decision (an ambiguous one: pick the original it amends)
        if self.insider_amendments_new or self.insider_amendments_more:
            n = len(self.insider_amendments_new) + self.insider_amendments_more
            bits.append(
                f"{n} Form 4/A amendment(s) NEW and owed your decision: "
                f"{page_text(self.insider_amendments_new, self.insider_amendments_more)} — decide on the "
                "Admin Insider amendments panel, not a cron error"
            )
        # 0082 — insider rows newly held (the filing's transaction date cannot be true): told once
        if self.insider_holds_new or self.insider_holds_more:
            bits.append(
                f"{insider_holds_bit(self.insider_holds_new, self.insider_holds_more)}, not a cron error"
            )
        return f"cron {self.asof}: " + " · ".join(bits)


class Notifier(Protocol):
    """The delivery seam — an adapter per channel; the cron never knows which one it's holding."""

    def notify(self, event: TransitionEvent) -> None: ...  # pragma: no cover — a Protocol

    def notify_health(self, event: HealthEvent) -> None: ...  # pragma: no cover — a Protocol

    def notify_spac_status(
        self, event: SpacStatusEvent
    ) -> None: ...  # pragma: no cover — a Protocol

    def notify_digest(self, event: DigestEvent) -> None: ...  # pragma: no cover — a Protocol

    def notify_edition(self, event: EditionCutEvent) -> None: ...  # pragma: no cover — a Protocol


class LogNotifier:
    """v1: the transition is RECORDED loudly, delivered nowhere (the deferred-delivery adapter)."""

    def notify(self, event: TransitionEvent) -> None:
        # N1 — a late night's log record says so too
        late = ", recorded late" if event.timing == "late" else ""
        # Q13 — an armed -> armed move's record names its push class (the rest read as before)
        kind = event.push_kind
        tag = f" [{kind}]" if event.from_state == event.to_state == "armed" else ""
        # a value's newline never starts a log line of its own (log injection, security PR 4a)
        _log.warning(
            "TRANSITION %s%s (asof %s%s)", one_line(event.label, limit=None), tag, event.asof, late
        )

    def notify_health(self, event: HealthEvent) -> None:
        # a run-health page is a RECORD (a bad cron night, logged loud); delivery is the Slack adapter's job
        _log.error("CRON HEALTH %s", one_line(event.label, limit=None))

    def notify_spac_status(self, event: SpacStatusEvent) -> None:
        # a SPAC → announced page is a RECORD (logged loud); delivery is the Slack adapter's job
        _log.warning("SPAC ANNOUNCED %s (filed %s)", one_line(event.label, limit=None), event.filed)

    def notify_digest(self, event: DigestEvent) -> None:
        # O4 — the pass's newly-armed-names digest is a RECORD too (an empty one is never emitted)
        _log.warning("DIGEST %s", one_line(event.label, limit=None))

    def notify_edition(self, event: EditionCutEvent) -> None:
        # a new Scoreboard edition is a RECORD (logged); delivery is the Slack adapter's job
        _log.warning("EDITION %s", one_line(event.label, limit=None))


_KIND_LABELS = {
    "insider": "insider buy",
    "technical_breakout": "breakout",
    "catalyst": "catalyst",
    "laggard": "laggard",
    "squeeze": "squeeze",
    "activist_stake": "activist",
    "etf_launch": "ETF launch",
    "etf_flow": "ETF flow",
    "theme_conviction": "theme",
}


def _kind_label(kind: str) -> str:
    return _KIND_LABELS.get(kind, kind.replace("_", " "))


def _name_tail(a: ArmedName, mark: str = "") -> str:
    """``"TICK insider buy, breakout"`` — a name (``display``: ticker, else company name) + an optional mark +
    its friendly trigger kinds, if any."""
    display = one_line(a.display)
    who = f"{display} {mark}" if mark else display
    if not a.trigger_kinds:
        return who
    return f"{who} {', '.join(one_line(_kind_label(k)) for k in a.trigger_kinds)}"


def _verdicts(event: TransitionEvent) -> str:
    """The verdict part of an armed -> armed header: ``"a → b"`` when it moved, else the verdict alone."""
    if event.from_verdict == event.to_verdict:
        return one_line(event.to_verdict)
    return f"{one_line(event.from_verdict)} → {one_line(event.to_verdict)}"


def _improved(event: TransitionEvent) -> str:
    """What an armed -> armed UPGRADE improved, for its loud header: ``"now core"``, ``"+2 names"``, or both."""
    bits: list[str] = []
    if grade_direction(event.from_grade, event.to_grade) > 0:
        bits.append(f"now {event.to_grade}")
    if names_direction(event.from_armed, event.to_armed) > 0:
        n = (event.to_armed or 0) - (event.from_armed or 0)
        bits.append(f"+{n} name{'s' if n > 1 else ''}")
    return ", ".join(bits)


# ONE retry for a 429 or a 5xx (Slack's rate limit, a transient outage), never for another 4xx (a dead or wrong
# webhook stays dead) and never for a timeout or a connection failure (each already spent its own wait). The wait is
# Slack's ``Retry-After`` (whole seconds) when it is at most the cap, else no retry at all (Slack asked for longer
# than a pass should stall); with no usable ``Retry-After``, the short default. Worst case added to one POST: the
# cap plus one more attempt's timeout.
RETRY_DEFAULT_WAIT_S = 1.0
RETRY_AFTER_CAP_S = 5.0
_sleep = time.sleep  # the module's wait (tests replace it, so no test sleeps)


def _retry_wait(resp: Any) -> float | None:
    """The wait before the one retry of a 429 / 5xx answer, or ``None`` = do not retry (Slack asked for longer
    than ``RETRY_AFTER_CAP_S``)."""
    raw = (getattr(resp, "headers", None) or {}).get("Retry-After")
    try:
        asked = float(str(raw).strip()) if raw is not None else None
    except ValueError:
        asked = None  # quiet: an HTTP date or junk: the default wait applies
    if asked is None or asked < 0:
        return RETRY_DEFAULT_WAIT_S
    return asked if asked <= RETRY_AFTER_CAP_S else None


@dataclass(frozen=True)
class Delivery:
    """One webhook POST's outcome (``deliver``). ``detail`` is the plain line a person reads;
    ``code`` is its machine-safe class (``http_<status>``, ``timeout``, ``connection_failed`` or
    ``error``), the only part ever stored. Neither carries the URL (a credential) or Slack's
    response body. ``cause`` is the exception's class name when the POST raised without an HTTP
    answer."""

    delivered: bool
    detail: str
    code: str
    cause: str = ""


def _failure_code(exc: BaseException) -> str:
    """The stored class of a POST that raised: a timeout, a connection failure, else ``error``."""
    try:
        import httpx

        if isinstance(exc, httpx.TimeoutException):
            return "timeout"
        if isinstance(exc, httpx.TransportError):
            return "connection_failed"
    except Exception:  # noqa: BLE001 — a class lookup never raises out of delivery
        pass  # quiet: the failure is still recorded, with the code error
    return "error"


def deliver(
    url: str,
    text: str,
    *,
    timeout: float | None = None,
    sleep: Callable[[float], None] | None = None,
) -> Delivery:
    """One incoming-webhook POST of ``{"text": text}``, shared by every push and the Settings test
    message, with at most one retry on a 429 or 5xx (``RETRY_AFTER_CAP_S``). Never raises. The
    chokepoint: ``text`` is made inert here (``notify.escape.slack_message``), so no template can
    post Slack markup it did not mean to. ``sleep`` is the test seam for the wait."""
    try:
        import httpx  # lazy (repo convention) — the package imports without a live HTTP client

        if timeout is None:
            timeout = get_settings().http_timeout_s
        body = {"text": slack_message(text)}
        retried = ""
        for attempt in (1, 2):
            resp = httpx.post(url, json=body, timeout=timeout)
            status = getattr(resp, "status_code", 200)
            if 200 <= status < 300:
                return Delivery(True, f"Slack answered {status}{retried}", _http_code(status))
            if attempt == 1 and (status == 429 or status >= 500):
                wait = _retry_wait(resp)
                if wait is not None:
                    (sleep or _sleep)(wait)
                    retried = " (after one retry)"
                    continue  # quiet: the one retry of a 429 or 5xx answer
            return Delivery(False, f"Slack answered {status}{retried}", _http_code(status))
        return Delivery(
            False, "Slack did not answer", "error"
        )  # pragma: no cover — the loop always returns
    except Exception as exc:  # noqa: BLE001 — best-effort delivery, never raises
        status = getattr(
            getattr(exc, "response", None), "status_code", None
        )  # quiet: the returned Delivery says it failed and why
        if status is not None:
            return Delivery(False, f"Slack answered {status}", _http_code(status))
        return Delivery(
            False,
            f"could not reach Slack ({type(exc).__name__})",
            _failure_code(exc),
            type(exc).__name__,
        )


def _http_code(status: object) -> str:
    """``http_<3 digits>`` for a real HTTP status, else ``error`` (the stored column's CHECK allows only these)."""
    try:
        n = int(status)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return "error"  # quiet: the stored code says error
    return f"http_{n}" if 100 <= n <= 999 else "error"


def post_text(
    url: str,
    text: str,
    *,
    timeout: float | None = None,
    sleep: Callable[[float], None] | None = None,
) -> tuple[bool, str]:
    """``deliver`` as ``(delivered, detail)``: the shape the flag pages and older callers read. NEVER raises."""
    d = deliver(url, text, timeout=timeout, sleep=sleep)
    return d.delivered, d.detail


# The last-delivery record (``user_meta.slack_last_*``, migration 0239, docs/AUTH.md §Settings page): which of
# ``SlackNotifier._post``'s posts to a USER's own webhook are recorded, and as what kind. An armed call (a loud or
# quiet transition push) and the nightly digest; the test message is recorded by its own route as ``test``. The
# SPAC announced page, the health page and the editions line are not recorded (the operator fixed three kinds).
RECORDED_KINDS: dict[str, str] = {"notify": "armed_call", "digest": "digest"}

# Called once per recorded post, AFTER the POST returned: ``(url, kind, outcome)``. It owns its own short
# transaction; ``SlackNotifier`` swallows anything it raises.
DeliveryRecorder = Callable[[str, str, Delivery], None]

# The messages a steward's record names: fixed words, never an event's label (a label carries thesis names).
ARMED_PUSH = "Armed push"
DIGEST = "Nightly digest"
HEALTH_PAGE = "Health page"
CRASH_PAGE = "Crash page"
SPAC_PAGE = "SPAC announcement"
EDITION_LINE = "Scoreboard edition line"
REPEAT_LINE = "Repeated step failure line"
EVERY_WORKSPACE = "Every workspace's Slack messages"
MESSAGES = frozenset(
    {
        ARMED_PUSH,
        DIGEST,
        HEALTH_PAGE,
        CRASH_PAGE,
        SPAC_PAGE,
        EDITION_LINE,
        REPEAT_LINE,
        EVERY_WORKSPACE,
    }
)

# Called once per message that was due on Slack and did not go, or went without part of itself: ``(message,
# reason)``. ``message`` is one of ``MESSAGES``; ``reason`` a fixed phrase, with at most an HTTP status or an
# exception class name. Never the URL, the text, or the event's label or subject. The callers of normal operation
# wire the steward's issue log here (``db.ops_issue``); this package imports no ``db`` module.
FailureHook = Callable[[str, str], None]

UNWRITTEN = "could not be written"  # the reason's head when a message's own text could not be built


def note_failure(on_failure: FailureHook | None, message: str, reason: str) -> None:
    """Hand one unsent message to ``on_failure`` (``None`` = nothing was due on Slack, or the caller keeps no
    record). Never raises."""
    if on_failure is None:
        return
    try:
        on_failure(message, reason)
    except Exception:  # noqa: BLE001 — the record of a lost message never costs the next one
        _log.warning(
            "slack failure hook failed for the %s (fail-open)", message
        )  # quiet: the record itself failed; this line is what is left


def unwritten(exc: BaseException) -> str:
    """The ``FailureHook`` reason for a message whose text could not be built."""
    return f"{UNWRITTEN} ({type(exc).__name__})"


def failure_phrase(outcome: Delivery) -> str:
    """A failed delivery as one fixed phrase: "HTTP <status>" for an HTTP answer, else the exception's class name
    (else the machine-safe code). Never the URL, never Slack's body."""
    if outcome.code.startswith("http_"):
        return f"HTTP {outcome.code.removeprefix('http_')}"
    return outcome.cause or outcome.code


def _subject(event: object) -> str:
    """An event's label for a delivery warning: one line and capped, like every log line built from a value
    (``notify.escape``); never raises (the warning is written from inside a fail-open guard)."""
    try:
        return one_line(getattr(event, "label"))
    except Exception:  # noqa: BLE001 — a malformed event still gets its warning
        return f"a {type(event).__name__}"  # quiet: the warning names the event by its type instead


class SlackNotifier:
    """The loud delivery channel: an incoming-webhook POST, gated by inverse loudness (invariant
    #7). Every event is recorded through a ``LogNotifier`` first, then pushed by
    ``notify.policy.classify``: loud for a move into Armed or an upgrade, quiet for another armed ->
    armed move, nothing for the rest. No method raises; delivery is best-effort."""

    def __init__(
        self,
        webhook_urls: Sequence[str] | None = None,
        *,
        recorder: DeliveryRecorder | None = None,
        on_failure: FailureHook | None = None,
    ) -> None:
        # the record — every transition, ONCE, however many URLs this notifier posts to: the sink is per
        # NOTIFIER, never per URL (one sink per URL would write each transition N times — the double-log trap)
        self._log_sink = LogNotifier()
        # the users' own destinations (``user_meta.slack_webhook_url``, docs/FEED_LOOP.md); None = the env webhook
        self._webhook_urls: tuple[str, ...] | None = (
            None if webhook_urls is None else tuple(webhook_urls)
        )
        # the users' last-delivery record (``DeliveryRecorder``): only with the users' own URLs, never the env one
        self._recorder = recorder if webhook_urls is not None else None
        # every message this notifier could not send (``FailureHook``), on the users' URLs as on the env one: the
        # delivery record above keeps only a user's newest message, so a later success would hide a lost push
        self._on_failure = on_failure

    def _urls(self) -> tuple[str, ...]:
        """The webhooks this notifier posts to: the ones it was given; else the env ``SLACK_WEBHOOK_URL`` when
        set; else none."""
        if self._webhook_urls is not None:
            return self._webhook_urls
        env = get_settings().slack_webhook_url
        return (env,) if env else ()

    def notify(self, event: TransitionEvent) -> None:
        # (1) record every transition, always — before any push decision
        self._log_sink.notify(event)
        # (2) inverse loudness (#7), by the Q13 policy: record-only moves never push. Fail-open (the class
        # docstring): the class is computed inside the guard too, so not even a malformed event can raise.
        try:
            if event.push_kind == "record_only":
                return
            text = self._format(event)
        except Exception as exc:  # noqa: BLE001 — a formatting fault never breaks the cron/record
            note_failure(self._on_failure, ARMED_PUSH, unwritten(exc))
            _log.warning(
                "slack notify could not format %s (fail-open, logged only)",
                _subject(event),
                exc_info=True,
            )
            return
        sent = self._post(text, "notify", ARMED_PUSH, _subject(event))
        if sent and event.names_fault:
            note_failure(
                self._on_failure,
                ARMED_PUSH,
                f"went out without its company names ({event.names_fault})",
            )

    def notify_digest(self, event: DigestEvent) -> None:
        """O4 — the pass-end QUIET digest of names newly armed inside already-armed theses. Records first,
        then pushes; an EMPTY digest never pushes (no "nothing new" ping — the cron never builds one, and this
        guards the seam too). FAIL-OPEN like the others."""
        self._log_sink.notify_digest(event)
        try:
            if not event.theses and not event.left:
                return
            text = self._format_digest(event)
        except Exception as exc:  # noqa: BLE001 — a formatting fault never breaks the cron
            note_failure(self._on_failure, DIGEST, unwritten(exc))
            _log.warning("slack digest could not format (fail-open, logged only)", exc_info=True)
            return
        self._post(text, "digest", DIGEST, f"asof {event.asof}")

    def notify_edition(self, event: EditionCutEvent) -> None:
        """The quiet line that a new Scoreboard edition was cut: record first, then one plain push.
        Fail-open."""
        self._log_sink.notify_edition(event)
        try:
            text = one_line(event.label, limit=None)
        except Exception as exc:  # noqa: BLE001 — a formatting fault never breaks the editions job
            note_failure(self._on_failure, EDITION_LINE, unwritten(exc))
            _log.warning(
                "slack edition line could not format (fail-open, logged only)", exc_info=True
            )
            return
        self._post(text, "edition", EDITION_LINE, f"Edition {event.number}")

    def _post(self, text: str, what: str, message: str, subject: str) -> bool:
        """The one best-effort fan-out every push shares: one POST per URL, each fail-open on its own, so one bad
        URL never starves the next. Never raises: a failed post is logged (without the URL, a credential) and
        handed to ``on_failure`` as ``message``. True when at least one URL took it."""
        try:
            urls = self._urls()
        except Exception as exc:  # noqa: BLE001 — a settings fault never breaks the cron/record
            note_failure(
                self._on_failure, message, f"no webhook could be read ({type(exc).__name__})"
            )
            _log.warning("slack %s skipped for %s (fail-open)", what, subject)
            return False
        sent = False
        kind = RECORDED_KINDS.get(what) if self._recorder is not None else None
        for i, url in enumerate(urls):  # no webhook => no push (the event is already logged)
            outcome = deliver(url, text)
            if not outcome.delivered:
                _log.warning(
                    "slack %s failed for %s to destination %d of %d: %s (fail-open, logged only)",
                    what,
                    subject,
                    i + 1,
                    len(urls),
                    outcome.detail,
                )
                # never the URL, the text or ``subject`` (a label names theses)
                note_failure(self._on_failure, message, failure_phrase(outcome))
            sent = sent or outcome.delivered
            if kind is not None and self._recorder is not None:
                # after the POST returned; the recorder runs its own short transaction. A fault is swallowed:
                # the record of a delivery never costs the delivery, the next URL or the pass
                try:
                    self._recorder(url, kind, outcome)
                except Exception:  # noqa: BLE001 — fail-open, like every push
                    _log.warning(
                        "slack %s delivery record failed for destination %d of %d (fail-open)",
                        what,
                        i + 1,
                        len(urls),
                    )  # quiet: a failed post was handed to the failure hook above
        return sent

    def notify_health(self, event: HealthEvent) -> None:
        """The page on a bad cron night. Every health event pushes, because one is emitted only when
        something is notable. Records first, then pushes best-effort; never raises."""
        self._log_sink.notify_health(event)  # (1) record — always, before any push
        message = CRASH_PAGE if event.crashed else HEALTH_PAGE
        try:
            text = f"🚨 {one_line(event.push_text(), limit=None)}"
        except Exception as exc:  # noqa: BLE001 — a formatting fault never breaks the cron
            note_failure(self._on_failure, message, unwritten(exc))
            _log.warning("slack health page could not format (fail-open, logged only)")
            return
        self._post(text, "health notify", message, f"'{_subject(event)}'")

    def notify_spac_status(self, event: SpacStatusEvent) -> None:
        """A thesis-matched SPAC shell reached ``announced``: one push per announcement. Records
        first, then pushes best-effort; never raises, so a delivery fault cannot fail the radar leg.
        """
        self._log_sink.notify_spac_status(event)  # (1) record — always, before any push
        try:
            text = self._format_spac(event)
        except Exception as exc:  # noqa: BLE001 — a formatting fault never breaks the radar/cron
            note_failure(self._on_failure, SPAC_PAGE, unwritten(exc))
            _log.warning(
                "slack spac-status page could not format %s (fail-open, logged only)",
                _subject(event),
                exc_info=True,
            )
            return
        self._post(text, "spac-status notify", SPAC_PAGE, _subject(event))

    @staticmethod
    def _format(event: TransitionEvent) -> str:
        """The push text for one move. A loud move (``LOUD_KINDS``) gets the compact company-level
        push: the thesis header, every armed name, then the trigger tails; a name with no ticker is
        listed by its company name (invariant #9). With no names it falls back to the header alone.
        Any other move is ``_format_quiet``."""
        kind = event.push_kind
        if kind not in LOUD_KINDS:
            return SlackNotifier._format_quiet(event)
        thesis = one_line(event.thesis_name)
        if kind == "upgrade":
            head = f"🔴 {thesis} — ARMED ↑ {_improved(event)} ({_verdicts(event)})"
        elif event.first_call:
            head = f"🔴 {thesis} — ARMED (first call)"
        else:  # entering Armed — exactly the pre-Q13 header
            head = (
                f"🔴 {thesis} — ARMED ({one_line(event.from_state)} → {one_line(event.to_state)})"
            )
        if event.timing_note:
            head += f" {event.timing_note}"
        if not event.armed:
            return head  # thesis-only fallback (the enrichment failed open)
        lines = [head, f"{', '.join(one_line(a.display) for a in event.armed)} armed"]
        tails = [_name_tail(a) for a in event.armed if a.trigger_kinds]
        if tails:
            lines.append(" · ".join(tails))
        return "\n".join(lines)

    @staticmethod
    def _format_quiet(event: TransitionEvent) -> str:
        """A quiet armed -> armed push (invariant #7): no emoji, no red header. Line 1 says what
        moved (the grade and armed-count changes, or "changed"), the verdict arrow and any timing
        note; line 2, when the card carries any, the reasons."""
        kind = event.push_kind
        parts: list[str] = []
        if grade_direction(event.from_grade, event.to_grade):
            parts.append(f"{event.from_grade} → {event.to_grade}")
        if names_direction(event.from_armed, event.to_armed):
            parts.append(f"{event.from_armed} → {event.to_armed} names")
        word = {"downgrade": "weaker", "mixed": "mixed"}.get(kind, "changed")
        head = f"{one_line(event.thesis_name)} — still armed, {word}"
        if parts:
            head += ": " + "; ".join(one_line(p) for p in parts)
        head += f" ({_verdicts(event)})"
        if event.timing_note:
            head += f" {event.timing_note}"
        if not event.reasons:
            return head
        return head + "\n" + "; ".join(one_line(r) for r in event.reasons)

    @staticmethod
    def _format_digest(event: DigestEvent) -> str:
        """The quiet digest: a header (plus timing note), one line per thesis with its first-time
        arms, then its re-arms marked "(re-arm)"; then under "No longer armed" one line per thesis
        that left Armed. Names past the cap are summed as "+N more", never cut (invariant #9)."""
        note = f" {event.timing_note}" if event.timing_note else ""
        # one section per kind of news: (header, [(line prefix, items, name count)])
        sections: list[tuple[str, list[tuple[str, list[str], int]]]] = []
        if event.theses:
            sections.append(
                (
                    f"Newly armed in already-armed theses{note}",
                    [
                        (
                            f"{one_line(t.thesis_name)}: ",
                            [_name_tail(n) for n in t.names]
                            + [_name_tail(n, REARM) for n in t.rearms],
                            len(t.all_names),
                        )
                        for t in event.theses
                    ],
                )
            )
        if event.left:
            sections.append(
                (
                    f"No longer armed{note}",
                    [
                        (
                            f"{one_line(t.thesis_name)}: {one_line(t.move)}"
                            + (": " if t.names else ""),
                            [one_line(n) for n in t.names],
                            len(t.names),
                        )
                        for t in event.left
                    ],
                )
            )
        lines: list[str] = []
        # Fit the message under the chokepoint's cap AS SENT: each thesis line lists as many names as the room
        # left allows, then "+N more"; theses past the room are summed in one last line. Never a silent cut (#9).
        room = DIGEST_BUDGET
        for head, rows in sections:
            room -= (1 if lines else 0) + sent_length(head)
            lines.append(head)
            for i, (prefix, items, _) in enumerate(rows):
                space = room - 1 - sent_length(prefix)
                if space < _DIGEST_MIN_LINE:
                    rest = rows[i:]
                    names = sum(r[2] for r in rest)
                    line = f"+{len(rest)} more theses ({names} names)"
                    lines.append(line)
                    room -= 1 + sent_length(line)
                    break
                line = prefix + listed(items, space, sep=" · ")
                lines.append(line)
                room -= 1 + sent_length(line)
        return "\n".join(lines)

    @staticmethod
    def _format_spac(event: SpacStatusEvent) -> str:
        """The compact SPAC-announced push: the company and its matched theses, each thesis's
        matched terms (the provenance, invariant #6), then every distinct DA link the matches cite.
        """
        company = one_line(event.company_name)
        who = f"{one_line(event.ticker)} ({company})" if event.ticker else company
        names = ", ".join(one_line(n) for n in event.thesis_names)
        lines = [f"🟢 {who} — SPAC deal ANNOUNCED · matches {names}"]
        single = len(event.matches) == 1
        for m in event.matches:
            terms = [one_line(t) for t in (*m.signal_terms, *m.broad_terms)]
            if terms:
                lines.append(
                    ("" if single else f"{one_line(m.thesis_name)} ")
                    + "matched: "
                    + ", ".join(terms)
                )
        urls = [event.url] if event.url else []
        urls += sorted({m.url for m in event.matches if m.url and m.url != event.url})
        lines.extend(one_line(u, limit=None) for u in urls)
        return "\n".join(lines)


def notifier_for_workspace(
    urls: Sequence[str],
    *,
    has_super_admin: bool,
    recorder: DeliveryRecorder | None = None,
    on_failure: FailureHook | None = None,
) -> Notifier:
    """The notifier for one workspace's pushes: one Slack adapter over the users' own webhooks when
    any is set (deduplicated, sorted); else the env ``SLACK_WEBHOOK_URL`` only when
    ``has_super_admin``; else a ``LogNotifier``. ``recorder`` rides only on the users' URLs,
    ``on_failure`` on either channel."""
    unique = tuple(sorted({u for u in urls if u}))
    if unique:
        return SlackNotifier(unique, recorder=recorder, on_failure=on_failure)
    if has_super_admin and get_settings().slack_webhook_url:
        return SlackNotifier(on_failure=on_failure)
    return LogNotifier()


def get_notifier(*, on_failure: FailureHook | None = None) -> Notifier:
    """The configured notifier: the Slack adapter when ``SLACK_WEBHOOK_URL`` is set, else the LogNotifier
    fallback (the log record stays regardless). One env-selected branch — a future channel (Telegram, …) slots
    in here as one more same-shape adapter, nothing else changes. ``on_failure`` (``FailureHook``) is the
    steward's issue log for normal operation; ``notify.page``, which loads no database module, passes its own.
    """
    if get_settings().slack_webhook_url:
        return SlackNotifier(on_failure=on_failure)
    return LogNotifier()
