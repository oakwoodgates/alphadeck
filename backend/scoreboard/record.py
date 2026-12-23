from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from uuid import UUID

import psycopg

from domain.call import CallCard, TriggerRef
from domain.config import short_hash
from domain.enums import Kind, State
from domain.market_time import known_at_for_asof, market_tz, view_day
from domain.scopes import DATA_TENANT_ID, WorkspaceScope
from domain.splits import tape_scale
from domain.thesis import Thesis
from replay.episodes import derive_episodes
from replay.schema import CallSnapshot, Episode, MemberRow, Outcome
from replay.scoring import score_episode
from repositories import (
    calls_repo,
    decisions_repo,
    editions_repo,
    split_repo,
    thesis_repo,
)
from repositories.editions_repo import Edition, InkedOutcome, JoinDate
from scoreboard import provenance
from scoreboard.decisions import attach_operator_track
from scoreboard.late import late_call_ids, late_call_ids_by_thesis, resolve_exclude_late
from scoreboard.prices import PgRealizedPrices
from scoreboard.schema import (
    EditionJoin,
    ScoreboardResult,
    ScoredEpisode,
    ThesisRecord,
    Transition,
)

# The record read + episode derivation. The scoring source is the CALLS LOG (what the platform
# actually said), never a recompute: ``latest_for_thesis`` -> ascending ``CallSnapshot``s ->
# ``derive_episodes`` (replay's, as-is) -> ``score_episode`` against asof-capped realized closes.
# A day with no row means the record last spoke on the prior row (weekends / cron gaps) — episode
# boundaries stay exact because a membership change always recorded a row that day.
#
# Honest rows only: a reconstructed row (``calls.reconstructed``) may carry a roster the night never
# had, so it never defines an episode boundary. ``thesis_timeline`` drops reconstructed rows before
# the per-as-of dedup, so every consumer sees one honest list. They stay in the log and the summary
# names the nights with nothing honest. A gap left this way reads like a cron gap.
#
# Late rows are the second filter, a policy over a derived fact (``scoreboard/late.py``): under
# ``Settings.scoreboard_exclude_late`` every record read below also drops late rows, at the same
# place and the same way. A row is scored only if it is neither reconstructed nor late.


def thesis_timeline(
    conn: psycopg.Connection,
    thesis_id: UUID,
    asof: date,
    *,
    exclude_late: bool | None = None,
    late_ids: frozenset[UUID] | None = None,
    drop_card_keys: Sequence[str] = (),
) -> tuple[list[CallSnapshot], dict[date, CallCard]]:
    """The thesis's honest call-of-record timeline up to ``asof``, ascending, plus the cards by
    as-of: the final card per as-of, reconstructed rows and (under the late policy) late rows
    dropped first. ``late_ids`` = late rows the caller already judged; ``None`` = judge them here.
    ``drop_card_keys`` thins the cards for a caller that only needs the snapshots.
    """
    if late_ids is None:
        late_ids = (
            late_call_ids(conn, thesis_id) if resolve_exclude_late(exclude_late) else frozenset()
        )
    cards = [
        c
        for c in calls_repo.latest_for_thesis(
            conn,
            thesis_id,
            include_reconstructed=False,
            exclude_call_ids=late_ids,
            drop_card_keys=drop_card_keys,
        )
        if c.asof <= asof
    ]
    cards.reverse()  # newest-first -> ascending
    return [CallSnapshot.from_card(c) for c in cards], {c.asof: c for c in cards}


# --- the timeline source seam ---------------------------------------------------------------------
# Where the episode timeline comes from; everything ``derive_thesis_record`` does with it is the
# same for every source.
#
# - ``RecordSource`` = Edition 0: ``thesis_timeline`` over the calls log, plus the record's own
#   provenance (ingest stamps, run identity, disclosure lags).
# - ``EditionSource`` = a stored edition >= 1: its frozen ``edition_call`` pages, never a ``calls``
#   row. It has no reconstructed or late rows and no ingest history; its provenance is the edition
#   itself, and an arm on the company's estimated join night is censored.


# The top-level card keys ``CallSnapshot.from_card`` never reads, and most of a card's bytes. A
# reader that needs only the snapshot timeline passes these as ``drop_card_keys``; the Scoreboard's
# record path must not (it reads them off the cards). A test pins that the snapshot is identical.
SNAPSHOT_UNREAD_CARD_KEYS = ("risk_signals", "triggers_fired", "counter_case")

# Top-level card keys omitted on the first pass of the Scoreboard record load:
# - ``counter_case``, ``catalyst_surface``, ``safe_sleeve``: never read by the Scoreboard.
# - ``triggers_fired``: ``_triggers_at_arm`` only falls back to it when the member is absent from
#   ``card.armed_members``, unreachable for episodes derived from ``armed_members``.
# - ``risk_signals``: the largest key; hydrated in a second pass only for the episodes' dates and
#   securities, in wire order.
SCOREBOARD_RECORD_DROP_CARD_KEYS = (
    "risk_signals",
    "triggers_fired",
    "counter_case",
    "catalyst_surface",
    "safe_sleeve",
)


@dataclass(frozen=True)
class Timeline:
    """One thesis's timeline from a source: ascending snapshots, the cards by as-of, and (Edition 0 only)
    the late row ids the record's peer reads drop."""

    snaps: list[CallSnapshot]
    cards_by_asof: dict[date, CallCard]
    late_ids: frozenset[UUID] = frozenset()


class RecordSource:
    """EDITION 0 — the calls log, read exactly as the Scoreboard always read it."""

    number = 0
    provenance = True

    def __init__(self, *, exclude_late: bool | None = None) -> None:
        self.exclude_late = resolve_exclude_late(exclude_late)

    def read(
        self,
        conn: psycopg.Connection,
        thesis_id: UUID,
        asof: date,
        *,
        drop_card_keys: Sequence[str] = (),
    ) -> Timeline:
        late = late_call_ids(conn, thesis_id) if self.exclude_late else frozenset()
        snaps, cards = thesis_timeline(
            conn,
            thesis_id,
            asof,
            late_ids=late,
            drop_card_keys=drop_card_keys,
        )
        return Timeline(snaps, cards, late)


class EditionSource:
    """A stored EDITION >= 1 — its frozen pages (``editions_repo.pages_for_thesis``), never the calls log."""

    provenance = False
    exclude_late = False

    def __init__(self, edition: Edition) -> None:
        self.edition = edition
        self.number = edition.number

    def read(
        self,
        conn: psycopg.Connection,
        thesis_id: UUID,
        asof: date,
        *,
        drop_card_keys: Sequence[str] = (),
    ) -> Timeline:
        cards = editions_repo.pages_for_thesis(
            conn, self.edition.id, thesis_id, upto=asof, drop_card_keys=drop_card_keys
        )
        return Timeline([CallSnapshot.from_card(c) for c in cards], {c.asof: c for c in cards})

    def joins(self, conn: psycopg.Connection, thesis_id: UUID) -> dict[UUID, JoinDate]:
        return editions_repo.joins_for_thesis(conn, self.edition.id, thesis_id)

    def inks(
        self, conn: psycopg.Connection, thesis_id: UUID
    ) -> dict[tuple[UUID, date], InkedOutcome]:
        return editions_repo.outcomes_for_thesis(conn, self.edition.id, thesis_id)


TimelineSource = RecordSource | EditionSource

# The Outcome fields copied from the EPISODE (``replay.scoring._base_outcome``): an inked score froze only the
# price-derived numbers, so these still come from the pages on every read.
_EPISODE_OUTCOME_FIELDS = (
    "thesis_id",
    "security_id",
    "is_headline",
    "verdict",
    "entry_grade",
    "conviction_grade",
    "confidence",
    "theme_armed",
    "close_reason",
    "arm_date",
    "exit_by",
)


def inked_outcome(ink: InkedOutcome | None, ep: Episode, asof: date) -> Outcome | None:
    """An edition's inked final score for this episode when it applies at ``asof``; else ``None``
    and the caller scores on read. A ``matured`` ink applies once ``exit_by <= asof`` (no
    lookahead); a ``running_at_close`` ink applies from its night on. Only the price-derived numbers
    are inked; the episode's own fields come from the pages."""
    if ink is None:
        return None
    if ink.kind == "matured":
        if ep.exit_by is None or ep.exit_by > asof:
            return None
    elif asof < ink.night:
        return None
    return ink.outcome.model_copy(update={f: getattr(ep, f) for f in _EPISODE_OUTCOME_FIELDS})


# the join-date rule's words, for the drawer's note (an unknown token reads as itself)
_JOIN_METHOD_WORDS = {
    "snapshot": "basket snapshot",
    "first_pull": "first data pull",
    "own_batch": "its thesis's own first batch",
    "thesis_created": "thesis creation",
    "no_pull": "thesis creation, no data pulled",
}
_JOIN_SUFFIX_WORDS = {
    "card": "moved to the first recorded card naming it",
    "seed_cap": "capped at the 09-15 basket snapshot",
}


def join_method_words(method: str) -> str:
    base, *suffixes = method.split("+")
    words = [_JOIN_METHOD_WORDS.get(base, base.replace("_", " "))]
    words += [_JOIN_SUFFIX_WORDS.get(x, x.replace("_", " ")) for x in suffixes]
    return ", ".join(words)


def edition_join(join: JoinDate | None, arm_date: date) -> EditionJoin | None:
    """The episode's join date in an edition, and the drawer's note. The note renders only for an ESTIMATED
    join (an exact join is not an exception, #7); an arm ON an estimated join night says why it is censored.
    """
    if join is None:
        return None
    on_night = join.estimated and arm_date == join.entry_date
    note = None
    if join.estimated:
        note = f"join date estimated · {join.entry_date} ({join_method_words(join.method)})"
        if on_night:
            note += (
                " · armed on its join night, so the true arm date is unknowable — "
                "kept out of the metrics"
            )
    return EditionJoin(
        entry_date=join.entry_date,
        estimated=join.estimated,
        method=join.method,
        armed_on_join_night=on_night,
        note=note,
    )


def edition_identity_note(edition: Edition) -> str:
    """The drawer's provenance caption for an edition's episode — WHICH edition and engine computed it (the
    ``run_identity_note`` slot; backend-authored, so a hash is shortened in exactly one place)."""
    parts = [
        f"Edition {edition.number} · {edition.label}",
        f"engine {short_hash(edition.engine_fingerprint)}",
        f"policy {short_hash(edition.config_hash)}",
    ]
    if edition.code_sha:
        parts.append(f"code {short_hash(edition.code_sha)}")
    parts.append(f"cut {edition.data_known_by.astimezone(market_tz()).date().isoformat()}")
    return " · ".join(parts)


def _triggers_at_arm(card: CallCard | None, security_id: UUID) -> list[TriggerRef]:
    """The member's own fired evidence on the arm-date card (the WHY behind the arm). Falls back to
    the headline ``triggers_fired`` filtered by name."""
    if card is None:
        return []
    for m in card.armed_members:
        if m.security_id == security_id:
            return m.triggers
    return [t for t in card.triggers_fired if t.security_id == security_id]


def _dearm_detail(card: CallCard | None, security_id: UUID) -> str | None:
    """Why a ``dearmed_other`` close happened, from the de-arm-day card, in priority order: the
    member's risk labels, the card's first ``missing`` entry, the state fallback, the member-only
    case (thesis still Armed). ``None`` when no card was recorded that day: a gap is never
    guessed."""
    if card is None:
        return None
    risks = [r.label for r in card.risk_signals if r.security_id == security_id]
    if risks:
        return " · ".join(risks[:2])
    if card.missing:
        return f"now missing: {card.missing[0]}"
    if card.state in (State.WARMING, State.INCUBATING):
        return f"thesis fell back to {card.state.value.capitalize()}"
    if card.state is State.ARMED:
        return "left the armed set (thesis still Armed)"
    return None


def _risk_events(cards_by_asof: dict[date, CallCard], ep: Episode) -> list[TriggerRef]:
    """The member's risk signals over ``[arm_date, dearm_date or last_armed_date]``, both ends
    included, deduped on ``(kind, event_date)`` since a live risk re-fires daily. A ``None``
    event_date is stamped with the first card as-of it appeared on. Limit: two same-kind risks
    sharing an event date collapse to one. Ordered by first appearance."""
    walk_end = ep.dearm_date or ep.last_armed_date
    seen: set[tuple[Kind, date | None]] = set()
    out: list[TriggerRef] = []
    for asof in sorted(d for d in cards_by_asof if ep.arm_date <= d <= walk_end):
        for r in cards_by_asof[asof].risk_signals:
            if r.security_id != ep.security_id:
                continue  # quiet: another member's risk
            key = (r.kind, r.event_date)
            if key in seen:
                continue  # quiet: the same risk firing again on a later night
            seen.add(key)
            out.append(r if r.event_date is not None else r.model_copy(update={"event_date": asof}))
    return out


# The three per-member fields the record trail diffs: the call-read of the member, and
# nothing that wobbles daily (confidence is deliberately out: a per-day float would spam a trail
# whose whole point is the rare, meaningful shift).
_TRANSITION_FIELDS = ("verdict", "entry_grade", "conviction_grade")


def _transitions(snaps: list[CallSnapshot], ep: Episode) -> list[Transition]:
    """The member's changes of ``_TRANSITION_FIELDS`` between consecutive armed rows over
    ``[arm_date, last_armed_date]``. The first card is the baseline; a change across a gap lands on
    the later card's as-of. A missing row is skipped, never invented."""
    prev: MemberRow | None = None
    out: list[Transition] = []
    for s in snaps:
        if not (ep.arm_date <= s.asof <= ep.last_armed_date):
            continue  # quiet: outside the armed run
        row = next(
            (m for m in s.members if m.tier == "armed" and m.security_id == ep.security_id), None
        )
        if row is None:
            continue  # quiet: not armed that night, so there is no reading to compare
        if prev is not None:
            for field in _TRANSITION_FIELDS:
                a, b = getattr(prev, field), getattr(row, field)
                if a != b:
                    out.append(
                        Transition(
                            asof=s.asof,
                            field=field,
                            from_value=a.value if a is not None else None,
                            to_value=b.value if b is not None else None,
                        )
                    )
        prev = row
    return out


def _warming_since(snaps: list[CallSnapshot]) -> date | None:
    """The start of the OPEN warming-with-conviction run at the record edge — the withheld window
    accruing right now (the honest launch-state signal for a thesis with zero episodes)."""
    since: date | None = None
    for s in reversed(snaps):
        if s.state is State.WARMING and s.conviction_grade is not None:
            since = s.asof
        else:
            break
    return since


@dataclass
class _PreparedThesis:
    thesis: Thesis
    basket_size: int
    snaps: list[CallSnapshot]
    cards_by_asof: dict[date, CallCard]
    episodes: list[Episode]
    triggers: list[list[TriggerRef]]
    call_ids_by_asof: dict[date, UUID]
    health: dict[date, tuple[bool | None, int | None]]
    identity: dict[date, calls_repo.RunIdentity]


def _needed_risk_dates(
    cards_by_asof: Mapping[date, CallCard], episodes: Sequence[Episode]
) -> set[date]:
    """The card dates whose ``risk_signals`` are read by ``_risk_events`` / ``_dearm_detail``."""
    out: set[date] = set()
    for ep in episodes:
        walk_end = ep.dearm_date or ep.last_armed_date
        for d in cards_by_asof:
            if ep.arm_date <= d <= walk_end:
                out.add(d)
    return out


def _hydrate_risk_signals(
    cards_by_asof: dict[date, CallCard], raw_by_asof: Mapping[date, Sequence[Any]]
) -> None:
    """Attach Pass-2 ``risk_signals`` onto the in-memory cards for one thesis, validating each
    ``TriggerRef`` inside the caller's per-thesis fault-isolation boundary."""
    for d, raw_elems in raw_by_asof.items():
        if raw_elems and d in cards_by_asof:
            cards_by_asof[d] = cards_by_asof[d].model_copy(
                update={"risk_signals": [TriggerRef.model_validate(el) for el in raw_elems]}
            )


def _logged_price_sids(rows: Sequence[Mapping[str, Any]], asof: date) -> set[UUID]:
    """Security IDs on a thesis's decision rows that carry a logged fill price on a take/close on or
    before ``asof``. When empty, ``split_repo`` is not queried at all."""
    has_logged_price = any(
        r["action"] in ("take", "close")
        and r["decision_date"] <= asof
        and r.get("price") is not None
        for r in rows
    )
    if not has_logged_price:
        return set()
    return {
        r["security_id"]
        for r in rows
        if r["security_id"] is not None
        and r["action"] in ("take", "close")
        and r["decision_date"] <= asof
    }


def _load_price_scales(
    conn: psycopg.Connection,
    sids: set[UUID],
    *,
    known_at: datetime,
) -> dict[UUID, Callable[[date], float]]:
    """Batch-load split scale functions for securities with logged operator fill prices."""
    if not sids:
        return {}
    splits_by_sid = split_repo.as_of_rows(
        conn,
        tenant_id=DATA_TENANT_ID,
        security_ids=sorted(sids),
        known_at=known_at,
    )
    through = view_day(known_at)
    return {sid: tape_scale(rows, through=through) for sid, rows in splits_by_sid.items()}


def _assemble_thesis_record(
    prepared: _PreparedThesis,
    asof: date,
    *,
    src: TimelineSource,
    prices: PgRealizedPrices,
    lags: Mapping[str, int],
    joins: Mapping[UUID, JoinDate],
    inks: Mapping[tuple[UUID, date], InkedOutcome],
    decision_rows: list[dict[str, Any]],
    price_scales: Mapping[UUID, Callable[[date], float]] | None = None,
) -> ThesisRecord:
    """Score one prepared thesis's episodes and operator track using already-loaded metadata and
    prices (pure Python + cached price lookups; writes nothing)."""
    thesis = prepared.thesis
    snaps = prepared.snaps
    cards_by_asof = prepared.cards_by_asof
    record = ThesisRecord(
        thesis_id=thesis.id,
        tenant_id=thesis.tenant_id,
        name=thesis.name,
        ticker=thesis.ticker,
        basket_size=prepared.basket_size,
        archived=thesis.archived_at is not None,
        first_call_asof=snaps[0].asof if snaps else None,
        last_call_asof=snaps[-1].asof if snaps else None,
        current_state=snaps[-1].state.value if snaps else None,
        current_verdict=snaps[-1].verdict.value if snaps else None,
        warming_since=_warming_since(snaps),
    )
    if snaps and prepared.episodes:
        first_recorded = snaps[0].asof
        for ep, trigs in zip(prepared.episodes, prepared.triggers):
            if isinstance(src, EditionSource):
                join = edition_join(joins.get(ep.security_id), ep.arm_date)
                specific = dict(
                    # an arm on the company's own estimated join night has an unknowable true arm
                    # date; a company with no join row falls back to the record's rule (the first page)
                    censored_start=(
                        join.armed_on_join_night
                        if join is not None
                        else ep.arm_date == first_recorded
                    ),
                    arm_config_hash=src.edition.config_hash,
                    arm_code_sha=src.edition.code_sha,
                    arm_run_kind="rerun",
                    run_identity_note=edition_identity_note(src.edition),
                    edition_join=join,
                )
            else:
                prov = provenance.derive_episode_provenance(
                    ep.arm_date, trigs, health=prepared.health, lags=dict(lags)
                )
                ident = prepared.identity.get(ep.arm_date)
                specific = dict(
                    censored_start=ep.arm_date == first_recorded,
                    arm_ingest_fresh=prov.arm_ingest_fresh,
                    freeze_era=prov.freeze_era,
                    thaw_lag_days=prov.thaw_lag_days,
                    ingest_flagged=prov.ingest_flagged,
                    ingest_note=prov.ingest_note,
                    arm_config_hash=ident.config_hash if ident else None,
                    arm_code_sha=ident.code_sha if ident else None,
                    arm_run_kind=ident.run_kind if ident else None,
                    run_identity_note=provenance.run_identity_note(ident),
                )
            inked = inked_outcome(inks.get((ep.security_id, ep.arm_date)), ep, asof)
            record.episodes.append(
                ScoredEpisode(
                    episode=ep,
                    outcome=inked if inked is not None else score_episode(ep, prices),
                    inked=inks[(ep.security_id, ep.arm_date)].kind if inked is not None else None,
                    status="open" if ep.dearm_date is None else "closed",
                    matured=ep.exit_by is not None and ep.exit_by <= asof,
                    **specific,
                    triggers_at_arm=trigs,
                    # composed only for the one opaque token (the others self-explain, invariant #7)
                    dearm_detail=(
                        _dearm_detail(cards_by_asof.get(ep.dearm_date), ep.security_id)
                        if ep.close_reason == "dearmed_other"
                        else None
                    ),
                    risk_events=_risk_events(cards_by_asof, ep),
                    transitions=_transitions(snaps, ep),
                )
            )

    # the operator track: the decision log joined to the episodes it answered — runs even
    # with no record yet (a decision can predate the first call-of-record; it rides off-record)
    if decision_rows:
        record.operator_spans, counts, record.decision_anomaly = attach_operator_track(
            record.episodes, decision_rows, prices, asof, price_scales=price_scales
        )
        record.n_takes = counts["takes"]
        record.n_passes = counts["passes"]
        record.n_overrides = counts["overrides"]
        record.n_voided = counts["voided"]
    return record


def derive_thesis_record(
    conn: psycopg.Connection,
    thesis: Thesis,
    asof: date,
    *,
    known_at: datetime | None = None,
    market_edge: date | None = None,
    basket_size: int | None = None,
    exclude_late: bool | None = None,
    source: TimelineSource | None = None,
    prices: PgRealizedPrices | None = None,
) -> tuple[ThesisRecord, list[CallSnapshot]]:
    """One thesis's record scored as of ``asof``, plus the snapshots. ``source`` ``None`` reads
    Edition 0 under the ``exclude_late`` policy; an ``EditionSource`` reads frozen pages (no record
    provenance; arms on an estimated join night are censored). ``basket_size`` is the caller's
    point-in-time roster count; ``None`` falls back to the live basket, which would misreport a
    past as-of.
    """
    src: TimelineSource = source if source is not None else RecordSource(exclude_late=exclude_late)
    resolved_size = basket_size if basket_size is not None else len(thesis.basket)
    reader = (
        prices
        if prices is not None
        else PgRealizedPrices(
            conn,
            tenant_id=DATA_TENANT_ID,  # the price tape is DATA (domain.scopes)
            cap=asof,
            known_at=known_at,
            market_edge=market_edge,
        )
    )

    health: dict[date, tuple[bool | None, int | None]] = {}
    identity: dict[date, calls_repo.RunIdentity] = {}
    call_ids_by_asof: dict[date, UUID] = {}
    lags: dict[str, int] = {}
    joins: dict[UUID, JoinDate] = {}
    inks: dict[tuple[UUID, date], InkedOutcome] = {}

    if isinstance(src, RecordSource):
        late = (
            late_call_ids_by_thesis(conn, [thesis.id], upto=asof).get(thesis.id, frozenset())
            if src.exclude_late
            else frozenset()
        )
        raw_rows = calls_repo.latest_records_for_theses(
            conn,
            [thesis.id],
            upto=asof,
            include_reconstructed=False,
            exclude_call_ids=late,
            drop_card_keys=SCOREBOARD_RECORD_DROP_CARD_KEYS,
        ).get(thesis.id, [])
        cards = [r.parse_card() for r in raw_rows]
        snaps = [CallSnapshot.from_card(c) for c in cards]
        cards_by_asof = {c.asof: c for c in cards}
        call_ids_by_asof = {r.asof: r.id for r in raw_rows}
        health = {r.asof: (r.ingest_fresh, r.ingest_errors) for r in raw_rows}
        identity = {r.asof: r.identity for r in raw_rows}
        episodes = list(derive_episodes(snaps)) if snaps else []
        triggers = [
            _triggers_at_arm(cards_by_asof.get(ep.arm_date), ep.security_id) for ep in episodes
        ]
        if episodes:
            needed_dates = _needed_risk_dates(cards_by_asof, episodes)
            needed_cids = [call_ids_by_asof[d] for d in needed_dates]
            raw_risks = calls_repo.risk_signals_for_calls(
                conn, needed_cids, {ep.security_id for ep in episodes}
            )
            _hydrate_risk_signals(
                cards_by_asof,
                {d: raw_risks.get(call_ids_by_asof[d], []) for d in needed_dates},
            )
            lags = provenance.thaw_lags(
                conn,
                provenance.form4_accessions([t for ts in triggers for t in ts]),
                tenant_id=DATA_TENANT_ID,  # the Form 4 rows are DATA (domain.scopes)
                known_at=known_at,
            )
    elif isinstance(src, EditionSource):
        raw_pages = editions_repo.pages_for_theses(
            conn,
            src.edition.id,
            [thesis.id],
            upto=asof,
            drop_card_keys=SCOREBOARD_RECORD_DROP_CARD_KEYS,
        ).get(thesis.id, [])
        cards = [r.parse_card() for r in raw_pages]
        snaps = [CallSnapshot.from_card(c) for c in cards]
        cards_by_asof = {c.asof: c for c in cards}
        episodes = list(derive_episodes(snaps)) if snaps else []
        triggers = [
            _triggers_at_arm(cards_by_asof.get(ep.arm_date), ep.security_id) for ep in episodes
        ]
        if episodes:
            needed_dates = _needed_risk_dates(cards_by_asof, episodes)
            raw_risks_pages = editions_repo.risk_signals_for_pages(
                conn,
                src.edition.id,
                [(thesis.id, d) for d in needed_dates],
                {ep.security_id for ep in episodes},
            )
            _hydrate_risk_signals(
                cards_by_asof,
                {d: raw_risks_pages.get((thesis.id, d), []) for d in needed_dates},
            )
            joins = src.joins(conn, thesis.id)
            inks = src.inks(conn, thesis.id)
    else:
        timeline = src.read(conn, thesis.id, asof)
        snaps, cards_by_asof, late = timeline.snaps, timeline.cards_by_asof, timeline.late_ids
        episodes = list(derive_episodes(snaps)) if snaps else []
        triggers = [
            _triggers_at_arm(cards_by_asof.get(ep.arm_date), ep.security_id) for ep in episodes
        ]
        if src.provenance and episodes:
            health = calls_repo.ingest_health_for_thesis(
                conn, thesis.id, include_reconstructed=False, exclude_call_ids=late
            )
            identity = calls_repo.run_identity_for_thesis(
                conn, thesis.id, include_reconstructed=False, exclude_call_ids=late
            )
            lags = provenance.thaw_lags(
                conn,
                provenance.form4_accessions([t for ts in triggers for t in ts]),
                tenant_id=DATA_TENANT_ID,
                known_at=known_at,
            )

    decision_rows = decisions_repo.list_for_thesis(conn, thesis.id, tenant_id=thesis.tenant_id)
    price_sids: set[UUID] = {
        ep.security_id
        for ep in episodes
        if inked_outcome(inks.get((ep.security_id, ep.arm_date)), ep, asof) is None
    } | {r["security_id"] for r in decision_rows if r["security_id"] is not None}
    reader.prefetch(price_sids)
    price_scales = _load_price_scales(
        conn, _logged_price_sids(decision_rows, asof), known_at=reader.known_at
    )

    prepared = _PreparedThesis(
        thesis=thesis,
        basket_size=resolved_size,
        snaps=snaps,
        cards_by_asof=cards_by_asof,
        episodes=episodes,
        triggers=triggers,
        call_ids_by_asof=call_ids_by_asof,
        health=health,
        identity=identity,
    )
    record = _assemble_thesis_record(
        prepared,
        asof,
        src=src,
        prices=reader,
        lags=lags,
        joins=joins,
        inks=inks,
        decision_rows=decision_rows,
        price_scales=price_scales,
    )
    return record, snaps


def scoreboard_records(
    conn: psycopg.Connection,
    asof: date,
    *,
    include_archived: bool = True,
    known_at: datetime | None = None,
    exclude_late: bool | None = None,
    edition: Edition | None = None,
    workspace: WorkspaceScope,
    prices: PgRealizedPrices | None = None,
) -> tuple[ScoreboardResult, dict[UUID, list[CallSnapshot]], dict[UUID, UUID]]:
    """Every thesis's record scored as of ``asof``, archived included by default. An unreadable card
    becomes a visible ``ThesisRecord.error``, never a 500. Returns ``(result, timelines,
    single_name_security)``, the last mapping a thesis to its sole member. ``exclude_late`` is
    resolved once and stamped on the result; for a stored ``edition`` it is False."""
    source: TimelineSource
    if edition is None:
        exclude_late = resolve_exclude_late(exclude_late)
        source = RecordSource(exclude_late=exclude_late)
    else:
        exclude_late = False
        source = EditionSource(edition)
    result = ScoreboardResult(
        asof=asof,
        exclude_late=exclude_late,
        edition_number=source.number,
    )
    timelines: dict[UUID, list[CallSnapshot]] = {}
    single_name: dict[UUID, UUID] = {}
    # ``workspace``: the caller's (the API) or ``WORKSPACE_ANY`` (the scoreboard CLI) — REQUIRED
    theses = thesis_repo.list_all(conn, workspace=workspace, include_archived=include_archived)
    if not theses:
        return result, timelines, single_name

    thesis_ids = [t.id for t in theses]
    for thesis in theses:
        sids = [m.security_id for m in thesis.basket if m.security_id is not None]
        if len(sids) == 1:
            single_name[thesis.id] = sids[0]

    reader = (
        prices
        if prices is not None
        else PgRealizedPrices(
            conn,
            tenant_id=DATA_TENANT_ID,  # the price tape is DATA (domain.scopes)
            cap=asof,
            known_at=known_at,
        )
    )

    # batch-load point-in-time basket sizes, operator decisions, and the trimmed first-pass cards
    roster_known_at = (
        known_at if known_at is not None else known_at_for_asof(asof, now=reader.known_at)
    )
    pit_sizes = thesis_repo.basket_sizes_asof(conn, thesis_ids, roster_known_at)
    decisions_by_thesis = decisions_repo.list_for_theses(
        conn, [(t.id, t.tenant_id) for t in theses]
    )
    raw_calls_by_thesis: dict[UUID, list[calls_repo.LatestCallRow]] = {}
    raw_pages_by_thesis: dict[UUID, list[editions_repo.EditionPageRow]] = {}
    if isinstance(source, RecordSource):
        all_late: frozenset[UUID] = (
            frozenset().union(*late_call_ids_by_thesis(conn, thesis_ids, upto=asof).values())
            if source.exclude_late
            else frozenset()
        )
        raw_calls_by_thesis = calls_repo.latest_records_for_theses(
            conn,
            thesis_ids,
            upto=asof,
            include_reconstructed=False,
            exclude_call_ids=all_late,
            drop_card_keys=SCOREBOARD_RECORD_DROP_CARD_KEYS,
        )
    else:
        raw_pages_by_thesis = editions_repo.pages_for_theses(
            conn,
            source.edition.id,
            thesis_ids,
            upto=asof,
            drop_card_keys=SCOREBOARD_RECORD_DROP_CARD_KEYS,
        )

    # per-thesis card validation and episode derivation (per-thesis fault isolation)
    prepared_by_id: dict[UUID, _PreparedThesis] = {}
    errors_by_id: dict[UUID, ThesisRecord] = {}
    for thesis in theses:
        pit_basket_size = pit_sizes.get(thesis.id, len(thesis.basket))
        try:
            if isinstance(source, RecordSource):
                raw_rows = raw_calls_by_thesis.get(thesis.id, [])
                cards = [r.parse_card() for r in raw_rows]
                call_ids_by_asof = {r.asof: r.id for r in raw_rows}
                health = {r.asof: (r.ingest_fresh, r.ingest_errors) for r in raw_rows}
                identity = {r.asof: r.identity for r in raw_rows}
            else:
                raw_pages = raw_pages_by_thesis.get(thesis.id, [])
                cards = [r.parse_card() for r in raw_pages]
                call_ids_by_asof = {}
                health = {}
                identity = {}
            snaps = [CallSnapshot.from_card(c) for c in cards]
            cards_by_asof = {c.asof: c for c in cards}
            episodes = list(derive_episodes(snaps)) if snaps else []
            triggers = [
                _triggers_at_arm(cards_by_asof.get(ep.arm_date), ep.security_id) for ep in episodes
            ]
            prepared_by_id[thesis.id] = _PreparedThesis(
                thesis=thesis,
                basket_size=pit_basket_size,
                snaps=snaps,
                cards_by_asof=cards_by_asof,
                episodes=episodes,
                triggers=triggers,
                call_ids_by_asof=call_ids_by_asof,
                health=health,
                identity=identity,
            )
        except Exception as e:  # noqa: BLE001 — one thesis's bad card never blanks the Scoreboard
            errors_by_id[thesis.id] = ThesisRecord(
                thesis_id=thesis.id,
                tenant_id=thesis.tenant_id,
                name=thesis.name,
                ticker=thesis.ticker,
                basket_size=pit_basket_size,
                archived=thesis.archived_at is not None,
                error=f"{type(e).__name__}: {e}",
            )

    # batch-load episode-only metadata (second-pass risk_signals, provenance lags or edition
    # joins/inks) and batch-prefetch all required price tapes in ONE query.
    ep_prepared = [p for p in prepared_by_id.values() if p.episodes]
    needed_dates_by_thesis = {
        p.thesis.id: _needed_risk_dates(p.cards_by_asof, p.episodes) for p in ep_prepared
    }
    raw_risks_by_call: dict[UUID, list[Any]] = {}
    raw_risks_by_page: dict[tuple[UUID, date], list[Any]] = {}
    lags: dict[str, int] = {}
    joins_by_thesis: dict[UUID, dict[UUID, JoinDate]] = {}
    inks_by_thesis: dict[UUID, dict[tuple[UUID, date], InkedOutcome]] = {}

    if ep_prepared:
        ep_sids = {ep.security_id for p in ep_prepared for ep in p.episodes}
        if isinstance(source, RecordSource):
            needed_call_ids = [
                p.call_ids_by_asof[d]
                for p in ep_prepared
                for d in needed_dates_by_thesis[p.thesis.id]
            ]
            raw_risks_by_call = calls_repo.risk_signals_for_calls(conn, needed_call_ids, ep_sids)
            all_accessions = provenance.form4_accessions(
                [t for p in ep_prepared for ts in p.triggers for t in ts]
            )
            lags = provenance.thaw_lags(
                conn, all_accessions, tenant_id=DATA_TENANT_ID, known_at=known_at
            )
        else:
            needed_pairs = [
                (p.thesis.id, d) for p in ep_prepared for d in needed_dates_by_thesis[p.thesis.id]
            ]
            raw_risks_by_page = editions_repo.risk_signals_for_pages(
                conn, source.edition.id, needed_pairs, ep_sids
            )
            joins_by_thesis = editions_repo.entries_by_thesis(conn, source.edition.id)
            inks_by_thesis = editions_repo.outcomes_by_thesis(
                conn, source.edition.id, thesis_ids=[p.thesis.id for p in ep_prepared]
            )

    price_sids: set[UUID] = set()
    logged_price_sids: set[UUID] = set()
    for p in prepared_by_id.values():
        t_inks = inks_by_thesis.get(p.thesis.id, {})
        for ep in p.episodes:
            if inked_outcome(t_inks.get((ep.security_id, ep.arm_date)), ep, asof) is None:
                price_sids.add(ep.security_id)
        t_decisions = decisions_by_thesis.get(p.thesis.id, ())
        for row in t_decisions:
            if row["security_id"] is not None:
                price_sids.add(row["security_id"])
        logged_price_sids.update(_logged_price_sids(t_decisions, asof))

    reader.prefetch(price_sids)
    price_scales = _load_price_scales(conn, logged_price_sids, known_at=reader.known_at)

    # score each thesis using cached prices and preloaded metadata (per-thesis fault isolation)
    for thesis in theses:
        if thesis.id in errors_by_id:
            result.theses.append(errors_by_id[thesis.id])
            continue  # quiet: the thesis is listed with its error
        p = prepared_by_id[thesis.id]
        try:
            if p.episodes:
                needed_dates = needed_dates_by_thesis[thesis.id]
                if isinstance(source, RecordSource):
                    _hydrate_risk_signals(
                        p.cards_by_asof,
                        {d: raw_risks_by_call.get(p.call_ids_by_asof[d], []) for d in needed_dates},
                    )
                else:
                    _hydrate_risk_signals(
                        p.cards_by_asof,
                        {d: raw_risks_by_page.get((thesis.id, d), []) for d in needed_dates},
                    )
            record = _assemble_thesis_record(
                p,
                asof,
                src=source,
                prices=reader,
                lags=lags,
                joins=joins_by_thesis.get(thesis.id, {}),
                inks=inks_by_thesis.get(thesis.id, {}),
                decision_rows=decisions_by_thesis.get(thesis.id, []),
                price_scales=price_scales,
            )
            timelines[thesis.id] = p.snaps
        except Exception as e:  # noqa: BLE001 — one thesis's bad card never blanks the Scoreboard
            record = ThesisRecord(
                thesis_id=thesis.id,
                tenant_id=thesis.tenant_id,
                name=thesis.name,
                ticker=thesis.ticker,
                basket_size=p.basket_size,
                archived=thesis.archived_at is not None,
                error=f"{type(e).__name__}: {e}",
            )  # quiet: the thesis is listed with its error
        result.theses.append(record)

    result.n_theses = len(result.theses)
    result.n_with_record = sum(1 for t in result.theses if t.first_call_asof is not None)
    result.n_episodes = sum(len(t.episodes) for t in result.theses)
    result.n_open = sum(1 for t in result.theses for e in t.episodes if e.status == "open")
    result.n_matured = sum(1 for t in result.theses for e in t.episodes if e.matured)
    result.n_censored = sum(1 for t in result.theses for e in t.episodes if e.censored_start)
    result.n_ingest_flagged = sum(1 for t in result.theses for e in t.episodes if e.ingest_flagged)
    result.n_takes = sum(t.n_takes for t in result.theses)
    result.n_passes = sum(t.n_passes for t in result.theses)
    result.n_overrides = sum(t.n_overrides for t in result.theses)
    result.n_voided = sum(t.n_voided for t in result.theses)
    return result, timelines, single_name
